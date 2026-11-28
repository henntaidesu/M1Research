"""视频后处理与低层视觉特征。

接缝：视频模型不知道等距全景左右边缘是相连的，直接生成会在 0°/360° 处出现一条错位缝。
做法是生成前把全景最左边 pad 列复制接到右边（宽度 W+pad），模型在这段重叠区里看到的是
连续内容；生成后把右侧重叠区与左侧同一位置交叉淡化回填，左右边缘就自然衔接了。

循环：Wan 一次只出约 5 秒。刺激需要几十秒，拼成无跳变的循环再重复（整数个周期）。
正式管线用 looplib.make_loop（最佳切点 + 光流对齐过渡，见 videoproc.py）；这里的 crossfade_loop
（尾部 K 帧淡入头部 K 帧）只作片段太短时的兜底——切点固定时两端常差很多，会出现半透明双影。
不用正放-倒放：雨、瀑布倒着动一眼就看得出来。

图片线的静态图取自**同一条处理链**的第 0 帧（同分辨率、同放大、同接缝处理），
保证两条线的唯一差别是「动不动」，而不是清晰度或色彩。

低层特征（亮度 / 对比度 / 色彩度 / 运动能量）按纬度 cos 加权：等距投影越靠近两极
像素越被拉伸，不加权会让天空和地面的权重被高估。
"""
import hashlib

import cv2
import numpy as np


def decode_png(data: bytes) -> np.ndarray:
    """PNG 字节 → RGB uint8。"""
    arr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        raise ValueError("图像解码失败")
    return cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)


def encode_png(rgb: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    if not ok:
        raise ValueError("PNG 编码失败")
    return buf.tobytes()


def save_jpg(rgb: np.ndarray, path, quality: int = 95) -> None:
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                           [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPG 编码失败")
    path.write_bytes(buf.tobytes())


def resize(rgb: np.ndarray, width: int, height: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    interp = cv2.INTER_AREA if width < w else cv2.INTER_LANCZOS4
    return cv2.resize(rgb, (width, height), interpolation=interp)


def wrap_pad(rgb: np.ndarray, width: int, height: int, pad: int) -> np.ndarray:
    """缩放到 width×height 后把最左 pad 列接到右边 → (height, width+pad)。"""
    small = resize(rgb, width, height)
    return np.concatenate([small, small[:, :pad]], axis=1)


def unwrap(frame: np.ndarray, width: int, pad: int) -> np.ndarray:
    """wrap_pad 的逆：去掉右侧重叠区，并把它与左侧交叉淡化，消除 0°/360° 接缝。

    第 0 列取重叠区（它在生成时紧挨着第 width-1 列，所以与右边缘连续），
    向右逐渐过渡到原左侧内容。
    """
    out = frame[:, :width].astype(np.float32)
    if pad > 0:
        a = np.linspace(0.0, 1.0, pad, dtype=np.float32)[None, :, None]
        out[:, :pad] = (1.0 - a) * frame[:, width:width + pad].astype(np.float32) + a * out[:, :pad]
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


def crossfade_loop(frames: list, k: int) -> list:
    """n 帧 → n-k 帧的无缝循环：前 k 帧由尾部 k 帧淡入，末帧之后接回首帧时内容连续。"""
    n = len(frames)
    k = max(0, min(k, n // 3))
    if k == 0:
        return list(frames)
    loop = list(frames[:n - k])
    for i in range(k):
        a = i / k
        loop[i] = np.clip((1 - a) * frames[n - k + i].astype(np.float32)
                          + a * frames[i].astype(np.float32) + 0.5, 0, 255).astype(np.uint8)
    return loop


def frames_for_duration(period_len: int, fps: int, duration_s: float, whole_periods: bool = True) -> int:
    """写进文件的总帧数。whole_periods=True：最接近 duration_s 的**整数个周期**——
    播放器自己循环文件时（VideoCore isLooping）也无跳变；否则文件会停在周期中间（720 % 109 = 66），
    每次绕回都硬跳一下。"""
    if whole_periods and period_len > 0:
        return max(1, int(round(duration_s * fps / period_len))) * period_len
    return max(1, int(round(duration_s * fps)))


def encode_mp4(loop: list, path, width: int, height: int, fps: int, duration_s: float, crf: int = 20,
               whole_periods: bool = True, cache_mb: int = 1024) -> int:
    """循环帧重复到约 duration_s 秒（默认整数个周期），放大到 width×height，编码 H.264（Quest 硬解兼容）。
    返回实际写入的帧数（时长 = 帧数 / fps）。

    放大后的帧按周期缓存（每帧只放大一次），缓存总量不超过 cache_mb；超出的帧每次现放大
    （后端进程同时在服务实验，不能因为参数大就吃掉几 GB 内存）。"""
    import imageio_ffmpeg

    total = frames_for_duration(len(loop), fps, duration_s, whole_periods)
    max_cached = max(0, int(cache_mb * 2 ** 20 // max(1, width * height * 3)))
    writer = imageio_ffmpeg.write_frames(
        str(path), (width, height), fps=fps, codec="libx264", pix_fmt_out="yuv420p", quality=None,
        macro_block_size=16,
        # RGB→YUV 用 BT.709 矩阵并写明色彩标签：Android/Unity 对未标注的 HD 视频按 BT.709 解码，
        # ffmpeg 默认的 BT.601 矩阵会让头显里的视频比同场景的 still.jpg 饱和度高约 5%（图片线/视频线不一致）。
        output_params=["-vf", "scale=out_color_matrix=bt709:out_range=tv",
                       "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                       "-color_range", "tv",
                       "-crf", str(crf), "-preset", "medium", "-profile:v", "high",
                       "-movflags", "+faststart"],
    )
    writer.send(None)
    try:
        cache = {}
        for i in range(total):
            j = i % len(loop)
            f = cache.get(j)
            if f is None:
                f = np.ascontiguousarray(resize(loop[j], width, height))
                if j < max_cached:
                    cache[j] = f
            writer.send(f)
    finally:
        writer.close()
    return total


def replace_file(src, dst, timeout_s: float = 10.0, sleep_s: float = 0.5, on_wait=None) -> None:
    """os.replace，目标被占用时最多等 timeout_s 秒重试（Windows：静态文件服务 / 头显正在下载旧视频时
    replace 会 PermissionError）。第一次被占用时调用 on_wait()（记日志用）。超时仍被占用就抛 PermissionError。"""
    import os
    import time

    t0 = time.monotonic()
    told = False
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() - t0 >= timeout_s:
                raise
            if not told and on_wait is not None:
                told = True
                on_wait()
            time.sleep(sleep_s)


def _lat_weights(height: int) -> np.ndarray:
    lat = (np.arange(height) + 0.5) / height * np.pi - np.pi / 2
    w = np.cos(lat)
    return (w / w.sum()).astype(np.float64)


def _wmean(x: np.ndarray, w: np.ndarray) -> float:
    return float((x.mean(axis=1) * w).sum())


def frame_stats(rgb: np.ndarray) -> dict:
    f = rgb.astype(np.float64)
    w = _lat_weights(f.shape[0])
    y = (0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]) / 255.0
    mean_y = _wmean(y, w)
    contrast = float(np.sqrt(max(0.0, _wmean((y - mean_y) ** 2, w))))
    rg = f[..., 0] - f[..., 1]
    yb = 0.5 * (f[..., 0] + f[..., 1]) - f[..., 2]
    m_rg, m_yb = _wmean(rg, w), _wmean(yb, w)
    s_rg = np.sqrt(max(0.0, _wmean((rg - m_rg) ** 2, w)))
    s_yb = np.sqrt(max(0.0, _wmean((yb - m_yb) ** 2, w)))
    colorfulness = float(np.sqrt(s_rg ** 2 + s_yb ** 2) + 0.3 * np.sqrt(m_rg ** 2 + m_yb ** 2))
    return {"luminance": mean_y, "contrast": contrast, "colorfulness": colorfulness}


def video_stats(frames: list, step: int = 4, cyclic: bool = True) -> dict:
    """平均画面统计 + 运动能量（相邻帧亮度绝对差的加权均值，0–1）。

    cyclic=True（循环周期，生成器的用法）：运动能量也算上周期末帧 → 首帧这一步——文件里每个周期都要经过它，
    以前漏掉了，接缝处的跳变不进 motion（审查 2026-11-26）。"""
    sample = frames[::max(1, step)]
    stats = [frame_stats(f) for f in sample]
    out = {k: float(np.mean([s[k] for s in stats])) for k in stats[0]}
    w = _lat_weights(frames[0].shape[0])
    luma = lambda f: (0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]) / 255.0  # noqa: E731
    motion = []
    prev = None
    for f in frames:
        y = luma(f)
        if prev is not None:
            motion.append(_wmean(np.abs(y - prev), w))
        prev = y
    if cyclic and len(frames) > 2:
        motion.append(_wmean(np.abs(luma(frames[0]) - prev), w))
    out["motion"] = float(np.mean(motion)) if motion else 0.0
    return out


def still_stats(rgb: np.ndarray) -> dict:
    return {**frame_stats(rgb), "motion": 0.0}


def file_md5(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
