"""生成项目介绍演示页（/cn/present、/jp/present）用的静态素材。

输出到 CoreCode/frontend/public/presentation/（随前端一起发布，演示时不依赖后端）：
  thumbs/<scene>.jpg        22 个场景已选刺激的缩略图（512×256）
  cand/<scene>_<n>.jpg      一个场景的全部候选全景缩略图（演示「生成多张 → 人工选一张」）
  pano/<scene>.jpg          每个场景已选刺激的整张全景（2048×1024，演示页点开做 360° 查看）
  video/<scene>.mp4         少数场景的循环视频片段：从第 0 帧起截整数个循环周期（无缝循环），缩到 1536×768
  fea_pilot.json            pilot01 表演表情段的 blendshape 时序（降采样）与各表情的平均激活，以及采样率统计

刺激或 pilot 数据变了就重跑：
  C:\\Users\\49879\\miniconda3\\envs\\webFaceEmotionRec\\python.exe tools/build_presentation_assets.py
"""
from __future__ import annotations

import csv
import json
import shutil
import statistics as st
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "CoreCode" / "backend" / "src"))

STIM = ROOT / "DataSet" / "MyDataSet" / "Stimulus"
LIB = STIM / "lib"
PILOT = ROOT / "DataSet" / "MyDataSet" / "Capture" / "pilot01" / "stim_20261122_214640"
OUT = ROOT / "CoreCode" / "frontend" / "public" / "presentation"

VIDEO_SCENES = ["S01", "S02", "S03", "S04", "S05", "S11"]
CAND_SCENE = "S01"
VIDEO_WIDTH = 1536
VIDEO_PERIODS = 2
SERIES_HZ = 15


def ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def save_jpg(src: Path, dst: Path, size=None, quality=84):
    from PIL import Image
    im = Image.open(src).convert("RGB")
    if size:
        im = im.resize(size, Image.LANCZOS)
    dst.parent.mkdir(parents=True, exist_ok=True)
    im.save(dst, quality=quality, optimize=True, progressive=True)


def build_images(scenes):
    for s in scenes:
        pair = LIB / s["selected_pair"]
        save_jpg(pair / "thumb.jpg", OUT / "thumbs" / f"{s['id']}.jpg", quality=86)
        save_jpg(pair / "still.jpg", OUT / "pano" / f"{s['id']}.jpg", quality=80)
    sel = next(s["selected_pair"] for s in scenes if s["id"] == CAND_SCENE)
    cands = sorted(p.name for p in LIB.iterdir() if p.is_dir() and p.name.startswith(CAND_SCENE + "_"))
    out = []
    for n, name in enumerate(cands):
        save_jpg(LIB / name / "thumb.jpg", OUT / "cand" / f"{CAND_SCENE}_{n}.jpg", quality=86)
        out.append({"file": f"cand/{CAND_SCENE}_{n}.jpg", "selected": name == sel})
    return out


def build_videos(scenes):
    info = {}
    for s in scenes:
        if s["id"] not in VIDEO_SCENES:
            continue
        pair = LIB / s["selected_pair"]
        meta = json.loads((pair / "meta.json").read_text(encoding="utf-8"))
        vi = meta.get("video_info") or {}
        period, fps = int(vi.get("period_frames") or 0), int(vi.get("fps") or 24)
        if not (vi.get("whole_periods") and period > 0):
            print(f"skip video {s['id']}: no whole-period loop info")
            continue
        frames = period * VIDEO_PERIODS
        dst = OUT / "video" / f"{s['id']}.mp4"
        dst.parent.mkdir(parents=True, exist_ok=True)
        cmd = [ffmpeg(), "-hide_banner", "-nostdin", "-y", "-i", str(pair / "video.mp4"),
               "-frames:v", str(frames), "-vf", f"scale={VIDEO_WIDTH}:-2:flags=lanczos",
               "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "27", "-pix_fmt", "yuv420p",
               "-movflags", "+faststart", str(dst)]
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode(errors="replace")[-800:])
        info[s["id"]] = {"file": f"video/{s['id']}.mp4", "seconds": round(frames / fps, 2),
                         "period_s": round(period / fps, 3)}
        print(f"video {s['id']}: {frames} frames, {dst.stat().st_size / 1e6:.1f} MB")
    return info


# 演示用的面部区域通道：(key, [blendshape...]) —— 取组内均值
CHANNELS = [
    ("smile", ["Lip_Corner_Puller_L", "Lip_Corner_Puller_R"]),
    ("cheek", ["Cheek_Raiser_L", "Cheek_Raiser_R"]),
    ("brow_lower", ["Brow_Lowerer_L", "Brow_Lowerer_R"]),
    ("lid_tight", ["Lid_Tightener_L", "Lid_Tightener_R"]),
    ("upper_lip", ["Upper_Lip_Raiser_L", "Upper_Lip_Raiser_R"]),
    ("nose", ["Nose_Wrinkler_L", "Nose_Wrinkler_R"]),
    ("lip_depress", ["Lip_Corner_Depressor_L", "Lip_Corner_Depressor_R"]),
    ("brow_raise", ["Inner_Brow_Raiser_L", "Inner_Brow_Raiser_R", "Outer_Brow_Raiser_L", "Outer_Brow_Raiser_R"]),
    ("jaw", ["Jaw_Drop"]),
]
SERIES_KEYS = ["smile", "cheek", "lid_tight", "brow_lower", "upper_lip"]


def build_fea():
    from use_model.fea_emotion import OVR_FACE_EXPRESSIONS
    idx = {n: i for i, n in enumerate(OVR_FACE_EXPRESSIONS)}
    rows = []
    with open(PILOT / "fea.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append((int(r["timestamp_ms"]), [float(r[f"f{i}"]) for i in range(70)]))
    ts = [t for t, _ in rows]
    dt = [b - a for a, b in zip(ts, ts[1:])]

    def chan(vec, names):
        return sum(vec[idx[n]] for n in names) / len(names)

    with open(PILOT / "posed.csv", encoding="utf-8") as f:
        posed = list(csv.DictReader(f))
    with open(PILOT / "events.csv", encoding="utf-8") as f:
        ev = list(csv.DictReader(f))
    # auto_pause → resume 之间是暂停（pilot 里 angry 段 blendshape 中断触发了 fea_stalled），不算表情
    paused, start = [], None
    for e in ev:
        if e["event"] == "auto_pause":
            start = int(e["ts_ms"])
        elif e["event"] == "resume" and start is not None:
            paused.append((start, int(e["ts_ms"])))
            start = None

    def in_pause(t):
        return any(lo <= t <= hi for lo, hi in paused)

    # 各表情平均激活；有效帧不足 0.5 s 的记为 null（前端显示为缺失）
    heat = []
    for p in posed:
        a, b = int(p["onset_ms"]), int(p["offset_ms"])
        seg = [v for t, v in rows if a <= t <= b and not in_pause(t)]
        ok = len(seg) >= 45
        heat.append({"emotion": p["emotion"], "frames": len(seg),
                     "paused": any(a <= lo <= b for lo, _ in paused),
                     "values": {k: round(st.mean(chan(v, ns) for v in seg), 3) if ok else None
                                for k, ns in CHANNELS}})

    # 连续的 neutral → happy → surprise → sad 段（中间没有暂停）做时序图
    first = [p for p in posed if p["emotion"] in ("neutral", "happy", "surprise", "sad")]
    t0 = int(first[0]["onset_ms"]) - 1000
    t1 = int(first[-1]["offset_ms"]) + 2500
    seg = [(t, v) for t, v in rows if t0 <= t <= t1]
    step = 1000 / SERIES_HZ
    nbin = int((t1 - t0) / step)
    series = {k: [] for k in SERIES_KEYS}
    tt = []
    names = dict(CHANNELS)
    for b in range(nbin):
        lo, hi = t0 + b * step, t0 + (b + 1) * step
        vs = [v for t, v in seg if lo <= t < hi]
        if not vs:
            continue
        tt.append(round((lo - t0) / 1000, 3))
        for k in SERIES_KEYS:
            series[k].append(round(st.mean(chan(v, names[k]) for v in vs), 3))
    marks = [{"emotion": p["emotion"], "t0": round((int(p["onset_ms"]) - t0) / 1000, 2),
              "t1": round((int(p["offset_ms"]) - t0) / 1000, 2)} for p in first]

    meta = json.loads((PILOT / "meta.json").read_text(encoding="utf-8"))
    return {
        "subject": meta.get("subject_id"), "session": meta.get("session_id"),
        "frames": len(rows), "duration_s": round((ts[-1] - ts[0]) / 1000, 1),
        "median_dt_ms": st.median(dt), "hz": round(1000 / st.median(dt), 1),
        "series_hz": SERIES_HZ, "t": tt, "series": series, "segments": marks,
        "channels": [k for k, _ in CHANNELS], "heatmap": heat,
    }


def main():
    scenes = json.loads((STIM / "scenes.json").read_text(encoding="utf-8"))
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    cands = build_images(scenes)
    videos = build_videos(scenes)
    fea = build_fea()
    manifest = {
        "scenes": [{"id": s["id"], "condition": s.get("condition"), "name_zh": s.get("name"),
                    "pano": f"pano/{s['id']}.jpg",
                    "video": videos.get(s["id"])} for s in scenes],
        "candidates": {"scene": CAND_SCENE, "items": cands},
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "fea_pilot.json").write_text(json.dumps(fea, ensure_ascii=False), encoding="utf-8")
    total = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"wrote {OUT} ({total / 1e6:.1f} MB); fea {fea['frames']} frames @ {fea['hz']} Hz")


if __name__ == "__main__":
    main()
