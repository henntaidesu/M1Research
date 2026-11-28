"""生成视频的结构稳定：结构漂移质检（重生成门槛）+ 静态区锁定。

Wan2.2 I2V 会让本该不动的结构（船、栏杆、建筑、沙滩）在帧间缓慢滑动 / 扭曲，VR 里读作「世界在晃」，
有晕动风险。这里两件事（2026-11-23 视频实验）：

  structure_drift_qc(frames)  在原始帧上量结构漂移（px @512 宽）：DIS 光流 frame0→t（每 8 帧），
                              只数「可信」像素 —— frame0 里有纹理、|纬度| < 75°、前后向一致、warp 残差小，
                              即「是 frame0 的位移拷贝」的结构，不含水 / 火 / 烟花（外观在变）和平坦天空。
                              取 75 分位位移。约 0.5 s。生成器用它做换种子重生成的门槛（mean > 3 px 重试）。
  stabilise(frames)           默认组合：门控的全局 yaw（Wan 输出实测无 yaw，作安全网，通常是空操作）+
                              活动度锁定：逐像素时间活动度低的区域换成参考帧（frame0 = 图片线静态图，
                              去掉 frame0 里的小块瞬态如海鸥），阈值按本片段活动度分布自适应（平静海滩不会
                              被冻住），海鸥 / 火花的轨迹保持动态，锁定区有光照变化（烟花照亮码头）时
                              保留当前帧的低频（keep_lowfreq="auto"）。约 8 s CPU，峰值内存 1-1.5 GB。

锁定只清理小幅残余漂移和平坦区，**挡不住近景甲板的大幅摇晃**（5-20 px）——那只能靠质检门槛和
场景提示词规则（不要近景甲板 / 车辆 / 平台）。全部水平环绕（等距全景 0/360° 相连），只依赖 numpy + OpenCV。
来源：scratchpad vidlab/stab/stablib.py（已否决的 3-DoF 旋转 / dewarp / rigid lock / nadir lock 分支已删）。
"""
import math

import cv2
import numpy as np


# ----------------------------------------------------------------------------- helpers

def _gray(f, width=None):
    g = cv2.cvtColor(f, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    if width and g.shape[1] != width:
        g = cv2.resize(g, (width, max(1, width * g.shape[0] // g.shape[1])), interpolation=cv2.INTER_AREA)
    return g


def _wrap_blur(img, sigma):
    """Gaussian blur that wraps horizontally (equirect) and reflects vertically."""
    if sigma <= 0:
        return img
    m = int(math.ceil(3 * sigma)) + 1
    m = min(m, img.shape[1])
    pad = np.concatenate([img[:, -m:], img, img[:, :m]], axis=1)
    out = cv2.GaussianBlur(pad, (0, 0), sigma, borderType=cv2.BORDER_REFLECT)
    return out[:, m:m + img.shape[1]]


def _lowpass(img, sigma):
    """Fast large-sigma wrap blur: blur at 1/k resolution (k ~ sigma/3) and upsample."""
    k = max(1, int(sigma // 3))
    if k == 1:
        return _wrap_blur(img, sigma)
    H, W = img.shape[:2]
    small = cv2.resize(img, (W // k, H // k), interpolation=cv2.INTER_AREA)
    small = _wrap_blur(small, sigma / k)
    return cv2.resize(small, (W, H), interpolation=cv2.INTER_LINEAR)


def _wrap_dilate(img, radius):
    if radius <= 0:
        return img
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    m = radius + 1
    pad = np.concatenate([img[:, -m:], img, img[:, :m]], axis=1)
    out = cv2.dilate(pad, k, borderType=cv2.BORDER_REFLECT)
    return out[:, m:m + img.shape[1]]


def _smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


# ----------------------------------------------------------------------------- yaw

def robust_yaw(frames, min_peak=0.10, max_frac=0.0625, min_accept=0.5, iters=2, band=(0.30, 0.70)):
    """Gated, iterative global-yaw estimate (full-res px per frame, relative to frame 0).

    Pass 1: unweighted phase correlation of the equatorial band.  Pass 2: the frames are yaw-aligned with
    pass 1, an activity mask is computed on the ALIGNED frames and the band is re-correlated weighted toward
    static pixels, so laterally rolling waves are not mistaken for yaw.  Confidence gate: frames with
    correlation peak < min_peak or |shift| > max_frac*W are rejected; if fewer than min_accept of the frames
    pass, the clip gets 0 (no coherent global yaw -> do not invent one), otherwise rejects are interpolated.
    Returns (shifts, dy, peak, rejected-bool)."""
    W = frames[0].shape[1]
    weight, sx, sy, pk, bad = None, np.zeros(len(frames)), None, None, None
    for it in range(iters):
        raw, sy, pk = estimate_yaw(frames, band=band, weight=weight)
        bad = (pk < min_peak) | (np.abs(raw) > max_frac * W)
        bad[0] = False
        ok = (~bad).mean() >= min_accept
        if ok:
            t = np.arange(len(raw))
            sx = np.interp(t, t[~bad], raw[~bad])                 # fill isolated rejects, no jumps
        else:
            sx = np.zeros(len(frames))                            # no coherent yaw at all -> no-op
            bad = np.ones_like(bad)
        if it < iters - 1:
            al = apply_yaw(frames[::2], sx[::2]) if ok else frames[::2]
            act = activity_map(al, 512)
            lo, hi = auto_thresholds(act)
            weight = 1.0 - lock_mask(act, lo, hi, 4, 6.0)
    return sx, sy, pk, bad


def estimate_yaw(frames, ref=0, band=(0.30, 0.70), width=1024, weight=None):
    """Per-frame yaw of each frame relative to frames[ref], in FULL-RES pixels.

    Positive s means the content of frame t sits s px to the RIGHT of where it is in the reference.
    Phase correlation on the equatorial band, circular in x, Hann window in y.  `weight` (h, w at `width`
    resolution, optional) down-weights dynamic pixels.  Returns (shifts_px, dy_px, peak) arrays."""
    H0, W0 = frames[0].shape[:2]
    h = width * H0 // W0
    r0, r1 = int(band[0] * h), int(band[1] * h)
    win = np.hanning(r1 - r0).astype(np.float32)[:, None]
    wgt = None if weight is None else cv2.resize(weight.astype(np.float32), (width, h))[r0:r1]

    def prep(f):
        g = _gray(f, width)[r0:r1]
        g = g - g.mean()
        g = g * win
        if wgt is not None:
            g = g * wgt
        return np.fft.fft2(g)

    F0 = prep(frames[ref])
    sx, sy, pk = [], [], []
    for f in frames:
        R = prep(f) * np.conj(F0)
        R /= np.abs(R) + 1e-6
        c = np.real(np.fft.ifft2(R))
        iy, ix = np.unravel_index(int(np.argmax(c)), c.shape)
        Wb, Hb = c.shape[1], c.shape[0]
        l, m, r = c[iy, (ix - 1) % Wb], c[iy, ix], c[iy, (ix + 1) % Wb]
        den = l - 2 * m + r
        dx = ix + (0.5 * (l - r) / den if den != 0 else 0.0)
        if dx > Wb / 2:
            dx -= Wb
        u, m2, d = c[(iy - 1) % Hb, ix], m, c[(iy + 1) % Hb, ix]
        den = u - 2 * m2 + d
        dy = iy + (0.5 * (u - d) / den if den != 0 else 0.0)
        if dy > Hb / 2:
            dy -= Hb
        sx.append(dx * W0 / width)
        sy.append(dy * W0 / width)
        pk.append(float(m))
    return np.array(sx), np.array(sy), np.array(pk)


def apply_yaw(frames, shifts, smooth=0):
    """Undo per-frame yaw shifts (px, as from estimate_yaw) by a circular sub-pixel shift."""
    s = np.asarray(shifts, np.float64)
    if smooth and len(s) > 2:
        s = cv2.GaussianBlur(s.reshape(1, -1).astype(np.float32), (0, 0), smooth,
                             borderType=cv2.BORDER_REPLICATE).ravel()
    H, W = frames[0].shape[:2]
    my = np.repeat(np.arange(H, dtype=np.float32)[:, None], W, 1)
    out = []
    for f, sh in zip(frames, s):
        if abs(sh) < 1e-3:
            out.append(f)
            continue
        mx = np.repeat((np.arange(W, dtype=np.float32) + np.float32(sh))[None, :], H, 0)
        out.append(cv2.remap(f, mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_WRAP))
    return out


# ----------------------------------------------------------------------------- static-region lock

def activity_map(frames, width=512, blur=2.0, q=None):
    """Per-pixel temporal activity |gray[t+1]-gray[t]| (0..1 units) at `width`, wrap-blurred.

    q=None -> mean over time.  q in (0,1) -> that temporal quantile of the (spatially blurred) per-frame
    differences.  Activity, not temporal std: a slowly sliding railing has a large std but tiny
    frame-to-frame change, while waves change every frame."""
    g = [_gray(f, width) for f in frames]
    if q is None:
        acc = np.zeros_like(g[0])
        for i in range(len(g) - 1):
            acc += np.abs(g[i + 1] - g[i])
        acc /= max(1, len(g) - 1)
        return _wrap_blur(acc, blur)
    d = np.stack([_wrap_blur(np.abs(g[i + 1] - g[i]), blur) for i in range(len(g) - 1)])
    return np.quantile(d, q, axis=0).astype(np.float32)


def transient_map(frames, width=512, hp_sigma=3.0, blur=2.0):
    """Peak over time of the change of the HIGH-PASSED frame: small objects crossing a calm region (gulls,
    sparks) score high even if they pass once, while smooth illumination changes (firework glow) and
    sub-pixel sliding score low.  Keeps bird paths out of the lock so they don't pop in/out."""
    g = [_gray(f, width) for f in frames]
    hp = [x - _wrap_blur(x, hp_sigma) for x in g]
    mx = np.zeros_like(g[0])
    for i in range(len(hp) - 1):
        mx = np.maximum(mx, _wrap_blur(np.abs(hp[i + 1] - hp[i]), blur))
    return mx


def auto_thresholds(act, frac=0.5, q=0.90, floor_q=0.10, floor_k=2.0, lo_max=0.004, ratio=2.5):
    """Scene-adaptive lock thresholds from the clip's own activity distribution.

    lo = frac * q90(activity), clamped to [floor_k * q10 (generation shimmer floor), lo_max]; hi = ratio*lo.
    Busy scenes (boat spray, fireworks) end up at (0.004, 0.010); a calm beach gets much lower thresholds
    so its gentle waves are not frozen."""
    floor = float(np.quantile(act, floor_q))
    lo = float(np.clip(frac * np.quantile(act, q), floor_k * floor, lo_max))
    return lo, ratio * lo


def illumination_change(frames, keep_mask, width=512, sectors=8):
    """Largest |mean brightness change vs frame 0| of the to-be-locked pixels within any of `sectors`
    longitude sectors (0..1 gray).  Fireworks / lightning light up the quay and buildings (0.06-0.11);
    drift alone barely changes the mean (boat, beach: <= 0.04).  Switches keep_lowfreq on (illum_thr 0.05)."""
    g = [_gray(f, width) for f in frames]
    m = cv2.resize(keep_mask.astype(np.float32), (g[0].shape[1], g[0].shape[0])) < 0.1
    sw = g[0].shape[1] // sectors
    best = 0.0
    for x in g[1:]:
        d = x - g[0]
        for i in range(sectors):
            mm = m[:, i * sw:(i + 1) * sw]
            if mm.sum() > 50:
                best = max(best, abs(float(d[:, i * sw:(i + 1) * sw][mm].mean())))
    return best


def lock_mask(act, lo=0.006, hi=0.014, dilate=4, feather=4.0, size=None, close=0, trans=None,
              t_lo=0.05, t_hi=0.10):
    """Activity map -> soft keep-mask m (1 = keep the video, 0 = lock to the reference).

    lo/hi: activity where the ramp starts / reaches 1.  dilate (px at the activity map's width) grows the
    dynamic region so wave crests next to a hull are not frozen; feather (sigma px) softens the edge.
    `close` fills small static holes inside dynamic areas.  `size` = (W, H) to resize to."""
    m = _smoothstep((act - lo) / max(1e-6, hi - lo)).astype(np.float32)
    if trans is not None:
        m = np.maximum(m, _smoothstep((trans - t_lo) / max(1e-6, t_hi - t_lo)).astype(np.float32))
    if close > 0:
        m = _wrap_dilate(m, close)
        m = 1.0 - _wrap_dilate(1.0 - m, close)
    m = _wrap_dilate(m, dilate)
    m = _wrap_blur(m, feather)
    m = np.clip(m, 0, 1)
    if size is not None:
        m = cv2.resize(m, size, interpolation=cv2.INTER_LINEAR)
    return m


def static_lock(frames, ref="first", lo=0.006, hi=0.014, dilate=4, feather=4.0, close=0, hp_sigma=12.0,
                strength=1.0, act_width=512, mask=None, act_q=None, transient=False, t_lo=0.05, t_hi=0.10,
                clean_thr=0.10, keep_lowfreq=False, clean_mad=0.03, clean_max_area=0.0008, clean_max_side=0.04):
    """Blend low-activity regions toward a reference so static structures stop sliding.

    ref: "first"       -> frame 0 (= the pano, what the still/image line also shows)
         "median"      -> per-pixel temporal median (softer, but drifting edges get blurred)
         "first_hp"    -> frame 0 detail + the CURRENT frame's low-pass (sigma=hp_sigma px at full res)
         "first_clean" -> frame 0, but where frame 0 differs from the temporal median by > clean_thr over a
                          temporally stable background (a gull that happens to be in frame 0), and only for
                          SMALL blobs, the median is used, so nothing transient is frozen in place.
    keep_lowfreq=True: detail from the ref, low spatial frequencies (illumination) from the current frame.
    transient=True also keeps pixels whose high-pass peak change (transient_map) exceeds t_lo..t_hi dynamic.
    strength < 1 leaves part of the video in static regions.
    Returns (frames, keep_mask_fullres, activity_map)."""
    H, W = frames[0].shape[:2]
    act = activity_map(frames, act_width, q=act_q)
    if lo == "auto" or hi == "auto":
        lo, hi = auto_thresholds(act if act_q is None else activity_map(frames, act_width))
    if mask is not None:
        m = mask
    else:
        trans = transient_map(frames, act_width) if transient else None
        m = lock_mask(act, lo, hi, dilate, feather, None, close, trans, t_lo, t_hi)
        m = cv2.resize(m.astype(np.float32), (W, H), interpolation=cv2.INTER_LINEAR)
    m3 = m[..., None].astype(np.float32)
    lockw = (1.0 - m3) * strength
    if ref == "median":
        refimg = np.median(np.stack(frames[::2]), 0).astype(np.float32)
    elif ref == "first_clean":
        med = np.median(np.stack(frames[::3]), 0).astype(np.float32)
        f0 = frames[0].astype(np.float32)
        dif = np.abs(f0 - med).max(2) / 255.0
        # only where the background is STABLE over time (low temporal MAD): a gull in frame 0 over calm sky.
        hs = [cv2.resize(f, (W // 2, H // 2), interpolation=cv2.INTER_AREA) for f in frames[::3]]
        hst = np.stack(hs).astype(np.float32)
        hmed = np.median(hst, 0)
        mad = np.median(np.abs(hst - hmed).max(3), 0) / 255.0
        del hs, hst, hmed
        mad = cv2.resize(mad, (W, H), interpolation=cv2.INTER_LINEAR)
        cand = ((dif > clean_thr) & (mad < clean_mad)).astype(np.uint8)
        # ...and only SMALL blobs (birds, sparks): a structure that moved away early and stayed displaced
        # also looks 'transient' in frame 0, but frame 0 (= the pano) is the truth there.
        n, lab, st, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
        small = np.zeros(n, bool)
        small[1:] = (st[1:, cv2.CC_STAT_AREA] <= clean_max_area * H * W) & \
                    (np.maximum(st[1:, cv2.CC_STAT_WIDTH], st[1:, cv2.CC_STAT_HEIGHT]) <= clean_max_side * W)
        cand = small[lab].astype(np.float32)
        wsel = _wrap_blur(_wrap_dilate(cand, 3), 2.0)[..., None]
        wsel = np.clip(wsel * 1.5, 0, 1)
        refimg = f0 * (1 - wsel) + med * wsel
    else:
        refimg = frames[0].astype(np.float32)
    hp_mode = ref == "first_hp" or keep_lowfreq
    lp_ref = _lowpass(refimg, hp_sigma) if hp_mode else None
    out = []
    for f in frames:
        ff = f.astype(np.float32)
        if hp_mode:
            target = refimg - lp_ref + _lowpass(ff, hp_sigma)
        else:
            target = refimg
        o = ff * (1.0 - lockw) + target * lockw
        out.append(np.clip(o + 0.5, 0, 255).astype(np.uint8))
    return out, m, act


# ----------------------------------------------------------------------------- QC

def _warp_gray(g_t, flow, M=32):
    """g_t(x + flow)（float32，0..255），g_t 是水平环绕补边 M 列的 uint8，结果为 flow 的分辨率。"""
    h, w = flow.shape[:2]
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    mx = xs + flow[..., 0] + M
    my = ys + flow[..., 1]
    return cv2.remap(g_t, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(np.float32)


def _warp_residual(g_ref, g_t, flow, M=32, offset=0.0):
    """|g_t(x + flow) - offset - g_ref(x)| at the flow's resolution (g_* are wrap-padded uint8; offset 0..255)."""
    w = flow.shape[1]
    return np.abs(_warp_gray(g_t, flow, M) - offset - g_ref[:, M:M + w].astype(np.float32)) / 255.0


def structure_drift_qc(frames, width=512, step=8, res_thr=0.03, fb_thr=1.0, q=0.75, M=32, min_px=50,
                       return_info=False):
    """Automatic structural-drift score of RAW frames, for a regenerate-with-next-seed gate.

    DIS flow frame0 -> frame t (every `step` frames, 512 wide, wrap-padded).  Only TRUSTED pixels count:
    textured in frame 0 (Sobel top 30%), |lat| < 75 deg, forward-backward consistent (< fb_thr px) and
    warp residual < res_thr -- content that is a displaced copy of frame 0 (structures), not water /
    fire / fireworks and not flat sky.  Returns (max_t, mean_t) of the q-quantile displacement in px at
    512 wide (1 px = 0.7 deg); return_info=True adds {samples, measured, measured_frac, offset_absmax}.
    Calibration (2026-11-23, mean/max): boat deck, every free-I2V variant 6.4-11.8 / 11.8-18.7; beach
    1.35/2.15; fireworks 0.46/0.60.  Gate: mean <= 3 accept (the lock handles 1.5-3), > 3 regenerate.

    审查 2026-11-26（两处会让漂移的视频过门槛）：
      1. warp 残差以前是绝对灰度差：整体曝光漂移 / 烟花、闪电把全画面照亮 > 0.03（约 8/255）时，所有像素都被
         当成「不是 frame0 的位移拷贝」剔掉。现在先扣掉该帧整体亮度偏移（可信流向像素上 warp 后差值的中位数）
         再比残差；没有整体亮度变化的片段偏移≈0，结果与原来相同（scratch 复现：8 px 漂移 + 结尾 +15/255 曝光
         以前 mean 1.29 → 过门槛，现在 4.28）。
      2. 可信像素 <= min_px 的采样帧以前记 0.0 px（「完全没漂」）并计入均值，把均值往下拉；现在不计入，
         另报 measured_frac（可测采样帧比例），由调用方决定可测比例太低时不放行（generator.QC_MIN_MEASURED）。"""
    H0, W0 = frames[0].shape[:2]
    w, h = width, width * H0 // W0
    pad = lambda x: np.concatenate([x[:, -M:], x, x[:, :M]], 1)  # noqa: E731
    g = [pad((_gray(f, w) * 255).astype(np.uint8)) for f in frames]
    g0 = g[0]
    g0c = g0[:, M:M + w].astype(np.float32)
    g0f = g0c / 255
    tex = np.hypot(cv2.Sobel(g0f, cv2.CV_32F, 1, 0), cv2.Sobel(g0f, cv2.CV_32F, 0, 1))
    texm = tex > np.quantile(tex, 0.7)
    lat = 90 - (np.arange(h) + 0.5) / h * 180
    texm &= (np.abs(lat) < 75)[:, None]
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    vals, n_samples, off_max = [], 0, 0.0
    for t in range(step, len(g), step):
        n_samples += 1
        f01 = dis.calc(g0, g[t], None)[:, M:M + w]
        f10 = dis.calc(g[t], g0, None)
        bx = cv2.remap(f10[..., 0], xs + f01[..., 0] + M, ys + f01[..., 1], cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_REPLICATE)
        by = cv2.remap(f10[..., 1], xs + f01[..., 0] + M, ys + f01[..., 1], cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_REPLICATE)
        fb = np.hypot(f01[..., 0] + bx, f01[..., 1] + by)
        cand = texm & (fb < fb_thr)
        wt = _warp_gray(g[t], f01, M)
        # 审查 2026-11-26：整体亮度偏移（0..255）= 流向一致的纹理像素上 warp 后差值的中位数
        off = float(np.median(wt[cand] - g0c[cand])) if int(cand.sum()) > min_px else 0.0
        off_max = max(off_max, abs(off))
        res = _wrap_blur(np.abs(wt - off - g0c) / 255.0, 1.5)
        v = np.linalg.norm(f01, axis=2)[cand & (res < res_thr)]
        if v.size > min_px:
            vals.append(float(np.quantile(v, q)))
    info = {"samples": n_samples, "measured": len(vals),
            "measured_frac": (len(vals) / n_samples) if n_samples else 0.0, "offset_absmax": off_max / 255.0}
    qmax, qmean = (max(vals), float(np.mean(vals))) if vals else (0.0, 0.0)
    return (qmax, qmean, info) if return_info else (qmax, qmean)


# ----------------------------------------------------------------------------- combined

# Production defaults (experiment 2026-11-23):
#  * global yaw: gated iterative estimator; on every Wan2.2 clip tested it measured <= 0.2 px or found no
#    coherent yaw (exact no-op).  Kept as a cheap safety net.
#  * activity lock with scene-adaptive thresholds, cleaned frame-0 reference (small transient blobs only),
#    gull/spark transient protection, low-frequency passthrough only for scenes with lighting changes in the
#    locked area (fireworks) via illumination_change.
DEFAULTS = {
    "global": "yaw",          # "none" | "yaw"
    "lock": True,
    "ref": "first_clean",
    "keep_lowfreq": "auto", "hp_sigma": 12.0, "illum_thr": 0.05,
    "lo": "auto", "hi": "auto", "dilate": 4, "feather": 4.0, "close": 0, "strength": 1.0,
    "act_q": None,
    "transient": True, "t_lo": 0.05, "t_hi": 0.10,
}


def stabilise(frames, **cfg):
    """Global yaw stabilisation to frame 0, then static-region lock.  Returns (frames, info);
    info["mask"] is the full-res keep-mask (float array) -- pop it before writing JSON."""
    unknown = set(cfg) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown stabilise options: {sorted(unknown)}")
    c = dict(DEFAULTS, **cfg)
    info = {}
    if c["global"] == "yaw":
        sx, _sy, _pk, bad = robust_yaw(frames)
        frames = apply_yaw(frames, sx)
        info["yaw_px_absmax"] = float(np.abs(sx).max())
        info["yaw_rejected"] = int(bad.sum())
    elif c["global"] != "none":
        raise ValueError(f"global must be 'none' or 'yaw', got {c['global']!r}")
    if c["lock"]:
        act0 = None
        if c["lo"] == "auto" or c["hi"] == "auto":
            act0 = activity_map(frames, 512)
            c["lo"], c["hi"] = auto_thresholds(act0)
        info["lock_lo"], info["lock_hi"] = round(float(c["lo"]), 5), round(float(c["hi"]), 5)
        if c["keep_lowfreq"] == "auto":
            act0 = activity_map(frames, 512) if act0 is None else act0
            ill = illumination_change(frames, lock_mask(act0, c["lo"], c["hi"], c["dilate"], c["feather"]))
            c["keep_lowfreq"] = ill > c["illum_thr"]
            info["illum_change"] = round(float(ill), 4)
        info["keep_lowfreq"] = bool(c["keep_lowfreq"])
        frames, m, _act = static_lock(frames, c["ref"], c["lo"], c["hi"], c["dilate"], c["feather"],
                                      c["close"], c["hp_sigma"], c["strength"], act_q=c["act_q"],
                                      transient=c["transient"], t_lo=c["t_lo"], t_hi=c["t_hi"],
                                      keep_lowfreq=c["keep_lowfreq"])
        info["locked_frac"] = float((1.0 - m).mean())
        info["mask"] = m
    return frames, info
