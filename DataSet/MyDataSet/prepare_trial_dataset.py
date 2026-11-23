"""把实验会话（Capture 格式，use_stimlib/playback.py 落盘）切成**试次级**训练样本（正式链路第 3 步）。

研究设计 §4/§5：样本单位 = 一个试次（看一个刺激的一次反应），标签按 trial 绑定，不按时间前向填充。
正式链路（Docs/采集链路真机化_接口约定_2026-11-22.md §4.1）：
    qc_sessions.py → analyze_yield.py → prepare_trial_dataset.py → CoreCode/backend/train_trial.py

输入：<root>/<subject>/<session>/{meta.json, review.json, fea.csv, events.csv, stimulus.csv, selfreport.csv, posed.csv}
输出 <out>/：
  trials.npz   每行一个试次
      X (N, T, 70) f32  刺激呈现期 [onset, onset+T) 的 FEA，按 --rate-hz 重采样；T = --max-s × --rate-hz
                        （默认 45 s × 30 Hz = 1350，15 s 的试次只有前 450 帧有效）；超出试次长度或采集空洞处为 0
      mask (N, T) bool  该帧是否有真实观测（空洞 > --max-gap-s 不插值）
      fix_mean (N, 70)  该试次注视期的均值（试次内基线校准）：取该试次自己的 [fixation 开始, 进入 stimulus 阶段)，
                        events.csv 里找不到时退回刺激前 --fix-s 秒（D15）；fix_ok (N,) bool 标出是否算出来了
      valence, arousal (N,) i64（1–9）；label7 (N,) i64（-1 = 未选）；intensity (N,) i64（0 = 未问）
      subj, session, stimulus_id, condition (N,) str；trial, attempt (N,) i64；fea_cov (N,) f32
      kind, trial_class, rating_mode, onset_src, rating_src (N,) str   刺激类型 / 试次模板 / 快评或完整 SAM /
                        onset 来源 / 评分来源 headset|operator（旧会话没有这些列时为空串）
      prior_exposures (N,) i64  该受试者在更早的会话里（含被跳过的会话）已看过该刺激几次——只用于核对，不参与过滤
      stim_sha (N,) str  呈现的刺激文件版本（stimulus.csv 的 sha 列；旧会话按 meta.playlist 补，都没有为空串）。
                        同一 stimulus_id 有多个 sha = 重新生成过，按刺激统计 / 留一刺激时别混在一起（会打印警告）
      rest_mean (N, 70) f32  最近的前一个静息段（同一会话里、onset 之前开始的 rest 阶段：开头的静息基线或休息后的
                        after_break 静息）的均值；rest_src (N,) str = "nearest" / "pooled"（该会话没有可用的前一个
                        静息段时退回该受试者全部静息段的均值，同 subjects.json）/ ""（都没有，rest_mean 为 0）。
                        静息段都去掉了暂停与 App 失焦区间（capture_io.rest_spans）
      gaze (N, T, 5) f32  [gaze_l_yaw, gaze_l_pitch, gaze_r_yaw, gaze_r_pitch, gaze_conf]，与 X 同一网格，缺失为 NaN
      head (N, T, 3) f32  [head_yaw, head_pitch, head_roll]（度，−180..180）
                        gaze / head 只在至少一个会话的 fea.csv 有这些列时输出
  posed.npz    每行一段表演校准：X, mask, emotion (i64), rep (i64), subj, session（与 trials.npz 同为 --rate-hz 网格，
               补零到最长一段，mask 标出有效帧）。按 capture_io.posed_usable 不收、计入 meta.dropped 的段：
                 posed_short        短于 max(200 ms, posed_hold_s × 0.5)（被停止 / 跳过截断的 hold）
                 posed_interrupted  hold 期间暂停 / 自动暂停过（interrupted / paused_ms 列；旧数据按 events.csv 暂停区间）
                 posed_long         长于 posed_hold_s × 1.5 + 500 ms
               有效帧比例 < --min-valid 或类别名不认识的计入 posed_invalid
  events.npz   事件锁定窗口（头显打点的 evt:<key>，如巨响时刻；NON_STIM_EVENTS 里的诊断打点不算刺激事件）：
      X (M, E, 70) f32  [事件 − --evt-pre-s, 事件 + --evt-post-s) 的 FEA；mask (M, E) bool
      subj, session, stimulus_id, key (M,) str；trial (M,) i64
  subjects.json 每名受试者静息期的 70 维均值 / 标准差（个人 z 分数用；静息段去掉暂停与 App 失焦区间）
  meta.json    含 build_id（本次运行的标识，三个 npz 里各存一份 0 维 build_id）与 files（本次实际写出的 npz）
  每次运行先删掉 <out>/ 里旧的三个 npz 再写；某项为空就不生成该文件。没有受试者通过 --min-trials 时
  不生成 trials.npz 且返回 1（即使写出了表演段 / 事件窗口）。train_trial.py 读取时按 build_id / n_trials / subjects
  核对 trials.npz 与 meta.json 是同一次生成的。

读取规则（约定 §4.2，见 capture_io.py）：
  - 默认跳过 review.json exclude=true、meta.kind=compare、pilot 的会话（--include-pilot 保留 pilot）。
  - 可用试次：quality == "ok" 且 attempt == 1 且已评分；旧数据（stimulus.csv 无 quality 或 exposed 列）
    沿用旧规则：quality != "bad" 且 attempt == 1 且已评分。--keep-repeats 放行 attempt > 1。
    另外重算刺激期有效帧比例，< --min-valid 的丢弃（研究设计 §3.7）。
  - 没有 stimulus.csv 的会话（静息 / 表演阶段就停了）照样读静息段和 posed.csv（D6）。
  - fea.csv 有 ft_src 列时丢弃 ft_src == 2（音频驱动）的行；与批量行重叠的 api_fea 兜底行丢弃（D17）。
  - 排除受试者之前先打印每名受试者的可用试次表；有效试次 < --min-trials 的受试者整人丢弃。

用法：
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
"""
import argparse
import json
import os
import sys
import time
import uuid
from collections import Counter, defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture_io as cio                                                      # noqa: E402

CLASS_NAMES = cio.CLASS_NAMES
FEA_DIM = cio.FEA_DIM
# 头显打点里不是刺激事件的诊断打点（片段播完、视频卡顿、onset 兜底、视频循环回绕、视频解码错误）；
# 与 analyze_yield.py 同一集合（接口约定：头显诊断事件）
NON_STIM_EVENTS = {"complete", "video_stall", "onset_fallback", "video_loop", "video_error"}
OUT_NPZ = ("trials.npz", "posed.npz", "events.npz")   # 每次运行先删再写，本次为空的那项就不存在

# 旧接口（其他脚本可能 import）
read_csv = cio.read_csv
grid_window = cio.grid_window


def load_fea(path):
    """兼容旧接口：→ (ts, feats)；丢弃 ft_src == 2 的行。"""
    fd = cio.load_fea(path)
    return (None, None) if fd is None else (fd.ts, fd.feats)


def mean_between(ts, feats, a, b):
    return cio.mean_between(ts, feats, a, b)


def phase_spans(events, phase):
    return cio.phase_spans(events, phase)


def prior_exposure_index(sessions):
    """{(subject, session): {stimulus_id: 本场之前该受试者已曝光次数}}。

    按会话开始时间累计，所有会话都算（包括 exclude / compare / pilot——人确实看过了）。
    后端的 attempt 只沿 resumed_from 链计算，这里多查一层「同一 ID 的独立会话」（约定 §2.3 subject_reuse）。
    """
    seen = defaultdict(Counter)
    out = {}
    for s in sessions:                       # list_sessions 已按 (subject, created_ms, session) 排序
        out[(s["subject"], s["session"])] = dict(seen[s["subject"]])
        for r in cio.read_csv(os.path.join(s["dir"], "stimulus.csv")):
            if r.get("image_id") and cio.was_exposed(r):
                seen[s["subject"]][r["image_id"]] += 1
    return out


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="实验会话 → 试次级训练样本（标签按 trial 绑定）")
    ap.add_argument("--root", default="DataSet/MyDataSet/Capture")
    ap.add_argument("--out", default="DataSet/MyDataSet/trial_dataset")
    ap.add_argument("--rate-hz", type=float, default=30.0)
    ap.add_argument("--max-s", type=float, default=45.0, help="每个试次最多取刺激开始后多少秒")
    ap.add_argument("--fix-s", type=float, default=3.0,
                    help="试次基线：找不到该试次注视阶段时，退回取刺激前多少秒")
    ap.add_argument("--max-gap-s", type=float, default=0.5)
    ap.add_argument("--min-valid", type=float, default=0.8, help="刺激期有效帧比例下限")
    ap.add_argument("--min-trials", type=int, default=cio.MIN_TRIALS,
                    help=f"受试者有效试次下限（研究设计 §3.7；默认取 protocol.MIN_TRIALS = {cio.MIN_TRIALS}）")
    ap.add_argument("--keep-repeats", action="store_true", help="保留 attempt>1 的重看试次")
    ap.add_argument("--include-pilot", action="store_true", help="保留 pilot 会话（默认跳过）")
    ap.add_argument("--min-conf", type=float, default=0.0,
                    help="丢弃 min(conf_lower, conf_upper) 低于该值的帧（默认 0 = 不过滤）")
    ap.add_argument("--evt-pre-s", type=float, default=1.0, help="事件锁定窗口：事件前多少秒")
    ap.add_argument("--evt-post-s", type=float, default=4.0, help="事件锁定窗口：事件后多少秒")
    args = ap.parse_args()

    T = int(round(args.max_s * args.rate_hz))
    gap_ms = args.max_gap_s * 1000
    trials = {k: [] for k in ("X", "mask", "fix_mean", "fix_ok", "valence", "arousal", "label7", "intensity", "subj",
                              "session", "stimulus_id", "condition", "trial", "attempt", "fea_cov",
                              "kind", "trial_class", "rating_mode", "onset_src", "rating_src", "prior_exposures",
                              "stim_sha", "rest_mean", "rest_src", "gaze", "head")}
    posed = {k: [] for k in ("X", "mask", "emotion", "rep", "subj", "session")}
    evts = {k: [] for k in ("X", "mask", "subj", "session", "stimulus_id", "key", "trial")}
    E = int(round((args.evt_pre_s + args.evt_post_s) * args.rate_hz))
    subj_stats = {}
    dropped = Counter()
    per_subj = defaultdict(lambda: Counter())         # 每名受试者：sessions / trials / rated / usable / kept
    fea_stats = Counter()
    any_gaze = any_head = False
    legacy_sessions, fix_src = [], Counter()
    sha_rows = []                                     # (stimulus_id, sha, "subject/session")：同一 id 多版本的警告

    if not os.path.isdir(args.root):
        print(f"[错误] 找不到采集根目录：{args.root}")
        raise SystemExit(2)
    sessions = cio.list_sessions(args.root, include_pilot=args.include_pilot)
    skipped = cio.report_skipped(sessions)
    for w in cio.subject_id_warnings(sessions):
        print(f"[警告] {w}")
    prior = prior_exposure_index(sessions)

    for s in sessions:
        if s["skip"]:
            continue
        sdir, subject, session = s["dir"], s["subject"], s["session"]
        for w in s["errors"] + cio.contract_warnings(s):
            print(f"[警告] {subject}/{session}：{w}")
        fd = cio.load_fea(os.path.join(sdir, "fea.csv"), min_conf=args.min_conf)
        if fd is None:
            print(f"[跳过] {subject}/{session}：没有可用的 fea.csv")
            continue
        for k in ("n_raw", "n_audio", "n_api_dup", "n_low_conf", "n_bad_row"):
            fea_stats[k] += fd.stats[k]
        ts, feats = fd.ts, fd.feats
        has_gaze, has_head = fd.has(*cio.GAZE_COLS), fd.has(*cio.HEAD_COLS)
        any_gaze |= has_gaze
        any_head |= has_head
        events = cio.read_csv(os.path.join(sdir, "events.csv"))
        prows = cio.phase_rows(events)
        per_subj[subject]["sessions"] += 1

        # 静息段：每个有 fea.csv 的会话都读（没有 stimulus.csv 的也读，D6）；去掉暂停与 App 失焦区间
        # （受试者在系统菜单里的帧不是静息）。rest_by_phase：每个 rest 阶段的均值，试次取最近的前一个
        rest_by_phase = {}
        for a, b, ph0 in cio.rest_spans(events, end_fallback=int(ts[-1])):
            lo, hi = np.searchsorted(ts, a), np.searchsorted(ts, b)
            if hi - lo > 30:
                subj_stats.setdefault(subject, []).append(feats[lo:hi])
                rest_by_phase.setdefault(ph0, []).append(feats[lo:hi])
        rest_phases = sorted((ph0, np.concatenate(v).mean(0)) for ph0, v in rest_by_phase.items())
        rest_starts = [ph0 for ph0, _ in rest_phases]

        # 试次
        stim = cio.read_csv(os.path.join(sdir, "stimulus.csv"))
        if stim and "trial" in stim[0]:
            new_fmt = cio.is_new_stimulus_format(stim)
            if not new_fmt:
                legacy_sessions.append(f"{subject}/{session}")
            reports = cio.reports_by_trial(cio.read_csv(os.path.join(sdir, "selfreport.csv")))
            seen_before = prior.get((subject, session), {})
            pl_sha = cio.playlist_sha_by_trial(s["meta"])
            for r in stim:
                sha = cio.stim_sha(r, pl_sha)
                trial_key = str(r.get("trial") or "")
                rep = reports.get(trial_key)
                per_subj[subject]["trials"] += 1
                per_subj[subject]["rated"] += int(rep is not None)
                ok, why = cio.trial_usable(r, rep is not None, new_fmt, args.keep_repeats)
                if not ok:
                    dropped[why] += 1
                    continue
                per_subj[subject]["usable"] += 1
                on, off = cio.to_int(r.get("onset_ms")), cio.to_int(r.get("offset_ms"))
                if on is None or off is None:
                    dropped["no_onset"] += 1
                    continue
                n = max(0, min(T, int((off - on) / 1000 * args.rate_hz)))
                x, mk = cio.grid_window(ts, feats, on, T, args.rate_hz, gap_ms)
                mk[n:] = False
                x[n:] = 0.0
                if n == 0 or mk[:n].mean() < args.min_valid:
                    dropped["invalid"] += 1
                    continue
                per_subj[subject]["kept"] += 1
                a, b, src = cio.baseline_window(prows, trial_key, on, args.fix_s)
                fix_src[src] += 1
                fm = cio.mean_between(ts, feats, a, b)
                trials["X"].append(x)
                trials["mask"].append(mk)
                trials["fix_mean"].append(fm if fm is not None else np.zeros(FEA_DIM, dtype="float32"))
                trials["fix_ok"].append(fm is not None)
                trials["valence"].append(cio.to_int(rep.get("valence"), 0))
                trials["arousal"].append(cio.to_int(rep.get("arousal"), 0))
                trials["label7"].append(CLASS_NAMES.index(rep["label7"]) if rep.get("label7") in CLASS_NAMES else -1)
                trials["intensity"].append(cio.to_int(rep.get("intensity"), 0) or 0)
                trials["subj"].append(subject)
                trials["session"].append(session)
                trials["stimulus_id"].append(r.get("image_id") or "")
                trials["condition"].append(r.get("target_emotion", ""))
                trials["trial"].append(cio.to_int(trial_key, 0))
                trials["attempt"].append(cio.to_int(r.get("attempt"), 1) or 1)
                trials["fea_cov"].append(cio.to_float(r.get("fea_cov"), float("nan")))
                trials["kind"].append(r.get("kind") or "")
                trials["trial_class"].append(r.get("trial_class") or "")
                trials["rating_mode"].append(rep.get("rating_mode") or "")
                trials["onset_src"].append(r.get("onset_src") or "")
                trials["rating_src"].append(rep.get("rating_src") or "")
                trials["prior_exposures"].append(int(seen_before.get(r.get("image_id") or "", 0)))
                trials["stim_sha"].append(sha)
                sha_rows.append((r.get("image_id") or "", sha, f"{subject}/{session}"))
                k = int(np.searchsorted(rest_starts, on, side="right")) - 1
                trials["rest_mean"].append(rest_phases[k][1].astype("float32") if k >= 0 else None)
                trials["rest_src"].append("nearest" if k >= 0 else "")
                trials["gaze"].append(cio.grid_extra(fd, cio.GAZE_COLS, on, T, args.rate_hz, gap_ms, mk)
                                      if has_gaze else None)
                trials["head"].append(cio.grid_extra(fd, cio.HEAD_COLS, on, T, args.rate_hz, gap_ms, mk, angular=True)
                                      if has_head else None)

        # 事件锁定窗口
        for e in events:
            ev = e.get("event") or ""
            if not ev.startswith("evt:") or e.get("src") != "headset" or ev[4:] in NON_STIM_EVENTS:
                continue
            t_ev = cio.to_int(e.get("ts_ms"))
            if t_ev is None:
                continue
            x, mk = cio.grid_window(ts, feats, t_ev - int(args.evt_pre_s * 1000), E, args.rate_hz, gap_ms)
            if mk.mean() < args.min_valid:
                dropped["evt_invalid"] += 1
                continue
            evts["X"].append(x)
            evts["mask"].append(mk)
            evts["subj"].append(subject)
            evts["session"].append(session)
            evts["stimulus_id"].append(e.get("stimulus_id") or "")
            evts["key"].append(ev[4:])
            evts["trial"].append(cio.to_int(e.get("trial"), 0) or 0)

        # 表演段：没有 stimulus.csv 的会话也读（D6）；按 capture_io.posed_usable 丢弃被截断（posed_short）、
        # 被暂停打断（posed_interrupted）、异常长（posed_long）的段
        for p, ok, why in cio.posed_rows(sdir, s["meta"], events):
            if not ok:
                dropped[why] += 1
                continue
            on, off = cio.to_int(p.get("onset_ms")), cio.to_int(p.get("offset_ms"))
            n = max(1, int((off - on) / 1000 * args.rate_hz))
            x, mk = cio.grid_window(ts, feats, on, n, args.rate_hz, gap_ms)
            if mk.mean() < args.min_valid or p.get("emotion") not in CLASS_NAMES:
                dropped["posed_invalid"] += 1
                continue
            posed["X"].append(x)
            posed["mask"].append(mk)
            posed["emotion"].append(CLASS_NAMES.index(p["emotion"]))
            posed["rep"].append(cio.to_int(p.get("rep"), 0) or 0)
            posed["subj"].append(subject)
            posed["session"].append(session)

    # 每名受试者的可用试次（排除之前先打印，D4）
    print(f"\n受试者可用试次（规则：{cio.USABLE_RULE}；kept = 可用且刺激期有效帧 ≥ {args.min_valid:.0%}）")
    print(f"| subject | sessions | trials | rated | usable | kept | ≥ {args.min_trials}? | posed | rest |")
    print("|---|---|---|---|---|---|---|---|---|")
    n_posed = Counter(posed["subj"])
    all_subj = sorted(set(per_subj) | set(n_posed))
    for sj in all_subj:
        c = per_subj[sj]
        print(f"| {sj} | {c['sessions']} | {c['trials']} | {c['rated']} | {c['usable']} | {c['kept']} | "
              f"{'是' if c['kept'] >= args.min_trials else '**否**'} | {n_posed.get(sj, 0)} | "
              f"{'有' if sj in subj_stats else '无'} |")

    keep_subj = {sj for sj in all_subj if per_subj[sj]["kept"] >= args.min_trials}
    excluded = sorted({sj for sj in per_subj if per_subj[sj]["trials"]} - keep_subj)
    sel = [i for i, sj in enumerate(trials["subj"]) if sj in keep_subj]

    os.makedirs(args.out, exist_ok=True)
    # 先删掉上一次留下的 npz：本次某项为空时不写该文件，旧文件若还在，train_trial 会读到与 meta.json 不符的旧数据
    for fn in OUT_NPZ:
        p = os.path.join(args.out, fn)
        if os.path.exists(p):
            os.remove(p)
    # 本次生成的标识：写进每个 npz 和 meta.json，train_trial 据此核对 trials.npz 是不是这一次的
    build_id = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    out_keys = [k for k in trials if k not in ("gaze", "head")]
    pooled = {sj: np.concatenate(v).mean(0).astype("float32") for sj, v in subj_stats.items()}
    for i, rm in enumerate(trials["rest_mean"]):         # 该会话没有前一个静息段：退回该受试者全部静息段的均值
        if rm is None:
            pm = pooled.get(trials["subj"][i])
            trials["rest_mean"][i] = pm if pm is not None else np.zeros(FEA_DIM, dtype="float32")
            trials["rest_src"][i] = "pooled" if pm is not None else ""
    sha_warns = cio.sha_warnings([sha_rows[i] for i in sel])
    for w in sha_warns:
        print(f"[警告] {w}")
    if sel:
        # 显式 dtype：Windows 上 numpy<2 的 np.asarray(int 列表) 默认是 int32，与文档的 i64 不符
        dtypes = {k: "int64" for k in ("valence", "arousal", "label7", "intensity", "trial", "attempt",
                                       "prior_exposures")}
        dtypes.update(fea_cov="float32", fix_mean="float32", rest_mean="float32", X="float32", mask=bool, fix_ok=bool)
        out = {k: np.asarray(trials[k], dtype=dtypes.get(k))[sel] for k in out_keys}
        for k, names, flag in (("gaze", cio.GAZE_COLS, any_gaze), ("head", cio.HEAD_COLS, any_head)):
            if flag:
                blank = np.full((T, len(names)), np.nan, dtype="float32")
                out[k] = np.stack([trials[k][i] if trials[k][i] is not None else blank for i in sel])
        np.savez_compressed(os.path.join(args.out, "trials.npz"), build_id=np.asarray(build_id), **out)
    if posed["X"]:
        # 表演段长短不一 → 补零到最长，mask 标出有效帧
        L = max(len(x) for x in posed["X"])
        X = np.zeros((len(posed["X"]), L, FEA_DIM), dtype="float32")
        M = np.zeros((len(posed["X"]), L), dtype=bool)
        for i, (x, m) in enumerate(zip(posed["X"], posed["mask"])):
            X[i, :len(x)], M[i, :len(m)] = x, m
        np.savez_compressed(os.path.join(args.out, "posed.npz"), build_id=np.asarray(build_id), X=X, mask=M,
                            emotion=np.asarray(posed["emotion"], dtype="int64"),
                            rep=np.asarray(posed["rep"], dtype="int64"), subj=np.asarray(posed["subj"]),
                            session=np.asarray(posed["session"]))
    if evts["X"]:
        np.savez_compressed(os.path.join(args.out, "events.npz"), build_id=np.asarray(build_id),
                            X=np.stack(evts["X"]), mask=np.stack(evts["mask"]),
                            trial=np.asarray(evts["trial"], dtype="int64"),
                            **{k: np.asarray(evts[k]) for k in ("subj", "session", "stimulus_id", "key")})
    stats = {sj: {"mean": np.concatenate(v).mean(0).round(5).tolist(),
                  "std": np.concatenate(v).std(0).round(5).tolist(),
                  "n_frames": int(sum(len(x) for x in v))} for sj, v in subj_stats.items()}
    with open(os.path.join(args.out, "subjects.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f)
    n_prior = int(sum(1 for i in sel if trials["prior_exposures"][i] > 0))
    files = [fn for fn, have in zip(OUT_NPZ, (sel, posed["X"], evts["X"])) if have]
    meta = {"build_id": build_id, "files": files, "classes": CLASS_NAMES, "rate_hz": args.rate_hz, "max_s": args.max_s, "seq_len": T,
            "fix_s": args.fix_s, "fix_window": "该试次 [fixation 开始, 进入 stimulus 阶段)；找不到退回 [onset − fix_s, onset)",
            "fix_window_src": dict(fix_src), "max_gap_s": args.max_gap_s, "min_valid": args.min_valid,
            "min_trials": args.min_trials, "keep_repeats": args.keep_repeats, "include_pilot": args.include_pilot,
            "min_conf": args.min_conf, "usable_rule": cio.USABLE_RULE,
            "evt_pre_s": args.evt_pre_s, "evt_post_s": args.evt_post_s, "n_events": len(evts["X"]),
            "n_trials": len(sel), "n_posed": len(posed["X"]), "subjects": sorted(keep_subj),
            "excluded_subjects": excluded, "dropped": dict(dropped), "skipped_sessions": skipped,
            "legacy_sessions": legacy_sessions, "fea_rows": dict(fea_stats),
            "per_subject": {sj: dict(per_subj[sj]) for sj in all_subj},
            "gaze_cols": cio.GAZE_COLS if any_gaze else [], "head_cols": cio.HEAD_COLS if any_head else [],
            "n_prior_exposed": n_prior,
            "rest_src": dict(Counter(trials["rest_src"][i] or "none" for i in sel)),
            "stim_sha": {sid: sorted({trials["stim_sha"][i] for i in sel if trials["stimulus_id"][i] == sid})
                         for sid in sorted({trials["stimulus_id"][i] for i in sel})},
            "stim_sha_warnings": sha_warns,
            "non_stim_events": sorted(NON_STIM_EVENTS)}
    with open(os.path.join(args.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)

    print(f"\n[完成] {len(sel)} 个试次（{len(keep_subj)} 名受试者），{len(posed['X'])} 段表演，"
          f"{len(evts['X'])} 个事件窗口 → {args.out}")
    print(f"  丢弃：{dict(dropped)}")
    posed_drop = {k: v for k, v in dropped.items() if k.startswith("posed_")}
    if posed_drop:
        print("  表演段丢弃（capture_io.posed_usable）：" + "，".join(f"{k}={v}" for k, v in sorted(posed_drop.items())))
    print(f"  fea 行：原始 {fea_stats['n_raw']}，ft_src=2 丢弃 {fea_stats['n_audio']}，"
          f"api_fea 重叠丢弃 {fea_stats['n_api_dup']}，低置信丢弃 {fea_stats['n_low_conf']}")
    print(f"  试次基线窗：{dict(fix_src)}（phase = 该试次注视阶段，fixed = 退回 onset 前 {args.fix_s:g} s）")
    if legacy_sessions:
        print(f"  旧格式会话（无 quality/exposed 列，沿用旧规则）：{legacy_sessions}")
    if excluded:
        print(f"  有效试次 < {args.min_trials} 被剔除的受试者：{excluded}")
    if n_prior:
        print(f"  [警告] {n_prior} 个试次的刺激在该受试者更早的会话里已经看过（prior_exposures > 0，attempt 仍为 1）")
    if sel:
        lab = np.asarray(trials["label7"])[sel]
        print("  7 类自评分布：" + ", ".join(f"{c}={int((lab == i).sum())}" for i, c in enumerate(CLASS_NAMES))
              + f", 未选={int((lab < 0).sum())}")
        if any_gaze or any_head:
            print(f"  另存 gaze {cio.GAZE_COLS if any_gaze else '—'} / head {cio.HEAD_COLS if any_head else '—'}")
        print(f"下一步：python CoreCode/backend/train_trial.py {args.out} --task label7 --loso")
    else:
        # 没有受试者通过试次过滤：trials.npz 不生成（旧的已删），正式链路到此为止——即使写出了表演段 / 事件窗口也返回非 0
        print(f"\n[错误] 没有受试者达到 {args.min_trials} 个有效试次，未生成 trials.npz（{args.out} 里旧的已删除）。"
              f"\n       看上面的受试者表：补采，或核对后显式降低 --min-trials。"
              + (f"\n       已另存：{files}（表演段 / 事件窗口不能用于试次级训练）" if files else ""),
              file=sys.stderr)
    raise SystemExit(0 if sel else 1)


if __name__ == "__main__":
    main()
