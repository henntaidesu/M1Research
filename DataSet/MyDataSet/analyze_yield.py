"""预实验有效率分析（刺激重建方案 B.4 第 9 步）：按刺激统计「这个刺激值不值得留」。

输入：<root>/<subject>/<session>/{meta.json, review.json, fea.csv, events.csv, stimulus.csv, selfreport.csv, posed.csv}
（use_stimlib/playback.py 落盘的 Capture 格式）。读取规则见 capture_io.py（约定 §4.2 + v3 规格 §M）：默认跳过
withdrawn（撤回同意）/ meta_unreadable / review.json exclude=true / meta.kind=compare / pilot / norming / no_consent 的会话
（--include-pilot / --include-norming 保留）；fea.csv 丢弃 ft_src == 2 的行。
没有 trial 列的旧会话不出试次；没有 stimulus.csv 的会话（静息 / 表演阶段就停了）也读 posed.csv（D6）。
trial_class 为 practice（练习）/ closing（结束时的情绪恢复片段）的试次不进任何统计（只报数量）。

每个试次算：
    rated        有没有同一 trial 的自评
    quality ok   stimulus.csv 有 quality 列时 = (quality == "ok")（与写入端、prepare_trial_dataset 一致，D14）；
                 旧数据没有该列时退回 fea_cov ≥ --min-cov（缺 fea_cov 时按 100 ms 分箱覆盖率重算，约定 §2.2）
    usable       可用试次（约定 §2.5 + v3 §M）：quality == "ok" 且 attempt == 1 且已评分，且该受试者更早的会话里
                 没看过该刺激（prior_exposures == 0；--allow-prior-exposure 放开）；旧数据沿用 quality != bad；
                 quality == aborted（后端崩溃后补的行）不可用
    onset_src    headset / server / timeout
    rating_ms    自评用时
    V / A        自评效价 / 唤醒（1–9）
    hit          自评落在条件的目标区域：高 ≥ 6、低 ≤ 4（与 use_stimlib/conditions.hit 同阈值）；
                 NEU 要求效价 4–6 且唤醒 ≤ 4
    agree        自评 7 类 == 刺激的 target_emotion（从 --catalog 的 <id>.json 读；旧会话 target_emotion
                 列里若本来就是 7 类名也认）
    reactivity   面部反应度 = 刺激期每帧 Σ|blendshape − 注视期均值|（70 维 L1）的均值。注视期取该试次自己的
                 [fixation 开始, 进入 stimulus 阶段)——不含等头显确认首帧的加载期（D15）；找不到时用 onset 前 --fix-s 秒
事件锁定（events.csv 里头显打点的 evt:*，NON_STIM_EVENTS 里的诊断 / 控制打点除外）：
    evt_peak     事件后 0–3 s 内 L1(blendshape − 事件前 1 s 均值) 的峰值（5 帧滑动平均后）减去事件前 1 s 内同一量的均值，
                 即扣掉噪声底；evt_latency_s 是峰值时刻
表演段（posed.csv）：每段 Σ|blendshape − 静息期均值| 的均值，按提示类别汇总（表演能动到多大，作为自发反应的参照尺度）。
            静息期去掉暂停与 App 失焦区间（capture_io.rest_spans）。
            只算可用段（capture_io.posed_usable）：短于 max(200 ms, posed_hold_s × 0.5)（被停止 / 跳过截断）、
            hold 期间暂停过（interrupted / paused_ms 列，旧数据按 events.csv 暂停区间）、长于 posed_hold_s × 1.5 + 0.5 s
            的段不算，按原因计入 dropped。

汇总：按刺激、按 kind / trial_class、按条件、按受试者。另给每种 kind 反应最大的 5 个 blendshape；
条件 × 自评 7 类列联表（已评分的 / 只数可用的）与每条件可用试次（condition 列，旧会话 target_emotion 列）。
刺激版本：每个试次带 stim_sha（stimulus.csv 的 sha 列，旧会话按 meta.playlist 补）。同一 stimulus_id 在纳入的
会话里有多个 sha（重新生成过）时打印警告，「按刺激」表按 (id, sha 前 8 位) 分行（写成 "<id>@<sha8>"）。
淘汰建议（n ≥ --min-n 的刺激）：hit 率 < --drop-hit，或反应度在同 trial_class 的下四分位
（同类刺激不足 4 个时与全部刺激比）。不同 trial_class 的刺激期长短和诱发方式不同，反应度不跨类比较。

用法：
    python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --subjects p01 p02 --out yield.json
    python DataSet/MyDataSet/analyze_yield.py --out yield.csv      # 每刺激一行；另写 yield_trials.csv（每试次一行）
"""
import argparse
import csv
import glob
import json
import os
import sys
from collections import Counter, defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture_io as cio                                                      # noqa: E402

CLASS_NAMES = ["angry", "disgust", "fear", "happy", "neutral", "sad", "surprise"]
CONDITION_KEYS = ["HVHA", "HVLA", "LVHA", "LVLA", "NEU"]
FEA_DIM = 70
# 头显诊断打点（不是刺激事件）：片段播完、视频卡顿、onset 兜底、视频循环回绕、视频解码错误；
# v3 控制打点：指导语读完 instructions_done、受试者长按 B/Y 请求暂停 subject_pause；与 prepare_trial_dataset 同一集合
NON_STIM_EVENTS = {"complete", "video_stall", "onset_fallback", "video_loop", "video_error",
                   "instructions_done", "subject_pause", "subject_resume", "voice", "phase_applied", "door_closed"}
# 与 prepare_timeline_dataset.py 的 OVR_FACE_EXPRESSIONS 同序（OVRPlugin.FaceExpression2；定义在 capture_io）
OVR_FACE_EXPRESSIONS = cio.OVR_FACE_EXPRESSIONS
assert len(OVR_FACE_EXPRESSIONS) == FEA_DIM
MIN_FRAMES = 5


# ── 读取 ────────────────────────────────────────────────────────────
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_fea(path):
    """fea.csv → (ts int64, feats (N,70) f32)，按时间排序；63 维旧数据补零；丢弃 ft_src == 2 与重叠的 api_fea 行。"""
    fd = cio.load_fea(path)
    return (None, None) if fd is None else (fd.ts, fd.feats)


def window(ts, feats, a, b):
    if ts is None:
        return None, None
    lo, hi = np.searchsorted(ts, a), np.searchsorted(ts, b)
    return ts[lo:hi], feats[lo:hi]


def load_catalog(cat_dir):
    """catalog/<id>.json → {id: {target_emotion, kind, trial_class, condition}}（只读）。"""
    out = {}
    for p in glob.glob(os.path.join(cat_dir or "", "*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        out[os.path.splitext(os.path.basename(p))[0]] = d
    return out


def _int(v, default=None):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _float(v, default=None):
    try:
        x = float(v)
        return x if np.isfinite(x) else default
    except (TypeError, ValueError):
        return default


# ── 判定 ────────────────────────────────────────────────────────────
def hit(cond, v, a):
    """自评是否落在条件目标区域。高 ≥ 6、低 ≤ 4；NEU：效价 4–6 且唤醒 ≤ 4（与 conditions.hit 一致）。条件未知返回 None。"""
    return cio.cond_hit(cond, v, a)


def fixation_start(phase_rows, onset):
    """onset 之前最近一次 fixation 阶段的开始时刻（30 s 以内），没有返回 None。

    旧接口；主流程改用 cio.baseline_window（该试次自己的注视阶段，截到进入 stimulus 阶段为止）。
    """
    best = None
    for t, ph in phase_rows:
        if t > onset:
            break
        if ph == "fixation" and onset - t <= 30000:
            best = t
    return best


def smooth(x, k=5):
    if len(x) < k:
        return x
    return np.convolve(x, np.ones(k) / k, mode="same")


# ── 每个会话 ────────────────────────────────────────────────────────
def analyze_session(sdir, subject, cat, args, meta=None, seen_before=None, nonmain=None):
    """一场会话 → (trials, evts, posed)。practice / closing 试次不进 trials，只计入 nonmain（Counter）。
    seen_before = {stimulus_id: 本场之前该受试者已曝光次数}（capture_io.prior_exposure_index）。"""
    session = os.path.basename(sdir)
    seen_before = seen_before or {}
    stim = read_csv(os.path.join(sdir, "stimulus.csv"))
    if stim and "trial" not in stim[0]:
        stim = []                                      # 旧格式（没有 trial 列）不出试次，表演段照读
    main = [r for r in stim if cio.is_main_trial(r)]
    if nonmain is not None:
        nonmain.update(cio.trial_class_of(r) for r in stim if not cio.is_main_trial(r))
    stim = main
    ts, feats = load_fea(os.path.join(sdir, "fea.csv"))
    if ts is None and not stim:
        return None
    events = read_csv(os.path.join(sdir, "events.csv"))
    reports = {}
    for r in read_csv(os.path.join(sdir, "selfreport.csv")):
        reports[r.get("trial")] = r                    # 同一 trial 多次提交时取最后一次
    prows = cio.phase_rows(events)
    has_quality = bool(stim) and "quality" in stim[0]
    new_fmt = cio.is_new_stimulus_format(stim)
    pl_sha = cio.playlist_sha_by_trial(meta)

    trials = []
    for r in stim:
        sid = r.get("image_id") or ""
        on, off = _int(r.get("onset_ms")), _int(r.get("offset_ms"))
        if on is None or off is None:
            continue
        raw_cond = cio.row_condition(r)                    # condition 列（spec A4）；旧会话是 target_emotion 列
        c = cat.get(sid) or {}
        cond = raw_cond if raw_cond in CONDITION_KEYS else (c.get("condition") or "")
        target = c.get("target_emotion") or (raw_cond if raw_cond in CLASS_NAMES else "")
        kind = r.get("kind") or c.get("kind") or ("skybox_image" if ":image" in sid else
                                                  "skybox_video" if ":video" in sid else "")
        tclass = r.get("trial_class") or c.get("trial_class") or "immersive"
        wt, wf = window(ts, feats, on, off)
        n_frames = 0 if wt is None else len(wt)
        cov = _float(r.get("fea_cov"))
        if cov is None:
            cov = cio.coverage_bins(ts, on, off)        # 不再按名义帧率算（D1）
        fs, fe, _src = cio.baseline_window(prows, r.get("trial"), on, args.fix_s, tail_s=args.fix_tail_s)
        _, bf = window(ts, feats, fs, fe)
        react, react_dims = None, None
        if wf is not None and len(wf) >= MIN_FRAMES and bf is not None and len(bf) >= MIN_FRAMES:
            dev = np.abs(wf - bf.mean(axis=0))
            react = float(dev.sum(axis=1).mean())
            react_dims = dev.mean(axis=0)
        rep = reports.get(r.get("trial"))
        quality = (r.get("quality") or "").strip()
        quality_ok = (quality == "ok") if has_quality else bool(cov >= args.min_cov)
        prior = int(seen_before.get(sid, 0))
        if has_quality:
            usable = cio.trial_usable(r, rep is not None, new_fmt, prior=prior,
                                      allow_prior=args.allow_prior_exposure)[0]
        else:
            usable = (quality_ok and (_int(r.get("attempt"), 1) or 1) == 1 and rep is not None
                      and (prior == 0 or args.allow_prior_exposure))
        v = a = None
        l7 = ""
        rms = None
        mode = ""
        if rep:
            v, a = _int(rep.get("valence")), _int(rep.get("arousal"))
            l7 = rep.get("label7") or ""
            rms = _float(rep.get("rating_ms"))
            mode = rep.get("rating_mode") or ""
        trials.append({
            "subject": subject, "session": session, "trial": _int(r.get("trial"), 0),
            "attempt": _int(r.get("attempt"), 1), "stimulus_id": sid, "stim_sha": cio.stim_sha(r, pl_sha),
            "kind": kind, "trial_class": tclass,
            "condition": cond, "target_emotion": target, "onset_src": r.get("onset_src") or "?",
            "onset_ms": on, "dur_s": round((off - on) / 1000, 3), "fea_cov": round(float(cov), 3),
            "quality": quality, "exposed": cio.was_exposed(r), "quality_ok": bool(quality_ok), "usable": bool(usable),
            "prior_exposures": prior,
            "rating_src": (rep.get("rating_src") or "") if rep else "",
            "rated": rep is not None, "valence": v, "arousal": a,
            "label7": l7, "rating_ms": rms, "rating_mode": mode,
            "hit": hit(cond, v, a) if rep else None,
            "agree": (l7 == target) if (rep and target and l7 in CLASS_NAMES) else None,
            "reactivity": None if react is None else round(react, 5),
            "_dims": react_dims, "evt": [],
        })

    # 事件锁定
    by_trial = {(t["trial"]): t for t in trials}
    evts = []
    for e in events:
        ev = e.get("event") or ""
        if not ev.startswith("evt:") or ev[4:] in NON_STIM_EVENTS or (e.get("src") or "headset") != "headset":
            continue
        t0 = _int(e.get("ts_ms"))
        if t0 is None:
            continue
        _, pf = window(ts, feats, t0 - int(args.evt_pre_s * 1000), t0)
        qt, qf = window(ts, feats, t0, t0 + int(args.evt_post_s * 1000))
        rec = {"subject": subject, "session": session, "trial": _int(e.get("trial"), 0),
               "stimulus_id": e.get("stimulus_id") or "", "key": ev[4:], "peak": None, "latency_s": None}
        if pf is not None and len(pf) >= MIN_FRAMES and qf is not None and len(qf) >= MIN_FRAMES:
            base = pf.mean(axis=0)
            floor = float(np.abs(pf - base).sum(axis=1).mean())
            post = smooth(np.abs(qf - base).sum(axis=1))
            k = int(np.argmax(post))
            rec["peak"] = round(float(post[k]) - floor, 5)
            rec["latency_s"] = round((int(qt[k]) - t0) / 1000, 3)
        evts.append(rec)
        tr = by_trial.get(rec["trial"])
        if tr is not None and tr["stimulus_id"] == rec["stimulus_id"]:
            tr["evt"].append(rec)

    # 表演段：相对静息期均值（第一段可用的静息；去掉暂停与 App 失焦区间）
    rest_mean = None
    end_fb = int(ts[-1]) if ts is not None and len(ts) else None
    for a0, b0, _ph0 in cio.rest_spans(events, end_fallback=end_fb):
        _, rf = window(ts, feats, a0, b0 if b0 != float("inf") else a0 + 60000)
        if rf is not None and len(rf) >= MIN_FRAMES:
            rest_mean = rf.mean(axis=0)
            break
    if rest_mean is None and feats is not None:
        rest_mean = np.median(feats, axis=0)
    # 截断（posed_short）/ 被暂停打断（posed_interrupted）/ 异常长（posed_long）的段照样列出，但不算反应度
    # （capture_io.posed_usable，与 prepare_trial_dataset 同一规则）
    posed = []
    for p, ok, why in cio.posed_rows(sdir, meta, events):
        on, off = _int(p.get("onset_ms")), _int(p.get("offset_ms"))
        val = None
        if ok:
            _, pf = window(ts, feats, on, off)
            if pf is not None and len(pf) >= MIN_FRAMES and rest_mean is not None:
                val = round(float(np.abs(pf - rest_mean).sum(axis=1).mean()), 5)
        posed.append({"subject": subject, "session": session, "emotion": p.get("emotion") or "",
                      "rep": _int(p.get("rep"), 0), "onset_ms": on,
                      "dur_s": None if on is None or off is None else round((off - on) / 1000, 3),
                      "fea_cov": _float(p.get("fea_cov")), "usable": ok, "drop_reason": why or "",
                      "reactivity": val})
    return trials, evts, posed


# ── 汇总 ────────────────────────────────────────────────────────────
def _mean(xs):
    xs = [x for x in xs if x is not None]
    return float(np.mean(xs)) if xs else None


def _sd(xs):
    xs = [x for x in xs if x is not None]
    return float(np.std(xs, ddof=1)) if len(xs) > 1 else None


def _rate(xs):
    xs = [x for x in xs if x is not None]
    return (sum(1 for x in xs if x) / len(xs)) if xs else None


STATS_BASIS = {"usable": True}       # main() 按 --all-rated 改；summarize 用


def summarize(ts):
    usable = [t for t in ts if t.get("usable")]
    # 刺激 / 条件层面的评分统计（V/A 均值、命中率、一致率）与反应度默认只用「可用」试次（与训练集同一规则：
    # quality=ok、attempt=1、已评分、以前没看过）——重看会习惯化、被打断的评分不可靠（审查 2026-11-26）；
    # --all-rated 退回旧口径（所有已评分 / 所有 quality ok 的试次）。
    if STATS_BASIS["usable"]:
        rated = [t for t in usable if t["rated"]]
        ok = usable
    else:
        rated = [t for t in ts if t["rated"]]
        ok = [t for t in ts if t["quality_ok"]]
    evp = [e["peak"] for t in ts for e in t["evt"]]
    return {
        "n": len(ts), "n_subjects": len({t["subject"] for t in ts}),
        "rated_pct": sum(1 for t in ts if t["rated"]) / len(ts) if ts else None,
        "stats_basis": "usable" if STATS_BASIS["usable"] else "all_rated", "n_stats": len(rated),
        "ok_pct": sum(1 for t in ts if t["quality_ok"]) / len(ts) if ts else None,
        "usable_pct": len(usable) / len(ts) if ts else None,
        "onset_src": dict(Counter(t["onset_src"] for t in ts)),
        "quality": dict(Counter(t.get("quality") or "?" for t in ts)),
        "rating_s": None if _mean([t["rating_ms"] for t in rated]) is None
        else _mean([t["rating_ms"] for t in rated]) / 1000,
        "v_mean": _mean([t["valence"] for t in rated]), "v_sd": _sd([t["valence"] for t in rated]),
        "a_mean": _mean([t["arousal"] for t in rated]), "a_sd": _sd([t["arousal"] for t in rated]),
        "hit": _rate([t["hit"] for t in rated]), "n_hit_eval": sum(1 for t in rated if t["hit"] is not None),
        "agree": _rate([t["agree"] for t in rated]), "n_agree_eval": sum(1 for t in rated if t["agree"] is not None),
        "reactivity": _mean([t["reactivity"] for t in ok]),
        "reactivity_sd": _sd([t["reactivity"] for t in ok]),
        "evt_peak": _mean(evp), "n_evt": sum(1 for x in evp if x is not None),
    }


def group(trials, key):
    g = defaultdict(list)
    for t in trials:
        g[key(t)].append(t)
    return {k: summarize(v) for k, v in sorted(g.items())}


def top_dims(trials, k=5):
    out = {}
    g = defaultdict(list)
    for t in trials:
        if t["quality_ok"] and t["_dims"] is not None:
            g[t["kind"] or "?"].append(t["_dims"])
    for kind, ds in sorted(g.items()):
        m = np.mean(ds, axis=0)
        idx = np.argsort(m)[::-1][:k]
        out[kind] = [(OVR_FACE_EXPRESSIONS[i], round(float(m[i]), 4)) for i in idx]
    return out


def flag_drops(per_stim, stim_class, min_n, drop_hit, stim_cond=None):
    """n ≥ min_n 的刺激：hit 率 < drop_hit，或反应度在同 trial_class **同条件**的下四分位（同组 < 4 个时退回同
    trial_class，再退回全部）。2026-11-26：以前只按 trial_class 比，全部场景都是 immersive，低唤醒 / 中性场景的
    反应度天然低，按全体下四分位淘汰会系统性删掉这些条件、破坏条件平衡。"""
    stim_cond = stim_cond or {}
    # 资格看「参与统计的试次数」：默认 hit / 反应度只用可用试次（STATS_BASIS），n 是全部呈现次数，
    # 用 n 判资格会让 1–2 个可用试次就触发淘汰建议（审查 2026-11-26 复审）
    elig = {s: r for s, r in per_stim.items() if (r.get("n_stats", r["n"]) if STATS_BASIS["usable"] else r["n"]) >= min_n}
    reac_all = [r["reactivity"] for r in elig.values() if r["reactivity"] is not None]
    by_cls = defaultdict(list)
    by_cc = defaultdict(list)
    for s, r in elig.items():
        if r["reactivity"] is not None:
            by_cls[stim_class[s]].append(r["reactivity"])
            by_cc[(stim_class[s], stim_cond.get(s, ""))].append(r["reactivity"])
    for s, r in per_stim.items():
        r["drop"], r["drop_reason"] = False, ""
        if s not in elig:
            r["drop_reason"] = f"n_stats<{min_n}" if STATS_BASIS["usable"] else f"n<{min_n}"
            continue
        why = []
        if r["hit"] is not None and r["hit"] < drop_hit:
            why.append(f"hit {r['hit']:.2f}<{drop_hit}")
        cc = by_cc[(stim_class[s], stim_cond.get(s, ""))]
        ref = cc if len(cc) >= 4 else (by_cls[stim_class[s]] if len(by_cls[stim_class[s]]) >= 4 else reac_all)
        if r["reactivity"] is not None and len(ref) >= 2:
            q1 = float(np.percentile(ref, 25))
            if r["reactivity"] <= q1:
                why.append(f"reactivity≤Q1 {q1:.3f}" + (" (同条件)" if ref is cc else ("" if ref is not reac_all else " (all)")))
        r["drop"] = bool(why)
        r["drop_reason"] = "; ".join(why)
    return per_stim


# ── 输出 ────────────────────────────────────────────────────────────
def _f(v, d=2, pct=False):
    if v is None:
        return "–"
    return f"{v * 100:.0f}%" if pct else f"{v:.{d}f}"


def _pm(m, s):
    return "–" if m is None else f"{m:.1f}±{_f(s, 1)}"


def _src(d):
    return " ".join(f"{k}:{v}" for k, v in sorted(d.items()))


SUM_COLS = [("n", lambda r: str(r["n"])), ("subj", lambda r: str(r["n_subjects"])),
            ("rated", lambda r: _f(r["rated_pct"], pct=True)), ("ok", lambda r: _f(r["ok_pct"], pct=True)),
            ("usable", lambda r: _f(r.get("usable_pct"), pct=True)),
            ("onset_src", lambda r: _src(r["onset_src"])), ("rate_s", lambda r: _f(r["rating_s"], 1)),
            ("V", lambda r: _pm(r["v_mean"], r["v_sd"])), ("A", lambda r: _pm(r["a_mean"], r["a_sd"])),
            ("hit", lambda r: _f(r["hit"], pct=True)), ("agree7", lambda r: _f(r["agree"], pct=True)),
            ("react", lambda r: _f(r["reactivity"], 3)), ("evt_peak", lambda r: _f(r["evt_peak"], 3))]


def md_table(title, rows, first, extra=()):
    cols = [first] + [c for c, _ in SUM_COLS] + [c for c, _ in extra]
    lines = [f"\n### {title}\n", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for k, r in rows.items():
        cells = [str(k) or "(空)"] + [fn(r) for _, fn in SUM_COLS] + [fn(r) for _, fn in extra]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="预实验有效率：按刺激 / 类型 / 条件 / 受试者统计诱发效果与数据质量")
    ap.add_argument("--root", default="DataSet/MyDataSet/Capture")
    ap.add_argument("--catalog", default="DataSet/MyDataSet/Stimulus/catalog",
                    help="刺激清单目录（读 target_emotion；只读）")
    ap.add_argument("--subjects", nargs="*", help="只分析这些受试者")
    ap.add_argument("--min-cov", type=float, default=0.8, help="旧数据（无 quality 列）判 quality ok 的 fea_cov 下限")
    ap.add_argument("--rate-hz", type=float, default=60.0,
                    help="（已不使用，仅为兼容旧命令保留）缺 fea_cov 时改按 100 ms 分箱重算覆盖率")
    ap.add_argument("--include-pilot", action="store_true", help="保留 pilot 会话（默认跳过）")
    ap.add_argument("--include-norming", action="store_true", help="保留 norming（常模评定）会话（默认跳过）")
    ap.add_argument("--allow-prior-exposure", action="store_true",
                    help="以前的会话里看过的刺激也算可用（默认不算：prior_exposures > 0 → 不可用）")
    ap.add_argument("--fix-s", type=float, default=3.0, help="找不到注视阶段时，用 onset 前多少秒作基线")
    ap.add_argument("--fix-tail-s", type=float, default=3.0,
                    help="反应度基线只取注视阶段的最后多少秒（0 = 整个注视阶段；默认 3，与 prepare_trial_dataset 一致）")
    ap.add_argument("--evt-pre-s", type=float, default=1.0)
    ap.add_argument("--evt-post-s", type=float, default=3.0)
    ap.add_argument("--first-attempt-only", action="store_true", help="只统计 attempt=1（默认重看试次也算一次呈现）")
    ap.add_argument("--all-rated", action="store_true",
                    help="V/A、命中率、反应度用所有已评分 / quality ok 的试次（默认只用可用试次，与训练集同一规则）")
    ap.add_argument("--min-n", type=int, default=3, help="刺激至少呈现几次才给淘汰建议")
    ap.add_argument("--drop-hit", type=float, default=0.5, help="hit 率低于此值建议淘汰")
    ap.add_argument("--out", help="另存结果：.json = 全部汇总 + 每试次；.csv = 每刺激一行（另写 <stem>_trials.csv）")
    args = ap.parse_args()
    STATS_BASIS["usable"] = not args.all_rated
    cio.utf8_stdout()

    cat = load_catalog(args.catalog)
    trials, evts, posed, sessions = [], [], [], 0
    nonmain = Counter()                                               # practice / closing 试次数（不进统计）
    all_sessions = cio.list_sessions(args.root, include_pilot=args.include_pilot, subjects=args.subjects,
                                     include_norming=args.include_norming)
    skipped = cio.report_skipped(all_sessions, file=sys.stderr)       # 标准输出只放 markdown 报告
    # 以前的曝光：该受试者全部会话都算（含被跳过的；有 ack 无行的曝光也算）
    prior = cio.prior_exposure_index(cio.list_sessions(args.root, include_pilot=True, include_norming=True,
                                                       subjects=args.subjects))
    for w in cio.subject_id_warnings(all_sessions):
        print(f"[警告] {w}", file=sys.stderr)
    for s in all_sessions:
        if s["skip"]:
            continue
        sdir, subject = s["dir"], s["subject"]
        # meta / review.json 损坏（review 损坏时其 exclude 标记读不到）、meta.fea_dim / emotion_order 不符（D19）
        for w in s["errors"] + cio.contract_warnings(s):
            print(f"[警告] {subject}/{s['session']}：{w}", file=sys.stderr)
        res = analyze_session(sdir, subject, cat, args, s["meta"], prior.get((subject, s["session"]), {}), nonmain)
        if res is None:
            continue
        sessions += 1
        trials += res[0]
        evts += res[1]
        posed += res[2]
    if args.first_attempt_only:
        trials = [t for t in trials if t["attempt"] == 1]
    if not trials and not posed:
        print(f"[无数据] {args.root} 下没有带 trial 列的会话，也没有表演段", file=sys.stderr)
        raise SystemExit(1)
    if not trials:
        print(f"[提示] {args.root} 下没有带 trial 列的会话，只汇总表演段", file=sys.stderr)

    # 同一 stimulus_id 有多个版本（重新生成过）：警告，并在「按刺激」里按 (id, sha) 分行
    sha_warns = cio.sha_warnings([(t["stimulus_id"], t["stim_sha"], f"{t['subject']}/{t['session']}") for t in trials])
    for w in sha_warns:
        print(f"[警告] {w}", file=sys.stderr)
    multi = {sid for sid in {t["stimulus_id"] for t in trials}
             if len({t["stim_sha"] for t in trials if t["stimulus_id"] == sid and t["stim_sha"]}) > 1}
    for t in trials:
        t["stim_key"] = (f"{t['stimulus_id']}@{(t['stim_sha'] or '?')[:8]}" if t["stimulus_id"] in multi
                         else t["stimulus_id"])
    per_stim = group(trials, lambda t: t["stim_key"])
    stim_class = {t["stim_key"]: t["trial_class"] for t in trials}
    stim_kind = {t["stim_key"]: t["kind"] for t in trials}
    stim_cond = {t["stim_key"]: t["condition"] for t in trials}
    stim_target = {t["stim_key"]: t["target_emotion"] for t in trials}
    flag_drops(per_stim, stim_class, args.min_n, args.drop_hit, stim_cond)
    for s, r in per_stim.items():
        r.update(kind=stim_kind[s], trial_class=stim_class[s], condition=stim_cond[s], target_emotion=stim_target[s])
    per_kind = group(trials, lambda t: f"{t['kind']} / {t['trial_class']}")
    per_cond = group(trials, lambda t: t["condition"])
    per_subj = group(trials, lambda t: t["subject"])
    tops = top_dims(trials)
    evt_g = defaultdict(list)
    for e in evts:
        evt_g[(e["stimulus_id"], e["key"])].append(e)
    per_evt = {f"{s} / {k}": {"n": len(v), "peak": _mean([e["peak"] for e in v]),
                              "peak_sd": _sd([e["peak"] for e in v]),
                              "latency_s": _mean([e["latency_s"] for e in v])} for (s, k), v in sorted(evt_g.items())}
    # 表演段只用可用段（capture_io.posed_usable）；不可用的按原因计数，某类全被丢掉时该类 n = 0
    pos_g = defaultdict(list)
    pos_drop = defaultdict(Counter)
    for p in posed:
        pos_g.setdefault(p["emotion"], [])
        if p["usable"]:
            pos_g[p["emotion"]].append(p["reactivity"])
        else:
            pos_drop[p["emotion"]][p["drop_reason"]] += 1
    per_posed = {e: {"n": len(v), "reactivity": _mean(v), "sd": _sd(v), "dropped": dict(pos_drop[e])}
                 for e, v in sorted(pos_g.items(), key=lambda kv: CLASS_NAMES.index(kv[0])
                                    if kv[0] in CLASS_NAMES else 99)}
    posed_dropped = dict(sum(pos_drop.values(), Counter()))
    usable_posed = [p for p in posed if p["usable"]]
    # 条件 × 自评 7 类列联表（已评分的试次；「usable」表只数可用试次），每条件可用试次（spec §M）
    conds = [c for c in CONDITION_KEYS if any(t["condition"] == c for t in trials)] + sorted(
        {t["condition"] or "?" for t in trials} - set(CONDITION_KEYS))
    l7_cols = CLASS_NAMES + ["(未选)"]

    def _l7(t):
        return t["label7"] if t["label7"] in CLASS_NAMES else "(未选)"
    cond_l7 = {c: {k: sum(1 for t in trials if t["rated"] and (t["condition"] or "?") == c and _l7(t) == k)
                   for k in l7_cols} for c in conds}
    cond_l7_usable = {c: {k: sum(1 for t in trials if t["usable"] and (t["condition"] or "?") == c and _l7(t) == k)
                          for k in l7_cols} for c in conds}
    usable_by_cond = {c: {"usable": sum(1 for t in trials if t["usable"] and (t["condition"] or "?") == c),
                          "n": sum(1 for t in trials if (t["condition"] or "?") == c),
                          "subjects": len({t["subject"] for t in trials if t["usable"] and (t["condition"] or "?") == c}),
                          "prior_exposed": sum(1 for t in trials if t["prior_exposures"] and (t["condition"] or "?") == c)}
                      for c in conds}

    # ── markdown ──
    subs = sorted({t["subject"] for t in trials})
    out = [f"# 预实验有效率报告\n",
           f"- 数据：`{args.root}`，{len(subs)} 名受试者 / {sessions} 场 / {len(trials)} 次呈现"
           f"（{'仅 attempt=1' if args.first_attempt_only else '含重看'}）",
           f"- 跳过的会话：{skipped or '无'}（withdrawn / meta_unreadable / exclude / compare / pilot / norming / no_consent）",
           f"- practice / closing 试次不进统计：{dict(nonmain) or '无'}",
           f"- ok = stimulus.csv 的 quality == ok（旧数据无该列时 fea_cov ≥ {args.min_cov}）；"
           f"usable = ok 且 attempt == 1 且已评分且以前没看过"
           f"{'（--allow-prior-exposure：以前看过的也算）' if args.allow_prior_exposure else ''}；"
           f"hit：高 ≥ 6、低 ≤ 4，NEU 为 V 4–6 且 A ≤ 4；"
           f"反应度 = 刺激期 Σ|blendshape − 注视基线|（70 维 L1）均值；V/A、hit、反应度默认只用 usable 试次（--all-rated 用全部已评分 / ok 试次），注视基线取最后 --fix-tail-s 秒",
           f"- 淘汰建议：n ≥ {args.min_n} 且（hit < {args.drop_hit:.0%} 或反应度 ≤ 同 trial_class 同条件的下四分位）"]
    if sha_warns:
        out.append("- **刺激版本混用**：" + "；".join(sha_warns) + "（「按刺激」表按 `<id>@<sha 前 8 位>` 分行）")
    drops = [s for s, r in per_stim.items() if r["drop"]]
    out.append(f"- **建议淘汰 {len(drops)} 个**：" + (", ".join(f"`{s}`（{per_stim[s]['drop_reason']}）"
                                                       for s in drops) if drops else "无"))
    out.append(md_table("按刺激", per_stim, "stimulus",
                        extra=[("kind", lambda r: r["kind"]), ("cond", lambda r: r["condition"] or "–"),
                               ("target", lambda r: r["target_emotion"] or "–"),
                               ("drop", lambda r: ("**DROP** " + r["drop_reason"]) if r["drop"]
                                else r["drop_reason"])]))
    out.append(md_table("按 kind / trial_class", per_kind, "kind / class"))
    out.append(md_table("按条件", per_cond, "condition"))
    out.append("\n### 每条件可用试次\n")
    out += ["| condition | usable | n | usable 受试者数 | 以前看过 |", "|---|---|---|---|---|"]
    out += [f"| {c} | {r['usable']} | {r['n']} | {r['subjects']} | {r['prior_exposed']} |"
            for c, r in usable_by_cond.items()]
    for title, tab in (("条件 × 自评 7 类（已评分的试次）", cond_l7), ("条件 × 自评 7 类（只数可用试次）", cond_l7_usable)):
        out.append(f"\n### {title}\n")
        out += ["| condition | " + " | ".join(l7_cols) + " | 合计 |", "|---" * (len(l7_cols) + 2) + "|"]
        for c, r in tab.items():
            out.append(f"| {c} | " + " | ".join(str(r[k]) for k in l7_cols) + f" | {sum(r.values())} |")
    out.append(md_table("按受试者", per_subj, "subject"))
    out.append("\n### 各 kind 反应最大的 5 个 blendshape（刺激期 |blendshape − 注视基线| 均值）\n")
    for kind, lst in tops.items():
        out.append(f"- {kind}: " + ", ".join(f"{n} {v:.3f}" for n, v in lst))
    out.append("\n### 事件锁定反应（事件后 0–3 s 峰值 − 事件前 1 s 噪声底）\n")
    if per_evt:
        out += ["| stimulus / key | n | peak | latency_s |", "|---|---|---|---|"]
        out += [f"| {k} | {r['n']} | {_pm(r['peak'], r['peak_sd']) if r['peak'] is not None else '–'} "
                f"| {_f(r['latency_s'])} |" for k, r in per_evt.items()]
    else:
        out.append("（没有头显打点的 evt:* 事件）")
    out.append("\n### 表演校准（posed.csv，相对静息期均值）\n")
    if per_posed:
        out.append(f"- 只算可用段（capture_io.posed_usable）：{len(usable_posed)} / {len(posed)} 段；不可用："
                   + (_src(posed_dropped) if posed_dropped else "无")
                   + "（posed_short = 被停止 / 跳过截断，posed_interrupted = hold 期间暂停过，"
                     "posed_long = 长于 posed_hold_s × 1.5 + 0.5 s）\n")
        out += ["| emotion | n | reactivity | dropped |", "|---|---|---|---|"]
        out += [f"| {e} | {r['n']} | {_pm(r['reactivity'], r['sd']) if r['reactivity'] is not None else '–'} "
                f"| {_src(r['dropped']) or '–'} |" for e, r in per_posed.items()]
        sp = _mean([t["reactivity"] for t in trials if t["quality_ok"]])
        pr = _mean([p["reactivity"] for p in usable_posed if p["emotion"] != "neutral"])
        if sp is not None and pr:
            out.append(f"\n自发 / 表演（非 neutral）反应度之比：{sp / pr:.2f}（注意两者基线不同：注视期 vs 静息期）")
    else:
        out.append("（没有 posed.csv）")
    print("\n".join(out))

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        rows = [{k: v for k, v in t.items() if k not in ("_dims", "evt")} | {
            "evt_peak": _mean([e["peak"] for e in t["evt"]])} for t in trials]
        if args.out.lower().endswith(".json"):
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump({"params": vars(args), "skipped_sessions": skipped, "sha_warnings": sha_warns,
                           "per_stimulus": per_stim, "per_kind": per_kind,
                           "per_condition": per_cond, "per_subject": per_subj, "top_blendshapes": tops,
                           "usable_by_condition": usable_by_cond, "condition_label7": cond_l7,
                           "condition_label7_usable": cond_l7_usable, "nonmain_trials": dict(nonmain),
                           "events": per_evt, "posed": per_posed, "posed_dropped": posed_dropped,
                           "posed_segments": posed, "trials": rows, "event_trials": evts},
                          f, ensure_ascii=False, indent=1)
        else:
            cols = ["stimulus_id", "kind", "trial_class", "condition", "target_emotion", "n", "n_subjects",
                    "rated_pct", "ok_pct", "onset_src", "rating_s", "v_mean", "v_sd", "a_mean", "a_sd", "hit",
                    "n_hit_eval", "agree", "n_agree_eval", "reactivity", "reactivity_sd", "evt_peak", "n_evt",
                    "drop", "drop_reason"]
            with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                for s, r in per_stim.items():
                    r = dict(r, stimulus_id=s, onset_src=_src(r["onset_src"]))
                    w.writerow(["" if r.get(c) is None else (round(r[c], 4) if isinstance(r[c], float) else r[c])
                                for c in cols])
            tpath = os.path.splitext(args.out)[0] + "_trials.csv"
            if rows:
                with open(tpath, "w", encoding="utf-8-sig", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0]))
                    w.writeheader()
                    w.writerows(rows)
        print(f"\n[已保存] {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
