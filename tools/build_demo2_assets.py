"""生成第 2 回デモ発表（/cn/demo2、/jp/demo2）「実験結果」各页用的数据 → public/presentation/demo2/results.json。

只读 DataSet/MyDataSet/Capture/ 里已有的场次（含 pilot）和 CoreCode/backend/Eval/sim/ 的合成数据评测结果，
不改任何数据。采到新场次后重跑即可，演示页会自动用新数字：
  C:\\Users\\49879\\miniconda3\\envs\\webFaceEmotionRec\\python.exe tools/build_demo2_assets.py

内容：
  sessions    每个场次的流程参数、时长、试次数、自评数、面部追踪更新率、自动暂停与语音次数
  timing      服务器下发指令 → 头显实际开始播放（onset）/ 应用阶段（phase_applied）的延迟，刺激时长误差
  regions     各面部区域在「表演表情」与「自由观看刺激」时的方差占比（视线 / 眼睑 / 眉 / 口颊颚等）
  smile       嘴角上扬（Lip_Corner_Puller）幅度：表演「喜び」vs 自由观看（相对注视基线的 95 百分位）
  trials      每个正式试次的区域时序（10 Hz，相对注视基线；视线取 8 通道 |变化| 的平均，其余取有符号均值）
  sim         合成数据上的 LOSO 结果（模型 / 多数类 / 刺激基线；仅用于检验评测管线）
  sim_demo    模拟场次（SimCapture_demo2：3 名 × 3 场 × 8 试次，simulate_sessions.py --sessions 3 --per-condition 2）
              的快 / 不快平均时序与「前 k 秒」早期预测曲线；演示页上标明是模拟数据
"""
from __future__ import annotations

import csv
import json
import statistics as st
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "DataSet" / "MyDataSet"))
sys.path.insert(0, str(ROOT / "CoreCode" / "backend" / "src"))

import capture_io as cio  # noqa: E402
from use_model.fea_emotion import OVR_FACE_EXPRESSIONS as NAMES  # noqa: E402

CAPTURE = ROOT / "DataSet" / "MyDataSet" / "Capture"
SIM_EVAL = ROOT / "CoreCode" / "backend" / "Eval" / "sim"
SIM_DEMO_CAPTURE = ROOT / "DataSet" / "MyDataSet" / "SimCapture_demo2"
SIM_DEMO_EVAL = ROOT / "CoreCode" / "backend" / "Eval" / "sim_demo2"
SIM_DEMO_K = [1, 2, 3, 5, 8, 12, 20]
OUT = ROOT / "CoreCode" / "frontend" / "public" / "presentation" / "demo2"
POSED_SESSION = CAPTURE / "pilot01" / "stim_20261122_214640"   # 第 1 回发表用过的表演表情段

TRACE_HZ = 10
TRACE_PRE_S = 3.0
TRACE_MAX_S = 30.0
BASE_MS = 2000          # 刺激开始前 2 s（注视点）作为该试次的基线

IDX = {n: i for i, n in enumerate(NAMES)}


def region_of(name: str) -> str:
    if name.startswith("Eyes_Look_"):
        return "look"
    if name.startswith(("Eyes_Closed", "Lid_Tightener", "Upper_Lid_Raiser")):
        return "lid"
    if "Brow" in name:
        return "brow"
    return "lower"   # 口・唇・頬・顎・鼻・舌


REGIONS = ["look", "lid", "brow", "lower"]
REGION_IDX = {r: [i for i, n in enumerate(NAMES) if region_of(n) == r] for r in REGIONS}
TRACE_CH = {
    "look": [n for n in NAMES if n.startswith("Eyes_Look_")],
    "lid": ["Lid_Tightener_L", "Lid_Tightener_R"],
    "smile": ["Lip_Corner_Puller_L", "Lip_Corner_Puller_R"],
    "brow": ["Brow_Lowerer_L", "Brow_Lowerer_R"],
    "upper_lip": ["Upper_Lip_Raiser_L", "Upper_Lip_Raiser_R"],
}
SMILE = [IDX[n] for n in TRACE_CH["smile"]]


def r1(x, n=1):
    return None if x is None else round(float(x), n)


def chan(X, names):
    return X[:, [IDX[n] for n in names]].mean(axis=1)


def region_share(X):
    """各区域方差之和占全部 70 维方差之和的比例（帧间变化主要来自哪里）。"""
    v = X.var(axis=0)
    tot = float(v.sum()) or 1.0
    return {r: round(float(v[REGION_IDX[r]].sum()) / tot, 3) for r in REGIONS}


def read_csv(p):
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def session_label(meta):
    ms = meta.get("created_ms")
    return time.strftime("%m/%d %H:%M", time.localtime(ms / 1000)) if ms else meta.get("session_id", "")


def analyse_session(sd: Path):
    meta = json.loads((sd / "meta.json").read_text(encoding="utf-8"))
    ev = read_csv(sd / "events.csv")
    stim = read_csv(sd / "stimulus.csv")
    rep = read_csv(sd / "selfreport.csv")
    proto = meta.get("protocol") or {}
    fea = cio.load_fea(str(sd / "fea.csv"))

    # ── 时序：服务器下发阶段 → 头显回执 ──
    onset_delay, phase_delay, dwell_err = [], [], []
    stim_phase = {}
    pending = []                                   # [(phase, ts)] 等待头显 evt:phase_applied
    for e in ev:
        t = int(e["ts_ms"])
        if e["event"] == "phase" and e["src"] == "server":
            if e["phase"] == "stimulus":
                stim_phase[e["trial"]] = (t, cio.to_float(e["detail"]))
            pending.append((e["phase"], t))
        elif e["event"] == "evt:phase_applied":
            ph = (e["detail"] or "").split(" ")[0]
            for k in range(len(pending) - 1, -1, -1):
                if pending[k][0] == ph:
                    d = t - pending[k][1]
                    if 0 <= d < 5000:
                        phase_delay.append(d)
                    del pending[: k + 1]
                    break
    rating_open = {e["trial"]: int(e["ts_ms"]) for e in ev if e["event"] == "rating_open"}
    for r in stim:
        ph = stim_phase.get(r["trial"])
        if ph and r.get("onset_src") == "headset":
            onset_delay.append(int(r["onset_ms"]) - ph[0])
            planned = ph[1]
            if planned and r["trial"] not in rating_open:
                dwell_err.append(int(r["dwell_ms"]) - planned * 1000)

    pauses = [e["detail"] for e in ev if e["event"] == "auto_pause"]
    resumes = [e["detail"] for e in ev if e["event"] == "resume"]
    voice = sum(1 for e in ev if e["event"] == "evt:voice")

    s = {
        "label": session_label(meta),
        "date": time.strftime("%Y-%m-%d", time.localtime(meta["created_ms"] / 1000)),
        "line": meta.get("line"),
        "solo": bool(meta.get("solo")),
        "start_src": meta.get("start_src") or "web",
        "voice": voice,
        "stimulus_s": proto.get("stimulus_s"),
        "rating_after_s": proto.get("rating_after_s"),
        "n_planned": meta.get("n_main") or meta.get("n_trials"),
        "est_expected_s": meta.get("est_expected_s") or meta.get("est_total_s"),
        "max_session_s": proto.get("max_session_s"),
        "va_points": proto.get("va_points") or 9,
        "elapsed_s": meta.get("elapsed_s"),
        "n_stim": len(stim),
        "n_main_stim": sum(1 for r in stim if r.get("trial_class", "immersive") != "practice"),
        "n_rated": len(rep),
        "end": meta.get("status"),
        "pauses": pauses,
        "resume_headset": sum(1 for d in resumes if "src=headset" in d),
        "app_hz": meta.get("fea_rate_measured") or meta.get("fea_rate_hz"),
        "rows_raw": fea.stats["n_raw"] if fea else 0,
        "rows_unique": len(fea) if fea else 0,
    }
    if fea is not None and len(fea) > 1:
        span = (fea.ts[-1] - fea.ts[0]) / 1000
        s["sensor_hz"] = round(len(fea) / span, 1) if span > 0 else None
        s["dup_share"] = round(fea.stats["n_sdk_dup"] / max(1, fea.stats["n_raw"]), 3)

    # ── 每个试次：区域时序 + 方差 ──
    trials, stim_X = [], []
    by_trial = {r["trial"]: r for r in rep}
    if fea is not None:
        ts, X = fea.ts, fea.feats
        for r in stim:
            on, off = int(r["onset_ms"]), int(r["offset_ms"])
            ro = rating_open.get(r["trial"])
            end = min(off, ro or off, on + int(TRACE_MAX_S * 1000))
            seg = (ts >= on) & (ts < end)
            base = (ts >= on - BASE_MS) & (ts < on)
            if seg.sum() < 30 or base.sum() < 10:
                continue
            Xs = X[seg]
            stim_X.append(Xs)
            b = X[base].mean(axis=0)
            # 10 Hz 时序（−3 s 起），相对基线
            step = 1000 / TRACE_HZ
            t0 = on - TRACE_PRE_S * 1000
            t_end = min(off, on + TRACE_MAX_S * 1000)
            nb = int((t_end - t0) / step)
            tt, series = [], {k: [] for k in TRACE_CH}
            for k in range(nb):
                lo, hi = t0 + k * step, t0 + (k + 1) * step
                m = (ts >= lo) & (ts < hi)
                if not m.any():
                    continue
                tt.append(round((lo - on) / 1000, 2))
                xv = X[m]
                for key, names in TRACE_CH.items():
                    ix = [IDX[n] for n in names]
                    dv = xv[:, ix] - b[ix]
                    # 视线 8 通道方向相反（左 / 右、上 / 下）会互相抵消 → 用 |变化| 的平均表示「视线动了多少」
                    series[key].append(round(float(np.abs(dv).mean() if key == "look" else dv.mean()), 3))
            rr = by_trial.get(r["trial"])
            smile_p95 = float(np.percentile(chan(Xs, TRACE_CH["smile"]) - b[SMILE].mean(), 95))
            trials.append({
                "session": s["label"], "trial": int(r["trial"]), "scene": r["scene_id"],
                "condition": r.get("condition") or r.get("target_emotion"),
                "practice": r.get("trial_class") == "practice",
                "dur_s": round((off - on) / 1000, 1),
                "rating_open_s": None if ro is None else round((ro - on) / 1000, 1),
                "coverage": cio.to_float(r.get("fea_cov")),
                "rating": None if rr is None else {
                    "label7": rr.get("label7"),
                    "valence": cio.to_int(rr.get("valence")),
                    "valence_raw": cio.to_int(rr.get("valence_raw")),
                    "va_points": cio.to_int(rr.get("va_points")) or 9,
                    "rating_s": r1(cio.to_float(rr.get("rating_ms"), 0) / 1000),
                },
                "smile_p95": round(smile_p95, 3),
                "share": region_share(Xs),
                "t": tt, "series": series,
            })
    return s, {"onset": onset_delay, "phase": phase_delay, "dwell_err": dwell_err}, trials, stim_X


def posed_reference():
    """第 1 回发表用的表演表情段：区域方差占比与「喜び」的嘴角幅度。"""
    fea = cio.load_fea(str(POSED_SESSION / "fea.csv"))
    posed = read_csv(POSED_SESSION / "posed.csv")
    if fea is None or not posed:
        return None
    ts, X = fea.ts, fea.feats
    segs, amp = [], {}
    for p in posed:
        m = (ts >= int(p["onset_ms"])) & (ts <= int(p["offset_ms"]))
        if m.sum() >= 15:
            segs.append(X[m])
            amp[p["emotion"]] = float(chan(X[m], TRACE_CH["smile"]).mean())
    happy = amp.get("happy")
    neutral = amp.get("neutral", 0.0)
    return {
        "share": region_share(np.concatenate(segs)),
        "smile_happy": None if happy is None else round(happy - neutral, 3),
        "n_emotions": len(segs),
    }


def summarize(vals):
    if not vals:
        return None
    a = np.asarray(vals, dtype=float)
    return {"n": len(a), "median": r1(np.median(a)), "p90": r1(np.percentile(a, 90)),
            "min": r1(a.min()), "max": r1(a.max()), "values": [r1(v) for v in a]}


def sim_results():
    out = {}
    for key, fn in [("loso", "trial_loso_valence2.json"), ("xstim", "trial_loso_xstim_valence2.json")]:
        p = SIM_EVAL / fn
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        sm = d.get("summary") or {}
        out[key] = {k: r1(sm[k]["bacc"]["mean"], 3) for k in ("model", "majority", "stimulus", "face_stim") if k in sm}
        out[key]["n_subjects"] = d.get("n_subjects")
        out[key]["n_trials"] = d.get("n_trials")
    return out or None


def sim_demo():
    """模拟场次：按自评快（≥6）/ 不快（≤4）平均的嘴角、皱眉时序 + 前 k 秒的早期预测（valence2，LOSO / 未知场景）。"""
    sds = sorted(p for p in SIM_DEMO_CAPTURE.glob("*/*") if (p / "meta.json").exists())
    if not sds:
        return None
    acc = {g: {key: {} for key in ("smile", "brow")} for g in ("pos", "neg")}
    n_trials, n_group, subjects = 0, {"pos": 0, "neg": 0}, set()
    for sd in sds:
        _, _, trials, _ = analyse_session(sd)
        subjects.add(sd.parent.name)
        for t in trials:
            if t["practice"]:
                continue
            n_trials += 1
            v = (t["rating"] or {}).get("valence")
            g = "pos" if v is not None and v >= 6 else "neg" if v is not None and v <= 4 else None
            if g is None:
                continue
            n_group[g] += 1
            for key in ("smile", "brow"):
                for tt, y in zip(t["t"], t["series"][key]):
                    if -2.0 <= tt <= TRACE_MAX_S:
                        acc[g][key].setdefault(round(tt, 1), []).append(y)
    curves = {}
    for g, by_key in acc.items():
        curves[g] = {}
        for key, d in by_key.items():
            pts = [(tt, float(np.mean(ys))) for tt, ys in sorted(d.items()) if len(ys) >= max(3, n_group[g] // 2)]
            curves[g][key] = {"t": [p[0] for p in pts], "y": [round(p[1], 4) for p in pts]}

    def bacc(fn):
        p = SIM_DEMO_EVAL / fn
        if not p.exists():
            return None
        sm = json.loads(p.read_text(encoding="utf-8")).get("summary") or {}
        return {k: r1(sm[k]["bacc"]["mean"], 3) for k in ("model", "stimulus", "majority") if k in sm}

    early = []
    for k in SIM_DEMO_K + [None]:
        suf = f"_k{k}" if k else ""
        a, b = bacc(f"trial_loso_valence2{suf}.json"), bacc(f"trial_loso_xstim_valence2{suf}.json")
        if a:
            early.append({"k": k, "loso": a.get("model"), "xstim": b and b.get("model"),
                          "stimulus": a.get("stimulus"), "majority": a.get("majority")})
    full = json.loads((SIM_DEMO_EVAL / "trial_loso_valence2.json").read_text(encoding="utf-8"))         if (SIM_DEMO_EVAL / "trial_loso_valence2.json").exists() else {}
    return {"subjects": len(subjects), "sessions": len(sds), "trials": n_trials, "n_group": n_group,
            "n_used": full.get("n_trials"), "curves": curves, "early": early}


def main():
    sessions, timing, trials, stim_X = [], {"onset": [], "phase": [], "dwell_err": []}, [], []
    for sd in sorted(p for p in CAPTURE.glob("*/*") if (p / "meta.json").exists()):
        s, tm, tr, sx = analyse_session(sd)
        sessions.append(s)
        trials += tr
        stim_X += sx
        for k in timing:
            timing[k] += tm[k]
    sessions.sort(key=lambda s: s["date"] + s["label"])
    main_trials = [t for t in trials if not t["practice"]]
    spont = region_share(np.concatenate(stim_X)) if stim_X else None
    posed = posed_reference()
    smile_spont = [t["smile_p95"] for t in main_trials]
    result = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "sessions": sessions,
        "totals": {
            "sessions": len(sessions),
            "stim_trials": sum(s["n_stim"] for s in sessions),
            "main_trials": sum(s["n_main_stim"] for s in sessions),
            "rated": sum(s["n_rated"] for s in sessions),
            "rows_raw": sum(s["rows_raw"] for s in sessions),
            "rows_unique": sum(s["rows_unique"] for s in sessions),
            "auto_pauses": sum(len(s["pauses"]) for s in sessions),
            "resume_headset": sum(s["resume_headset"] for s in sessions),
            "voice": sum(s["voice"] for s in sessions),
            "sensor_hz": summarize([s["sensor_hz"] for s in sessions if s.get("sensor_hz")]),
            "app_hz": summarize([s["app_hz"] for s in sessions if s.get("app_hz")]),
        },
        "timing": {k: summarize(v) for k, v in timing.items()},
        "regions": {"posed": posed and posed["share"], "spontaneous": spont},
        "smile": {
            "posed_happy": posed and posed["smile_happy"],
            "spont_p95": summarize(smile_spont),
        },
        "trials": main_trials,
        "sim": sim_results(),
        "sim_demo": sim_demo(),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    t = result["totals"]
    print(f"wrote {OUT / 'results.json'}")
    print(f"sessions {t['sessions']}  stim {t['stim_trials']} (main {t['main_trials']})  rated {t['rated']}  "
          f"pauses {t['auto_pauses']} (headset resume {t['resume_headset']})  voice {t['voice']}")
    print(f"sensor Hz {t['sensor_hz']}  app Hz {t['app_hz'] and t['app_hz']['median']}")
    for k, v in result["timing"].items():
        print(f"timing {k}: {v and {kk: v[kk] for kk in ('n', 'median', 'p90', 'min', 'max')}}")
    print("regions", result["regions"])
    print("smile", {k: (v if not isinstance(v, dict) else {kk: v[kk] for kk in ('n', 'median', 'max')}) for k, v in result['smile'].items()})
    for s in sessions:
        print(f"  {s['label']}  stim {s['stimulus_s']}s  planned {s['n_planned']}  est {s['est_expected_s']}s  "
              f"elapsed {s['elapsed_s']}  n_stim {s['n_stim']}  rated {s['n_rated']}  sensor {s.get('sensor_hz')}  "
              f"pauses {s['pauses']}  voice {s['voice']}  start {s['start_src']}")
    print("sim", result["sim"])
    sd = result["sim_demo"]
    if sd:
        print(f"sim_demo subjects {sd['subjects']} sessions {sd['sessions']} trials {sd['trials']} used {sd['n_used']} "
              f"groups {sd['n_group']}")
        for e in sd["early"]:
            print(f"  k={e['k']}: loso {e['loso']}  xstim {e['xstim']}  stimulus {e['stimulus']}")


if __name__ == "__main__":
    cio.utf8_stdout()
    main()
