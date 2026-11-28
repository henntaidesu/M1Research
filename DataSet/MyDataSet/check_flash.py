"""视频刺激的闪烁检查（光敏性癫痫风险，WCAG 2.3.1「三次闪烁」的近似；v3 规格 §M）。只读视频，不改任何文件。

    python DataSet/MyDataSet/check_flash.py                                # 当前 protocol 各场景选定的视频
    python DataSet/MyDataSet/check_flash.py --pairs S01_20261123_014024_004 S02_20261122_230046_001
    python DataSet/MyDataSet/check_flash.py --videos a.mp4 b.mp4 --out flash.csv
    python DataSet/MyDataSet/check_flash.py --release r2026_11_25          # 冻结刺激集里的全部视频

做法：
  1. 等距柱状（equirectangular）全景视频逐帧渲染 12 个透视视口（默认水平朝向 yaw 0° / 90° / 180° / 270° ×
     俯仰 pitch 0° / +60° / −60°，水平视场 --fov 90°，--width 180 px 宽、4:3），即受试者平视、抬头、低头时看到的
     画面；yaw 0 = 全景中心（头显里的正前方）。可用 --yaws / --pitches 改朝向。
     只用俯仰 0° 时 4:3 视口的垂直视场只有 ±37°，球面约 43% 的面积（天空与地面：闪电、烟花正在天空里）
     查不到；加上 ±60° 后覆盖约 99.9%（2026-11-26 修正）。
  2. 每个像素算相对亮度 L（sRGB 线性化后 0.2126R + 0.7152G + 0.0722B，0–1）与饱和红量
     Q = max(0, (R − G − B) × 320)（只在 R / (R + G + B) ≥ 0.8 的像素，线性值）。
  3. 逐像素找「转变」：从上一个极值起变化 ≥ 0.1（Q：≥ 20），且较暗的一侧 L < 0.8（Q 不要求）；同一方向的连续变化
     不重复计，必须一升一降交替（WCAG：一次闪烁 = 一对相反的转变）。
  4. 面积：视口按 10° × 10° 分块（WCAG 的「任意 10° 视野」，在 90° 视场、180 px 宽下 = 20 × 20 px），同一帧里块内
     ≥ 25% 的像素发生同方向转变 → 该块记一次转变（WCAG 的 0.006 sr ≈ 10° 视野的 25%）。
  5. 每块在任意 1 秒窗口里的转变序列（连续同方向合并）→ 闪烁数 = 转变数 // 2；取所有块、所有窗口的最大值。
     > 3 次 / 秒（一般闪烁或红闪任一项）判 FAIL。
这是近似检查（没有做 WCAG 的精确视角换算、也不是 Harding / PEAT 认证工具），用来筛出明显的问题；
FAIL 的视频要人工看、或换掉。

输出：每个视频 × 视口（yaw, pitch）一行（max_flash_per_s、at_s、max_red_per_s、red_at_s、blocks_over = 超过 3 次的块数、verdict），
再给每个视频的汇总；--out 另存 CSV（utf-8-sig）。--preview-dir 存每个视口的第 0 帧（核对投影方向用）。
"""
import argparse
import csv
import json
import math
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
GEN_THR = 0.10            # 相对亮度变化（WCAG：最大相对亮度的 10%）
DARK_MAX = 0.80           # 较暗一侧的相对亮度必须 < 0.80
RED_RATIO = 0.80          # 饱和红：R / (R + G + B) ≥ 0.8
RED_THR = 20.0            # (R − G − B) × 320 的变化 > 20
AREA_FRAC = 0.25          # 10° 视野里同时转变的面积 ≥ 25% 才算
MAX_FLASH_PER_S = 3


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def viewport_maps(src_w, src_h, yaw_deg, pitch_deg, fov_deg, out_w, out_h):
    """透视视口 → 等距柱状图的 cv2.remap 坐标（float32 map_x, map_y）。yaw 正 = 向右转。"""
    f = (out_w / 2.0) / math.tan(math.radians(fov_deg) / 2.0)
    u = (np.arange(out_w) - out_w / 2.0 + 0.5)
    v = (np.arange(out_h) - out_h / 2.0 + 0.5)
    uu, vv = np.meshgrid(u, v)
    d = np.stack([uu / f, -vv / f, np.ones_like(uu)], axis=-1)          # x 右、y 上、z 前
    d /= np.linalg.norm(d, axis=-1, keepdims=True)
    p, y = math.radians(pitch_deg), math.radians(yaw_deg)
    rx = np.array([[1, 0, 0], [0, math.cos(p), math.sin(p)], [0, -math.sin(p), math.cos(p)]])   # 抬头为正
    ry = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
    d = d @ rx.T @ ry.T
    lon = np.arctan2(d[..., 0], d[..., 2])                                # 0 = 全景中心
    lat = np.arcsin(np.clip(d[..., 1], -1, 1))
    mx = ((lon / (2 * math.pi) + 0.5) * src_w - 0.5) % src_w
    my = np.clip((0.5 - lat / math.pi) * src_h - 0.5, 0, src_h - 1)
    return mx.astype("float32"), my.astype("float32")


def srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


class Transitions:
    """逐像素的转变检测（向量化）：从上一个极值起变化 ≥ thr 记一次，必须升降交替。"""

    def __init__(self, thr, dark_max=None):
        self.thr, self.dark_max = thr, dark_max
        self.lo = self.hi = self.dir = None

    def step(self, x):
        if self.lo is None:
            self.lo, self.hi = x.copy(), x.copy()
            self.dir = np.zeros(x.shape, dtype=np.int8)
            z = np.zeros(x.shape, dtype=bool)
            return z, z
        np.minimum(self.lo, x, out=self.lo)
        np.maximum(self.hi, x, out=self.hi)
        rise, fall = x - self.lo, self.hi - x
        up = (rise >= self.thr) & (self.dir != 1)
        down = (fall >= self.thr) & (self.dir != -1)
        if self.dark_max is not None:
            up &= self.lo < self.dark_max
            down &= x < self.dark_max
        both = up & down
        if both.any():
            pick_up = rise >= fall
            up &= ~both | pick_up
            down &= ~both | ~pick_up
        hit = up | down
        self.dir[up], self.dir[down] = 1, -1
        self.lo[hit], self.hi[hit] = x[hit], x[hit]
        return up, down


def block_frac(mask, b):
    h, w = (mask.shape[0] // b) * b, (mask.shape[1] // b) * b
    m = mask[:h, :w].reshape(h // b, b, w // b, b)
    return m.mean(axis=(1, 3))


def max_flashes(events, n_frames, fps):
    """events: {块: [(帧, ±1)]} → (每秒最多闪烁数, 该窗口起点帧, 超过阈值的块数)。"""
    win = max(1, int(round(fps)))
    best, at, over = 0, 0, 0
    for _blk, ev in events.items():
        if len(ev) < 2:
            continue
        blk_best = 0
        frames = [f for f, _ in ev]
        j = 0
        for i in range(len(ev)):
            while frames[i] - frames[j] >= win:
                j += 1
            seq, last = 0, 0
            for _f, d in ev[j:i + 1]:
                if d != last:
                    seq, last = seq + 1, d
            fl = seq // 2
            if fl > blk_best:
                blk_best = fl
            if fl > best:
                best, at = fl, frames[j]
        if blk_best > MAX_FLASH_PER_S:
            over += 1
    return best, at, over


def analyze(path, yaws, fov, width, preview_dir=None, max_s=None, pitches=(0.0,)):
    import cv2
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"打不开视频 {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    height = int(round(width * 3 / 4))
    blk = max(2, int(round(width / fov * 10)))                       # 10° 一块
    views = [(y, p) for p in pitches for y in yaws]
    maps, trk, ev = None, None, None
    n = 0
    limit = int(max_s * fps) if max_s else None
    while True:
        ok, frame = cap.read()
        if not ok or (limit and n >= limit):
            break
        if frame.shape[1] > 1024:                                     # 先缩到 1024 宽：视口只有 180 px，够用且快
            frame = cv2.resize(frame, (1024, max(1, frame.shape[0] * 1024 // frame.shape[1])),
                               interpolation=cv2.INTER_AREA)
        if maps is None:
            maps = [viewport_maps(frame.shape[1], frame.shape[0], y, p, fov, width, height) for y, p in views]
            trk = [(Transitions(GEN_THR, DARK_MAX), Transitions(RED_THR)) for _ in views]
            ev = [({}, {}) for _ in views]
        for k, (mx, my) in enumerate(maps):
            vp = cv2.remap(frame, mx, my, cv2.INTER_AREA, borderMode=cv2.BORDER_WRAP)
            if preview_dir and n == 0:
                os.makedirs(preview_dir, exist_ok=True)
                stem = os.path.splitext(os.path.basename(path))[0]
                parent = os.path.basename(os.path.dirname(path))
                cv2.imwrite(os.path.join(preview_dir, f"{parent}_{stem}_yaw{views[k][0]:g}_pitch{views[k][1]:g}.jpg"), vp)
            rgb = srgb_to_linear(vp[..., ::-1].astype("float32") / 255.0)
            lum = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
            s = rgb.sum(axis=-1)
            red = np.where((s > 1e-6) & (rgb[..., 0] / np.maximum(s, 1e-6) >= RED_RATIO),
                           np.maximum(0.0, (rgb[..., 0] - rgb[..., 1] - rgb[..., 2]) * 320.0), 0.0)
            for which, (t, x) in enumerate(((trk[k][0], lum), (trk[k][1], red.astype("float32")))):
                up, down = t.step(x)
                for d, m in ((1, up), (-1, down)):
                    if not m.any():
                        continue
                    fr = block_frac(m, blk)
                    for bi, bj in zip(*np.where(fr >= AREA_FRAC)):
                        ev[k][which].setdefault((int(bi), int(bj)), []).append((n, d))
        n += 1
    cap.release()
    out = []
    for k, (y, pt) in enumerate(views):
        if ev is None:
            break
        g, g_at, g_over = max_flashes(ev[k][0], n, fps)
        r, r_at, r_over = max_flashes(ev[k][1], n, fps)
        out.append({"yaw": y, "pitch": pt, "max_flash_per_s": g, "at_s": round(g_at / fps, 2), "max_red_per_s": r,
                    "red_at_s": round(r_at / fps, 2), "blocks_over": g_over + r_over,
                    "verdict": "FAIL" if max(g, r) > MAX_FLASH_PER_S else "pass"})
    return {"frames": n, "fps": round(fps, 3), "dur_s": round(n / fps, 2) if fps else None,
            "viewport": f"{width}x{height} fov {fov:g}° block {blk}px", "views": out}


def default_videos(stim_dir, release=""):
    """→ [(标签, 视频路径)]：给了 release 时取其 manifest 里的视频；否则取 protocol 场景选定的那一对的 video.mp4。"""
    out = []
    if release:
        m = json.load(open(os.path.join(stim_dir, "releases", release, "manifest.json"), encoding="utf-8"))
        for r in m.get("stimuli") or []:
            f = r.get("file") or ""
            if f.endswith((".mp4", ".webm", ".mov")):
                out.append((r["stimulus_id"], os.path.join(stim_dir, "releases", release, f)))
        return out
    proto = json.load(open(os.path.join(stim_dir, "protocol.json"), encoding="utf-8"))
    scenes = json.load(open(os.path.join(stim_dir, "scenes.json"), encoding="utf-8"))
    by_id = {s.get("id"): s for s in scenes}
    for sid in proto.get("scene_ids") or [s.get("id") for s in scenes]:
        pid = (by_id.get(sid) or {}).get("selected_pair")
        if pid and os.path.isfile(os.path.join(stim_dir, "lib", pid, "video.mp4")):
            out.append((f"{pid}:video", os.path.join(stim_dir, "lib", pid, "video.mp4")))
    return out


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="视频刺激闪烁检查（WCAG 2.3.1 三次闪烁的近似；只读）")
    ap.add_argument("--videos", nargs="*", help="直接给视频文件")
    ap.add_argument("--pairs", nargs="*", help="刺激库 pair_id（读 <stimulus-dir>/lib/<pair>/video.mp4）")
    ap.add_argument("--release", default="", help="冻结刺激集 id（读 releases/<id>/manifest.json 里的视频）")
    ap.add_argument("--stimulus-dir", default=os.path.join(HERE, "Stimulus"))
    ap.add_argument("--yaws", default="0,90,180,270", help="视口水平朝向（度，逗号分隔；0 = 全景正前方）")
    ap.add_argument("--pitches", default="0,60,-60",
                    help="视口俯仰（度，逗号分隔；正 = 抬头）。只给 0 时天空 / 地面约 43%% 的球面查不到")
    ap.add_argument("--fov", type=float, default=90.0, help="视口水平视场（度）")
    ap.add_argument("--width", type=int, default=180, help="视口宽（px，高 = 宽 × 3/4）")
    ap.add_argument("--max-s", type=float, default=None, help="每个视频只看前多少秒（默认全部）")
    ap.add_argument("--out", help="另存 CSV")
    ap.add_argument("--preview-dir", help="把每个视口的第 0 帧存成 jpg（核对投影方向）")
    args = ap.parse_args()

    yaws = [float(x) for x in args.yaws.split(",") if x.strip()]
    pitches = [float(x) for x in args.pitches.split(",") if x.strip()]
    vids = [(os.path.basename(os.path.dirname(v)) + "/" + os.path.basename(v), v) for v in (args.videos or [])]
    vids += [(f"{p}:video", os.path.join(args.stimulus_dir, "lib", p, "video.mp4")) for p in (args.pairs or [])]
    if not vids:
        vids = default_videos(args.stimulus_dir, args.release)
    if not vids:
        print("[错误] 没有要检查的视频（--videos / --pairs / --release，或 protocol 里没有选定的视频）", file=sys.stderr)
        return 2
    rows, fails = [], []
    print(f"闪烁检查：{len(vids)} 个视频，视口 yaw {yaws} × pitch {pitches}，fov {args.fov:g}°；阈值 > {MAX_FLASH_PER_S} 次/秒 = FAIL\n")
    print("| video | yaw | pitch | flash/s | at_s | red/s | red_at_s | blocks_over | verdict |")
    print("|---|---|---|---|---|---|---|---|---|")
    for label, path in vids:
        if not os.path.isfile(path):
            print(f"| {label} | – | – | – | – | – | – | – | **缺文件** |")
            fails.append(label)
            continue
        t0 = time.time()
        res = analyze(path, yaws, args.fov, args.width, args.preview_dir, args.max_s, pitches)
        for v in res["views"]:
            print(f"| {label} | {v['yaw']:g} | {v['pitch']:g} | {v['max_flash_per_s']} | {v['at_s']} | {v['max_red_per_s']} | "
                  f"{v['red_at_s']} | {v['blocks_over']} | {'**FAIL**' if v['verdict'] == 'FAIL' else 'pass'} |")
            rows.append({"video": label, "path": path, "frames": res["frames"], "fps": res["fps"],
                         "dur_s": res["dur_s"], "viewport": res["viewport"], "elapsed_s": round(time.time() - t0, 1),
                         **v})
        if any(v["verdict"] == "FAIL" for v in res["views"]) or not res["views"]:
            fails.append(label)
    print(f"\n{len(vids) - len(fails)} / {len(vids)} 个视频通过"
          + (f"；FAIL：{', '.join(fails)}（人工看过再决定是否换掉）" if fails else ""))
    if args.out and rows:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"[已保存] {args.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
