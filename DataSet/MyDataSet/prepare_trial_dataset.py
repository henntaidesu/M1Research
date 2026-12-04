"""把实验会话（Capture 格式，use_stimlib/playback.py 落盘）切成**试次级**训练样本（正式链路第 3 步）。

研究设计 §4/§5：样本单位 = 一个试次（看一个刺激的一次反应），标签按 trial 绑定，不按时间前向填充。
正式链路（Docs/采集链路真机化_接口约定_2026-11-22.md §4.1）：
    qc_sessions.py → analyze_yield.py → prepare_trial_dataset.py → CoreCode/backend/train_trial.py

输入：<root>/<subject>/<session>/{meta.json, review.json, fea.csv, events.csv, stimulus.csv, selfreport.csv, posed.csv}
      <root>/<subject>/questionnaires.json（问卷，spec §F）；刺激特征读 --stimulus-dir（release manifest 或 lib/<pair>/meta.json）
输出 <out>/：
  trials.npz   每行一个试次
      X (N, T, 70) f32  刺激呈现期 [onset, onset+T) 的 blendshape，按 --rate-hz 重采样；T = --max-s × --rate-hz
                        （默认 45 s × 30 Hz = 1350，15 s 的试次只有前 450 帧有效）；超出试次长度或采集空洞处为 0
      mask (N, T) bool  该帧是否有真实观测（空洞 > --max-gap-s 不插值）
      fix_mean (N, 70)  该试次注视期的均值（试次内基线校准）：取该试次自己的 [fixation 开始, 进入 stimulus 阶段) 的
                        最后 --fix-tail-s 秒（默认 3 s；0 = 整个注视期），events.csv 里找不到时退回刺激前 --fix-s 秒（D15）；
                        fix_ok (N,) bool 标出是否算出来了
      valence, arousal (N,) i64（1–9）；label7 (N,) i64（-1 = 未选）；intensity (N,) i64（0 = 未问，或 full 面板选了 neutral「特になし」时不问强度）
                        2026-12-03 起头显默认 5 档 / 3 档：selfreport.csv 里已换成 1–9 / 1–5 的等价值（5 档 → 1,3,5,7,9；
                        3 档 → 1,3,5），这里原样读；档数见 trials.csv 的 va_points / intensity_points
      subj, session, stimulus_id, condition (N,) str；trial, attempt (N,) i64；fea_cov (N,) f32
                        condition = stimulus.csv 的 condition 列（spec A4），旧会话用 target_emotion 列（同义）
      kind, trial_class, rating_mode, onset_src, rating_src (N,) str   刺激类型 / 试次模板 / 快评或完整 SAM /
                        onset 来源 / 评分来源 headset|operator（旧会话没有这些列时为空串）
      line, purpose (N,) str  刺激线 image / video / catalog；会话用途 formal / pilot / norming
      position (N,) i64  该试次在本场正式试次里的呈现序号（按 onset 排，只数真的呈现过的正式试次，从 1 起）
      notes, presentation (N,) str  刺激期的 artifact 标注种类（逗号分隔；默认有标注的试次已丢弃）/ 头显呈现事件计数
                        （evt:video_stall=2;headset_error=1 这类；video_error / onset_fallback 的试次默认已丢弃）
      eyes_closed_frac, look_away_frac (N,) f32  刺激期闭眼帧比例（Eyes_Closed_L/R 均值 > 0.5）/ 视线离开全景
                        正前方的帧比例（head_yaw + 双眼 gaze yaw 均值，折到 ±180° 后 |yaw| > 90°；没有头部列为 NaN）
      prior_exposures (N,) i64  该受试者在更早的会话里（含被跳过的会话；有 ack 无行的曝光也算）已看过该刺激几次。
                        默认 > 0 的试次不可用（spec §M），--allow-prior-exposure 时才会出现非 0
      stim_sha (N,) str  呈现的刺激文件版本（stimulus.csv 的 sha 列；旧会话按 meta.playlist 补，都没有为空串）。
                        同一 stimulus_id 有多个 sha = 重新生成过，按刺激统计 / 留一刺激时别混在一起（会打印警告）
      rest_mean (N, 70) f32  最近的前一个静息段（同一会话里、onset 之前开始的 rest 阶段：开头的静息基线、休息后的
                        after_break 静息或暂停后的 after_pause 静息）的均值；rest_src (N,) str = "nearest" / "pooled"
                        （该会话没有可用的前一个静息段时退回该受试者全部静息段的均值，同 subjects.json）/ ""（都没有，
                        rest_mean 为 0）。静息段都去掉了暂停与 App 失焦区间（capture_io.rest_spans）
      gaze (N, T, 5) f32  [gaze_l_yaw, gaze_l_pitch, gaze_r_yaw, gaze_r_pitch, gaze_conf]，与 X 同一网格，缺失为 NaN
      head (N, T, 3) f32  [head_yaw, head_pitch, head_roll]（度，−180..180）
                        gaze / head 只在至少一个会话的 fea.csv 有这些列时输出
  trials.csv   与 trials.npz 同序、每个保留试次一行（spec §M）：subject, session, trial, stimulus_id, scene_id, condition,
               line, lang, position, rating_ms, onset_src, sha, release, purpose, valence, arousal, label7, intensity,
               va_points, intensity_points（自评面板的档数；旧会话没有这两列 = 9 / 5），
               rating_open_s（边看边评时评分面板在刺激开始后第几秒出现；看完再评的试次为空）、
               view_s（X 里实际用到的观看时长：边看边评时默认截到评分面板出现，见 --keep-rating-window），eyes_closed_frac, look_away_frac, stim_luminance, stim_colorfulness, stim_motion
               （stim_* 取冻结刺激集 manifest（meta.stimulus_release）里同 (id, sha) 的行，没有时取 lib/<pair>/meta.json
               的 features[line]——只在该对现在的 sha 与试次的 sha 一致时；都没有为空）
  participants.csv  每名受试者一行：subject, n_sessions, n_trials_kept, included, exclude_reason, withdrawn, 人口学协变量
               （subject_info：age, gender, handedness, glasses, headset_fit, ipd_mm, native_lang, ja_proficiency,
               vr_experience, eye_makeup, facial_hair）, consent 标志, cb_index, 问卷分数（questionnaires.json 每个
               phase:instrument 的 scores → q_<phase>_<instrument>_<分量表>；旧会话 review.json 的 questionnaires →
               review_<键>）。撤回同意的受试者只留 subject 与 withdrawn=1，不写任何协变量
  posed.npz    每行一段表演校准：X, mask, emotion (i64), rep (i64), subj, session（与 trials.npz 同为 --rate-hz 网格，
               补零到最长一段，mask 标出有效帧）。按 capture_io.posed_usable 不收、计入 meta.dropped 的段：
                 posed_short        短于 max(200 ms, posed_hold_s × 0.5)（被停止 / 跳过截断的 hold）
                 posed_interrupted  hold 期间暂停 / 自动暂停过（interrupted / paused_ms 列；旧数据按 events.csv 暂停区间）
                 posed_long         长于 posed_hold_s × 1.5 + 500 ms
               有效帧比例 < --min-valid 或类别名不认识的计入 posed_invalid
  events.npz   事件锁定窗口（头显打点的 evt:<key>，如巨响时刻；NON_STIM_EVENTS 里的诊断 / 控制打点不算刺激事件）：
      X (M, E, 70) f32  [事件 − --evt-pre-s, 事件 + --evt-post-s) 的 blendshape；mask (M, E) bool
      subj, session, stimulus_id, key (M,) str；trial (M,) i64
  subjects.json 每名受试者静息期的 70 维均值 / 标准差（个人 z 分数用；静息段去掉暂停与 App 失焦区间）
  meta.json    含 build_id（本次运行的标识，三个 npz 里各存一份 0 维 build_id）与 files（本次实际写出的 npz）
  每次运行先删掉 <out>/ 里旧的三个 npz 与 trials.csv 再写；某项为空就不生成该文件。没有受试者通过 --min-trials 时
  不生成 trials.npz 且返回 1（即使写出了表演段 / 事件窗口）。train_trial.py 读取时按 build_id / n_trials / subjects
  核对 trials.npz 与 meta.json 是同一次生成的。

读取规则（约定 §4.2 + v3 规格 §M，见 capture_io.py）：
  - 默认跳过：withdrawn（撤回同意）/ meta_unreadable / review.json exclude=true / meta.kind=compare / pilot / norming /
    no_consent（2026-11-25 起的正式会话没有一般同意）的会话（--include-pilot / --include-norming 保留）。
  - 2026-11-26 审查新增：自评的刺激 ID 与试次不符 → rating_mismatch；头显报 video_error / onset_fallback →
    presentation_fail（--keep-presentation-issues 保留）；刺激期与操作员 artifact 标注（talk / cough / adjust /
    noise，标注时刻前 8 s 到后 2 s）重叠 → noted（--keep-noted 保留）；注视基线去掉暂停 / 失焦 / 标注区间，剩下
    不足 --min-fix-s 秒时 fix_ok=False（train_trial 退回静息均值）；受试者 ID 疑似同一人时拒绝运行
    （--allow-id-collisions）；以前的曝光按全景（pair）计，看过图片线再看视频线也算看过。
  - 可用试次：quality == "ok" 且 attempt == 1 且已评分，trial_class 不是 practice / closing，且该受试者更早的会话里
    没看过该刺激；旧数据（stimulus.csv 无 quality 或 exposed 列）沿用旧规则：quality != "bad" 且 attempt == 1 且已评分。
    --keep-repeats 放行 attempt > 1，--allow-prior-exposure 放行以前看过的。
    另外重算刺激期有效帧比例，< --min-valid 的丢弃（研究设计 §3.7）。
  - 没有 stimulus.csv 的会话（静息 / 表演阶段就停了）照样读静息段和 posed.csv（D6）。
  - fea.csv 有 ft_src 列时丢弃 ft_src == 2（音频驱动）的行；与批量行重叠的 api_fea 兜底行丢弃（D17）；
    新格式 fea.csv 列数与表头不符的行丢弃。
  - 排除受试者之前先打印每名受试者的可用试次表；有效试次 < --min-trials 的受试者整人丢弃；
    给了 --ssq-max 时，post SSQ 总分（questionnaires.json 的 post:ssq TS，没有时用 review.json 的 ssq_total）
    超过它的受试者也整人丢弃（默认不剔除，只在表里报告）。

用法：
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
"""
import argparse
import csv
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
# 头显打点里不是刺激事件的诊断打点（片段播完、视频卡顿、onset 兜底、视频循环回绕、视频解码错误）
# 与 v3 控制打点（指导语读完 instructions_done、受试者长按 B/Y 请求暂停 subject_pause）；
# 与 analyze_yield.py 同一集合（接口约定：头显诊断事件）
NON_STIM_EVENTS = {"complete", "video_stall", "onset_fallback", "video_loop", "video_error",
                   "instructions_done", "subject_pause", "subject_resume", "voice", "door_closed", "phase_applied"}   # door_closed：与 bang 是同一物理事件
OUT_NPZ = ("trials.npz", "posed.npz", "events.npz")   # 每次运行先删再写，本次为空的那项就不存在
OUT_CSV = ("trials.csv",)                             # 同上（participants.csv 每次都写）
TRIALS_CSV_COLS = ["subject", "session", "trial", "stimulus_id", "scene_id", "condition", "line", "lang", "position",
                   "rating_ms", "onset_src", "sha", "release", "purpose", "valence", "arousal", "label7", "intensity",
                   "eyes_closed_frac", "look_away_frac", "stim_luminance", "stim_colorfulness", "stim_motion",
                   "notes", "presentation", "fix_clean_s", "va_points", "intensity_points", "rating_open_s", "view_s"]
SUBJECT_INFO_COLS = ["age", "gender", "handedness", "glasses", "headset_fit", "ipd_mm", "native_lang", "ja_proficiency",
                     "vr_experience", "eye_makeup", "facial_hair"]
CONSENT_COLS = ["general", "version", "date", "share_dataset", "secondary_use", "recontact"]
REVIEW_Q_KEYS = ("ssq_total", "panas_pre_pos", "panas_pre_neg", "panas_post_pos", "panas_post_neg", "ipq")
EYES_CLOSED_THR = 0.5
LOOK_AWAY_DEG = 90.0

# 旧接口（其他脚本可能 import）
read_csv = cio.read_csv
grid_window = cio.grid_window
prior_exposure_index = cio.prior_exposure_index      # 移到 capture_io（qc_sessions / analyze_yield 共用）


def load_fea(path):
    """兼容旧接口：→ (ts, feats)；丢弃 ft_src == 2 的行。"""
    fd = cio.load_fea(path)
    return (None, None) if fd is None else (fd.ts, fd.feats)


def mean_between(ts, feats, a, b):
    return cio.mean_between(ts, feats, a, b)


def phase_spans(events, phase):
    return cio.phase_spans(events, phase)


def eyes_closed_frac(x, mk):
    """刺激期有效帧里 Eyes_Closed_L/R 均值 > 0.5 的比例；没有有效帧为 NaN。"""
    v = x[mk]
    if not len(v):
        return float("nan")
    i, j = cio.EYES_CLOSED_IDX
    return float(((v[:, i] + v[:, j]) / 2.0 > EYES_CLOSED_THR).mean())


def look_away_frac(head, gaze, n):
    """前 n 帧里视线 yaw（head_yaw + 双眼 gaze yaw 均值；没有 gaze 时只用 head_yaw）折到 ±180° 后 |yaw| > 90° 的比例。
    全景的正前方 = 头显追踪空间 yaw 0。没有头部列（head is None）或没有有效帧为 NaN。"""
    if head is None or n <= 0:
        return float("nan")
    yaw = head[:n, 0].astype("float64")
    if gaze is not None:
        g = gaze[:n][:, [0, 2]].astype("float64")
        cnt = np.isfinite(g).sum(axis=1)
        yaw = yaw + np.where(cnt > 0, np.nansum(g, axis=1) / np.maximum(cnt, 1), 0.0)
    ok = np.isfinite(yaw)
    if not ok.any():
        return float("nan")
    w = (yaw[ok] + 180.0) % 360.0 - 180.0
    return float((np.abs(w) > LOOK_AWAY_DEG).mean())


def positions_of(stim_rows):
    """本场正式试次的呈现序号：真的呈现过（was_exposed）的正式试次按 onset 排，从 1 起 → {(trial, id): 序号}。"""
    rows = [r for r in stim_rows if cio.is_main_trial(r) and cio.was_exposed(r)]
    rows.sort(key=lambda r: (cio.to_int(r.get("onset_ms"), 0) or 0, cio.to_int(r.get("trial"), 0) or 0))
    return {(str(r.get("trial") or ""), r.get("image_id") or ""): i + 1 for i, r in enumerate(rows)}


def _fmt(v, nd=4):
    if v is None:
        return ""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return "" if not np.isfinite(v) else round(v, nd)
    return v


def post_ssq_ts(q_summary, sessions):
    """post SSQ 总分：questionnaires.json 的 post:ssq scores.TS；没有时用最近一场 review.json 的 ssq_total。"""
    ts = cio.to_float(((q_summary.get("post:ssq") or {}).get("scores") or {}).get("TS"))
    if ts is not None:
        return ts, "questionnaires"
    for s in sorted(sessions, key=lambda s: s["created_ms"], reverse=True):
        v = cio.to_float(((s["review"].get("questionnaires") or {}).get("ssq_total")))
        if v is not None:
            return v, "review"
    return None, ""


NO_COVARIATE_SKIPS = ("withdrawn", "no_consent", "meta_unreadable")   # 这些会话的协变量 / 问卷不写进 participants.csv


def participant_row(subject, sess, q_summary, kept, included, why, withdrawn):
    """participants.csv 的一行。撤回同意的受试者不写协变量；没有同意（no_consent）/ meta 读不出的会话不当协变量来源，
    一场可用来源都没有时也不写协变量与问卷分数。"""
    row = {"subject": subject, "withdrawn": int(bool(withdrawn))}
    if withdrawn:
        return row
    read = [s for s in sess if not s["skip"]]
    row.update(n_sessions=len(read), purposes=";".join(f"{k}:{v}" for k, v in sorted(
        Counter(s["purpose"] for s in read).items())), n_trials_kept=kept, included=int(bool(included)),
        exclude_reason=why)
    sess = [s for s in sess if s["skip"] not in NO_COVARIATE_SKIPS]
    if not sess:
        return row
    # 协变量：最近一场有 subject_info 的会话（优先正式会话）
    src = sorted([s for s in sess if isinstance(s["meta"].get("subject_info"), dict) and s["meta"]["subject_info"]],
                 key=lambda s: (s["purpose"] == "formal", s["created_ms"]))
    si = src[-1]["meta"]["subject_info"] if src else {}
    for k in SUBJECT_INFO_COLS:
        row[k] = _fmt(si.get(k))
    c = si.get("consent") if isinstance(si.get("consent"), dict) else {}
    for k in CONSENT_COLS:
        v = c.get(k)
        if k == "general" and v is None and "consent_general" in si:
            v = si.get("consent_general")
        row[f"consent_{k}"] = _fmt(v)
    cb = [s["meta"].get("cb_index") for s in sorted(sess, key=lambda s: s["created_ms"])
          if s["meta"].get("cb_index") is not None]
    row["cb_index"] = cb[-1] if cb else ""
    for key, e in q_summary.items():
        base = "q_" + key.replace(":", "_")
        row[f"{base}_complete"] = int(bool(e.get("complete")))
        for sk, sv in (e.get("scores") or {}).items():
            row[f"{base}_{sk}"] = _fmt(cio.to_float(sv))
    for k in REVIEW_Q_KEYS:                       # 旧会话：复核里手填的问卷总分（最近一场有值的）
        for s in sorted(sess, key=lambda s: s["created_ms"], reverse=True):
            v = cio.to_float((s["review"].get("questionnaires") or {}).get(k))
            if v is not None:
                row[f"review_{k}"] = _fmt(v)
                break
    return row


def write_csv(path, rows, cols=None):
    if cols is None:
        cols = []
        for r in rows:
            cols += [k for k in r if k not in cols]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in cols})


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="实验会话 → 试次级训练样本（标签按 trial 绑定）")
    ap.add_argument("--root", default="DataSet/MyDataSet/Capture")
    ap.add_argument("--out", default="DataSet/MyDataSet/trial_dataset")
    ap.add_argument("--stimulus-dir", default="DataSet/MyDataSet/Stimulus",
                    help="刺激库目录（读 releases/<id>/manifest.json 与 lib/<pair>/meta.json 的低层特征；只读）")
    ap.add_argument("--rate-hz", type=float, default=30.0)
    ap.add_argument("--max-s", type=float, default=45.0, help="每个试次最多取刺激开始后多少秒")
    ap.add_argument("--fix-s", type=float, default=3.0,
                    help="试次基线：找不到该试次注视阶段时，退回取刺激前多少秒")
    ap.add_argument("--fix-tail-s", type=float, default=3.0,
                    help="试次基线只取注视阶段的最后多少秒（0 = 整个注视阶段）")
    ap.add_argument("--max-gap-s", type=float, default=0.5)
    ap.add_argument("--min-valid", type=float, default=0.8, help="刺激期有效帧比例下限")
    ap.add_argument("--min-trials", type=int, default=cio.MIN_TRIALS,
                    help=f"受试者有效试次下限（研究设计 §3.7；默认取 protocol.MIN_TRIALS = {cio.MIN_TRIALS}）")
    ap.add_argument("--keep-repeats", action="store_true", help="保留 attempt>1 的重看试次")
    ap.add_argument("--allow-prior-exposure", action="store_true",
                    help="保留该受试者以前的会话里看过的刺激的试次（默认丢弃：prior_exposure）")
    ap.add_argument("--include-pilot", action="store_true", help="保留 pilot 会话（默认跳过）")
    ap.add_argument("--include-norming", action="store_true", help="保留 norming（常模评定）会话（默认跳过）")
    ap.add_argument("--ssq-max", type=float, default=None,
                    help="post SSQ 总分超过此值的受试者整人剔除（默认不剔除，只报告）")
    ap.add_argument("--min-conf", type=float, default=0.0,
                    help="丢弃 min(conf_lower, conf_upper) 低于该值的帧（默认 0 = 不过滤）")
    ap.add_argument("--keep-noted", action="store_true",
                    help="保留刺激期有操作员 artifact 标注（说话 / 咳嗽 / 调整头显 / 噪声）的试次（默认丢弃：noted）")
    ap.add_argument("--keep-rating-window", action="store_true",
                    help="边看边评（rating_after_s > 0）的试次保留评分面板出现之后的帧（默认截到 events.csv 的 "
                         "rating_open：之后受试者在看面板、按按钮，表情不再只是对画面的反应）")
    ap.add_argument("--keep-presentation-issues", action="store_true",
                    help="保留头显报 video_error / onset_fallback 的试次（默认丢弃：呈现失败或 onset 是猜的）")
    ap.add_argument("--allow-id-collisions", action="store_true",
                    help="受试者 ID 疑似同一人（p1 / P01）时照样生成（默认拒绝：LOSO 会让同一人跨折泄漏）")
    ap.add_argument("--min-fix-s", type=float, default=1.0,
                    help="注视基线去掉暂停 / 失焦 / 标注区间后至少剩多少秒，否则视为没算出（fix_ok=False）")
    ap.add_argument("--evt-pre-s", type=float, default=1.0, help="事件锁定窗口：事件前多少秒")
    ap.add_argument("--evt-post-s", type=float, default=4.0, help="事件锁定窗口：事件后多少秒")
    args = ap.parse_args()

    T = int(round(args.max_s * args.rate_hz))
    gap_ms = args.max_gap_s * 1000
    trials = {k: [] for k in ("X", "mask", "fix_mean", "fix_ok", "valence", "arousal", "label7", "intensity", "subj",
                              "session", "stimulus_id", "condition", "trial", "attempt", "fea_cov",
                              "kind", "trial_class", "rating_mode", "onset_src", "rating_src", "prior_exposures",
                              "stim_sha", "rest_mean", "rest_src", "line", "purpose", "position",
                              "eyes_closed_frac", "look_away_frac", "notes", "presentation", "gaze", "head")}
    trial_rows = []                                   # trials.csv（与 trials 同序）
    posed = {k: [] for k in ("X", "mask", "emotion", "rep", "subj", "session")}
    evts = {k: [] for k in ("X", "mask", "subj", "session", "stimulus_id", "key", "trial", "usable", "trial_class")}
    E = int(round((args.evt_pre_s + args.evt_post_s) * args.rate_hz))
    subj_stats = {}
    dropped = Counter()
    per_subj = defaultdict(lambda: Counter())         # 每名受试者：sessions / trials / rated / usable / kept / nonmain
    fea_stats = Counter()
    any_gaze = any_head = False
    legacy_sessions, fix_src, feat_src = [], Counter(), Counter()
    sha_rows = []                                     # (stimulus_id, sha, "subject/session")：同一 id 多版本的警告

    if not os.path.isdir(args.root):
        print(f"[错误] 找不到采集根目录：{args.root}")
        raise SystemExit(2)
    sessions = cio.list_sessions(args.root, include_pilot=args.include_pilot, include_norming=args.include_norming)
    skipped = cio.report_skipped(sessions)
    id_warns = cio.subject_id_warnings(sessions)
    for w in id_warns:
        print(f"[警告] {w}")
    collisions = [w for w in id_warns if w.startswith("受试者 ID 疑似同一人")]
    if collisions and not args.allow_id_collisions:
        print("[错误] 有疑似同一人的受试者 ID（见上）：LOSO 会把同一个人分到不同折，且以前看过的刺激不会被识别。"
              "\n       改目录名合并、在 review.json 排除，或核对后加 --allow-id-collisions。", file=sys.stderr)
        raise SystemExit(2)
    prior = cio.prior_exposure_index(sessions)        # 含被跳过的会话（人确实看过了）

    for s in sessions:
        if s["skip"]:
            continue
        sdir, subject, session = s["dir"], s["subject"], s["session"]
        meta = s["meta"]
        for w in s["errors"] + cio.contract_warnings(s):
            print(f"[警告] {subject}/{session}：{w}")
        fd = cio.load_fea(os.path.join(sdir, "fea.csv"), min_conf=args.min_conf)
        if fd is None:
            print(f"[跳过] {subject}/{session}：没有可用的 fea.csv")
            continue
        for k in ("n_raw", "n_audio", "n_api_dup", "n_low_conf", "n_bad_row", "n_bad_len", "n_sdk_dup"):
            fea_stats[k] += fd.stats.get(k, 0)
        ts, feats = fd.ts, fd.feats
        has_gaze, has_head = fd.has(*cio.GAZE_COLS), fd.has(*cio.HEAD_COLS)
        any_gaze |= has_gaze
        any_head |= has_head
        events = cio.read_csv(os.path.join(sdir, "events.csv"))
        prows = cio.phase_rows(events)
        flags = cio.trial_flags(events)
        rating_open = cio.rating_open_by_trial(events)      # 边看边评：评分面板出现的时刻（2026-12-04）
        note_ev = cio.note_events(events)
        base_excl = cio.baseline_excluded_intervals(events)
        usable_trials, class_of_trial = set(), {}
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
            pl_sha = cio.playlist_sha_by_trial(meta)
            pos = positions_of(stim)
            lang = str(meta.get("lang") or "")
            release = str(meta.get("stimulus_release") or "")
            for r in stim:
                sha = cio.stim_sha(r, pl_sha)
                trial_key = str(r.get("trial") or "")
                sid = r.get("image_id") or ""
                rep = reports.get(trial_key)
                class_of_trial[trial_key] = cio.trial_class_of(r)   # events.npz 的 trial_class（所有试次都记）
                if not cio.is_main_trial(r):              # practice / closing：不进数据集，只计数
                    per_subj[subject]["nonmain"] += 1
                    dropped[cio.trial_class_of(r)] += 1
                    continue
                per_subj[subject]["trials"] += 1
                per_subj[subject]["rated"] += int(rep is not None)
                n_prior = int(seen_before.get(sid, 0))
                ok, why = cio.trial_usable(r, rep is not None, new_fmt, args.keep_repeats,
                                           prior=n_prior, allow_prior=args.allow_prior_exposure)
                if not ok:
                    dropped[why] += 1
                    if why == "prior_exposure":
                        per_subj[subject]["prior"] += 1
                    continue
                if not cio.report_matches(rep, r):            # 自评的刺激 ID 与该试次不符（后端 QC 按 (trial, id) 配对）
                    dropped["rating_mismatch"] += 1
                    continue
                fl = flags.get(trial_key, Counter())
                pres = ";".join(f"{k}={v}" for k, v in sorted(fl.items()) if not k.startswith("note:"))
                if not args.keep_presentation_issues and any(fl.get(k) for k in cio.PRESENTATION_FAIL_EVENTS):
                    dropped["presentation_fail"] += 1
                    continue
                per_subj[subject]["usable"] += 1
                on, off = cio.to_int(r.get("onset_ms")), cio.to_int(r.get("offset_ms"))
                if on is None or off is None:
                    dropped["no_onset"] += 1
                    continue
                # 标注区间 [t − NOTE_PRE_MS, t + NOTE_POST_MS] 与刺激期 [on, off) 重叠的 artifact 标注
                noted = sorted({k for t, k in note_ev if t - cio.NOTE_PRE_MS < off and t + cio.NOTE_POST_MS > on})
                if noted and not args.keep_noted:
                    dropped["noted"] += 1
                    continue
                ro = rating_open.get(trial_key)
                # 边看边评：X 只取评分面板出现之前（纯观看）；notes 仍按整个刺激期 [on, off) 判
                view_off = off if (ro is None or args.keep_rating_window) else max(on, min(off, ro))
                n = max(0, min(T, int((view_off - on) / 1000 * args.rate_hz)))
                x, mk = cio.grid_window(ts, feats, on, T, args.rate_hz, gap_ms)
                mk[n:] = False
                x[n:] = 0.0
                if n == 0 or mk[:n].mean() < args.min_valid:
                    dropped["invalid"] += 1
                    continue
                per_subj[subject]["kept"] += 1
                usable_trials.add(trial_key)
                a, b, src = cio.baseline_window(prows, trial_key, on, args.fix_s, tail_s=args.fix_tail_s)
                # 注视基线去掉暂停 / 失焦 / artifact 标注区间（2026-11-26：以前只有静息段去掉了）
                spans = cio.clean_spans([(a, b)], base_excl, min_ms=100)
                fix_clean_s = sum(y - x for x, y in spans) / 1000.0
                fm = None
                if fix_clean_s >= args.min_fix_s:
                    parts = [feats[np.searchsorted(ts, x):np.searchsorted(ts, y)] for x, y in spans]
                    parts = [q for q in parts if len(q)]
                    fm = np.concatenate(parts).mean(0).astype("float32") if parts else None
                fix_src[src if fm is not None else src + "_unclean"] += 1
                gz = cio.grid_extra(fd, cio.GAZE_COLS, on, T, args.rate_hz, gap_ms, mk) if has_gaze else None
                hd = (cio.grid_extra(fd, cio.HEAD_COLS, on, T, args.rate_hz, gap_ms, mk, angular=True)
                      if has_head else None)
                ecf, laf = eyes_closed_frac(x, mk), look_away_frac(hd, gz, n)
                cond = cio.row_condition(r)
                line = r.get("line") or (sid.rpartition(":")[2] if ":" in sid else "")
                label7 = rep.get("label7") if rep.get("label7") in CLASS_NAMES else ""
                trials["X"].append(x)
                trials["mask"].append(mk)
                trials["fix_mean"].append(fm if fm is not None else np.zeros(FEA_DIM, dtype="float32"))
                trials["fix_ok"].append(fm is not None)
                trials["valence"].append(cio.to_int(rep.get("valence"), 0))
                trials["arousal"].append(cio.to_int(rep.get("arousal"), 0))
                trials["label7"].append(CLASS_NAMES.index(label7) if label7 else -1)
                trials["intensity"].append(cio.to_int(rep.get("intensity"), 0) or 0)
                trials["subj"].append(subject)
                trials["session"].append(session)
                trials["stimulus_id"].append(sid)
                trials["condition"].append(cond)
                trials["trial"].append(cio.to_int(trial_key, 0))
                trials["attempt"].append(cio.to_int(r.get("attempt"), 1) or 1)
                trials["fea_cov"].append(cio.to_float(r.get("fea_cov"), float("nan")))
                trials["kind"].append(r.get("kind") or "")
                trials["trial_class"].append(r.get("trial_class") or "")
                trials["rating_mode"].append(rep.get("rating_mode") or "")
                trials["onset_src"].append(r.get("onset_src") or "")
                trials["rating_src"].append(rep.get("rating_src") or "")
                trials["prior_exposures"].append(n_prior)
                trials["stim_sha"].append(sha)
                trials["line"].append(line)
                trials["purpose"].append(s["purpose"])
                trials["position"].append(int(pos.get((trial_key, sid), 0)))
                trials["eyes_closed_frac"].append(ecf)
                trials["look_away_frac"].append(laf)
                trials["notes"].append(",".join(noted))
                trials["presentation"].append(pres)
                sha_rows.append((sid, sha, f"{subject}/{session}"))
                k = int(np.searchsorted(rest_starts, on, side="right")) - 1
                trials["rest_mean"].append(rest_phases[k][1].astype("float32") if k >= 0 else None)
                trials["rest_src"].append("nearest" if k >= 0 else "")
                trials["gaze"].append(gz)
                trials["head"].append(hd)
                sf = cio.stimulus_features(args.stimulus_dir, sid, sha, release)
                feat_src[sf["src"] or "none"] += 1
                trial_rows.append({
                    "subject": subject, "session": session, "trial": cio.to_int(trial_key, 0), "stimulus_id": sid,
                    "scene_id": r.get("scene_id") or "", "condition": cond, "line": line, "lang": lang,
                    "position": int(pos.get((trial_key, sid), 0)) or "", "rating_ms": _fmt(cio.to_int(rep.get("rating_ms"))),
                    "onset_src": r.get("onset_src") or "", "sha": sha, "release": release, "purpose": s["purpose"],
                    "valence": _fmt(cio.to_int(rep.get("valence"))), "arousal": _fmt(cio.to_int(rep.get("arousal"))),
                    "label7": label7, "intensity": _fmt(cio.to_int(rep.get("intensity"))),
                    # 自评档数（2026-12-03 追加的列）：没有评分时为空，旧会话没有这两列 = 9 / 5 档
                    "va_points": (cio.to_int(rep.get("va_points")) or 9) if rep else "",
                    "intensity_points": (cio.to_int(rep.get("intensity_points")) or 5) if rep else "",
                    "eyes_closed_frac": _fmt(ecf), "look_away_frac": _fmt(laf),
                    "stim_luminance": _fmt(sf["luminance"]), "stim_colorfulness": _fmt(sf["colorfulness"]),
                    "stim_motion": _fmt(sf["motion"], 6), "notes": ",".join(noted), "presentation": pres,
                    "fix_clean_s": round(fix_clean_s, 3),
                    "rating_open_s": _fmt((ro - on) / 1000.0, 3) if ro is not None else "",
                    "view_s": _fmt((view_off - on) / 1000.0, 3)})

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
            tk = str(e.get("trial") or "")
            evts["usable"].append(tk in usable_trials)          # 该试次进了 trials.npz（可用、有效帧够、没被标注）
            evts["trial_class"].append(class_of_trial.get(tk, ""))

        # 表演段：没有 stimulus.csv 的会话也读（D6）；按 capture_io.posed_usable 丢弃被截断（posed_short）、
        # 被暂停打断（posed_interrupted）、异常长（posed_long）的段
        for p, ok, why in cio.posed_rows(sdir, meta, events):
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

    # 问卷与 SSQ（每名受试者）
    by_subj_sessions = defaultdict(list)
    for s in sessions:
        by_subj_sessions[s["subject"]].append(s)
    q_sum, ssq = {}, {}
    for sj, ss in by_subj_sessions.items():
        _entries, q_sum[sj] = cio.read_questionnaires(args.root, sj)
        ssq[sj] = post_ssq_ts(q_sum[sj], [s for s in ss if not s["skip"]])

    # 每名受试者的可用试次（排除之前先打印，D4）
    print(f"\n受试者可用试次（规则：{cio.USABLE_RULE}；kept = 可用且刺激期有效帧 ≥ {args.min_valid:.0%}）")
    print(f"| subject | sessions | trials | rated | usable | kept | ≥ {args.min_trials}? | prior | practice/closing "
          f"| posed | rest | post SSQ |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    n_posed = Counter(posed["subj"])
    all_subj = sorted(set(per_subj) | set(n_posed))
    for sj in all_subj:
        c = per_subj[sj]
        sv, ssrc = ssq.get(sj, (None, ""))
        print(f"| {sj} | {c['sessions']} | {c['trials']} | {c['rated']} | {c['usable']} | {c['kept']} | "
              f"{'是' if c['kept'] >= args.min_trials else '**否**'} | {c['prior']} | {c['nonmain']} | "
              f"{n_posed.get(sj, 0)} | {'有' if sj in subj_stats else '无'} | "
              f"{'–' if sv is None else f'{sv:g}（{ssrc}）'} |")

    exclude_why = {}
    for sj in all_subj:
        if per_subj[sj]["kept"] < args.min_trials:
            exclude_why[sj] = f"min_trials（kept {per_subj[sj]['kept']} < {args.min_trials}）"
        sv = ssq.get(sj, (None, ""))[0]
        if args.ssq_max is not None and sv is not None and sv > args.ssq_max:
            exclude_why[sj] = (exclude_why.get(sj, "") + "；" if sj in exclude_why else "") + \
                f"ssq_max（post SSQ {sv:g} > {args.ssq_max:g}）"
    ssq_excluded = sorted(sj for sj, w in exclude_why.items() if "ssq_max" in w)
    keep_subj = {sj for sj in all_subj if sj not in exclude_why}
    excluded = sorted({sj for sj in per_subj if per_subj[sj]["trials"]} - keep_subj)
    sel = [i for i, sj in enumerate(trials["subj"]) if sj in keep_subj]

    os.makedirs(args.out, exist_ok=True)
    # 先删掉上一次留下的 npz / csv：本次某项为空时不写该文件，旧文件若还在，train_trial 会读到与 meta.json 不符的旧数据
    for fn in OUT_NPZ + OUT_CSV:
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
                                       "prior_exposures", "position")}
        dtypes.update(fea_cov="float32", fix_mean="float32", rest_mean="float32", X="float32", mask=bool, fix_ok=bool,
                      eyes_closed_frac="float32", look_away_frac="float32")
        out = {k: np.asarray(trials[k], dtype=dtypes.get(k))[sel] for k in out_keys}
        for k, names, flag in (("gaze", cio.GAZE_COLS, any_gaze), ("head", cio.HEAD_COLS, any_head)):
            if flag:
                blank = np.full((T, len(names)), np.nan, dtype="float32")
                out[k] = np.stack([trials[k][i] if trials[k][i] is not None else blank for i in sel])
        np.savez_compressed(os.path.join(args.out, "trials.npz"), build_id=np.asarray(build_id), **out)
        write_csv(os.path.join(args.out, "trials.csv"), [trial_rows[i] for i in sel], TRIALS_CSV_COLS)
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
                            trial=np.asarray(evts["trial"], dtype="int64"), usable=np.asarray(evts["usable"], dtype=bool),
                            **{k: np.asarray(evts[k]) for k in ("subj", "session", "stimulus_id", "key", "trial_class")})
    stats = {sj: {"mean": np.concatenate(v).mean(0).round(5).tolist(),
                  "std": np.concatenate(v).std(0).round(5).tolist(),
                  "n_frames": int(sum(len(x) for x in v))} for sj, v in subj_stats.items()}
    with open(os.path.join(args.out, "subjects.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f)

    # participants.csv：读到数据的受试者 + 被跳过的受试者（撤回同意的只留 ID 与 withdrawn=1）
    withdrawn = {k: v for k, v in cio.load_withdrawn(args.root).items() if k != "_error"}
    w_subj = {s["subject"] for s in sessions if s["skip"] == "withdrawn"}
    kept_n = Counter(trials["subj"][i] for i in sel)
    prow = []
    names = sorted(set(by_subj_sessions) | {e.get("subject_id") or k for k, e in withdrawn.items()}, key=str.lower)
    for sj in names:
        wd = sj in w_subj or sj.lower() in withdrawn
        ss = by_subj_sessions.get(sj, [])
        why = exclude_why.get(sj, "")
        if not wd and not any(not s["skip"] for s in ss):
            why = "skipped:" + ",".join(sorted({s["skip"] for s in ss}))
        prow.append(participant_row(sj, ss, q_sum.get(sj, {}), kept_n.get(sj, 0), sj in keep_subj and kept_n.get(sj, 0),
                                    why, wd))
    lead = ["subject", "n_sessions", "purposes", "n_trials_kept", "included", "exclude_reason", "withdrawn"]
    cols = lead + [f for f in SUBJECT_INFO_COLS] + [f"consent_{k}" for k in CONSENT_COLS] + ["cb_index"]
    cols += sorted({k for r in prow for k in r if k.startswith("q_")}) + \
        sorted({k for r in prow for k in r if k.startswith("review_")})
    write_csv(os.path.join(args.out, "participants.csv"), prow, cols)

    n_prior = int(sum(1 for i in sel if trials["prior_exposures"][i] > 0))
    files = [fn for fn, have in zip(OUT_NPZ, (sel, posed["X"], evts["X"])) if have]
    # simulate_sessions.py 写的会话 meta 带 simulated: true；记下来，下游（train_trial --save-model）据此给模型打标
    sim_subj = sorted({s["subject"] for s in sessions if not s["skip"] and (s.get("meta") or {}).get("simulated")}
                      & keep_subj & set(trials["subj"]))
    meta = {"build_id": build_id, "root": args.root, "simulated_subjects": sim_subj,
            "files": files, "csv_files": (["trials.csv"] if sel else []) + ["participants.csv"],
            "classes": CLASS_NAMES, "rate_hz": args.rate_hz, "max_s": args.max_s, "seq_len": T,
            "fix_s": args.fix_s, "fix_tail_s": args.fix_tail_s,
            "fix_window": "该试次 [fixation 开始, 进入 stimulus 阶段) 的最后 fix_tail_s 秒（0 = 整段）；"
                          "找不到退回 [onset − fix_s, onset)",
            "fix_window_src": dict(fix_src), "max_gap_s": args.max_gap_s, "min_valid": args.min_valid,
            "min_fix_s": args.min_fix_s, "keep_noted": args.keep_noted,
            "keep_presentation_issues": args.keep_presentation_issues,
            "keep_rating_window": args.keep_rating_window,
            "note_window_ms": [-cio.NOTE_PRE_MS, cio.NOTE_POST_MS], "note_kinds": list(cio.NOTE_ARTIFACT_KINDS),
            "min_trials": args.min_trials, "keep_repeats": args.keep_repeats, "include_pilot": args.include_pilot,
            "include_norming": args.include_norming, "allow_prior_exposure": args.allow_prior_exposure,
            "ssq_max": args.ssq_max, "ssq_excluded": ssq_excluded,
            "min_conf": args.min_conf, "usable_rule": cio.USABLE_RULE,
            "evt_pre_s": args.evt_pre_s, "evt_post_s": args.evt_post_s, "n_events": len(evts["X"]),
            "n_trials": len(sel), "n_posed": len(posed["X"]), "subjects": sorted(keep_subj & set(trials["subj"])),
            "excluded_subjects": excluded, "exclude_reasons": {sj: exclude_why[sj] for sj in excluded if sj in exclude_why},
            "dropped": dict(dropped), "skipped_sessions": skipped,
            "legacy_sessions": legacy_sessions, "fea_rows": dict(fea_stats),
            "per_subject": {sj: dict(per_subj[sj]) for sj in all_subj},
            "gaze_cols": cio.GAZE_COLS if any_gaze else [], "head_cols": cio.HEAD_COLS if any_head else [],
            "n_prior_exposed": n_prior,
            "rest_src": dict(Counter(trials["rest_src"][i] or "none" for i in sel)),
            "stim_feature_src": dict(feat_src), "stimulus_dir": args.stimulus_dir,
            "stim_sha": {sid: sorted({trials["stim_sha"][i] for i in sel if trials["stimulus_id"][i] == sid})
                         for sid in sorted({trials["stimulus_id"][i] for i in sel})},
            "stim_sha_warnings": sha_warns,
            "eyes_closed_thr": EYES_CLOSED_THR, "look_away_deg": LOOK_AWAY_DEG,
            "non_stim_events": sorted(NON_STIM_EVENTS)}
    with open(os.path.join(args.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)

    print(f"\n[完成] {len(sel)} 个试次（{len(meta['subjects'])} 名受试者），{len(posed['X'])} 段表演，"
          f"{len(evts['X'])} 个事件窗口 → {args.out}")
    print(f"  丢弃：{dict(dropped)}")
    posed_drop = {k: v for k, v in dropped.items() if k.startswith("posed_")}
    if posed_drop:
        print("  表演段丢弃（capture_io.posed_usable）：" + "，".join(f"{k}={v}" for k, v in sorted(posed_drop.items())))
    print(f"  fea 行：原始 {fea_stats['n_raw']}，ft_src=2 丢弃 {fea_stats['n_audio']}，"
          f"api_fea 重叠丢弃 {fea_stats['n_api_dup']}，低置信丢弃 {fea_stats['n_low_conf']}，"
          f"sdk_ms 未推进的重复帧丢弃 {fea_stats['n_sdk_dup']}，"
          f"列数不符丢弃 {fea_stats['n_bad_len']}")
    print(f"  试次基线窗：{dict(fix_src)}（phase = 该试次注视阶段的最后 {args.fix_tail_s:g} s，"
          f"fixed = 退回 onset 前 {args.fix_s:g} s）")
    print(f"  刺激特征来源：{dict(feat_src)}（release = 冻结刺激集 manifest，lib = 刺激库 meta 且 sha 一致，none = 没有）")
    if legacy_sessions:
        print(f"  旧格式会话（无 quality/exposed 列，沿用旧规则）：{legacy_sessions}")
    if excluded:
        print("  被剔除的受试者：" + "；".join(f"{sj}（{exclude_why.get(sj, '')}）" for sj in excluded))
    if dropped.get("prior_exposure"):
        print(f"  [提示] {dropped['prior_exposure']} 个试次的刺激在该受试者更早的会话里看过，已丢弃"
              "（--allow-prior-exposure 保留）")
    if n_prior:
        print(f"  [警告] {n_prior} 个试次的刺激在该受试者更早的会话里已经看过（prior_exposures > 0，attempt 仍为 1）")
    if sel:
        lab = np.asarray(trials["label7"])[sel]
        print("  7 类自评分布：" + ", ".join(f"{c}={int((lab == i).sum())}" for i, c in enumerate(CLASS_NAMES))
              + f", 未选={int((lab < 0).sum())}")
        if any_gaze or any_head:
            print(f"  另存 gaze {cio.GAZE_COLS if any_gaze else '—'} / head {cio.HEAD_COLS if any_head else '—'}")
        print(f"  另存 trials.csv（{len(sel)} 行）与 participants.csv（{len(prow)} 名受试者）")
        print(f"下一步：python CoreCode/backend/train_trial.py {args.out} --task valence2 --perm 1000（主任务；label7 为次要）")
    else:
        # 没有受试者通过试次过滤：trials.npz 不生成（旧的已删），正式链路到此为止——即使写出了表演段 / 事件窗口也返回非 0
        print(f"\n[错误] 没有受试者达到 {args.min_trials} 个有效试次，未生成 trials.npz（{args.out} 里旧的已删除）。"
              f"\n       看上面的受试者表：补采，或核对后显式降低 --min-trials。"
              + (f"\n       已另存：{files}（表演段 / 事件窗口不能用于试次级训练）" if files else ""),
              file=sys.stderr)
    raise SystemExit(0 if sel else 1)


if __name__ == "__main__":
    main()
