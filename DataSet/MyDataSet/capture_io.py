"""Capture 会话的公共读取规则（qc_sessions / analyze_yield / prepare_trial_dataset / prepare_timeline_dataset 共用）。

字段名、列顺序、质量取值都以 Docs/采集链路真机化_接口约定_2026-11-22.md 为准（下称「约定」），
这里只做读取，不写任何会话文件；脚本自包含，不 import 后端。

约定 §4.2 的读取规则：
  - 默认跳过：review.json 中 exclude == true 的会话、meta.kind == "compare" 的会话、
    pilot 会话（meta.pilot，或 review.json 里的 pilot 覆盖它；加 --include-pilot 时保留）。
    stopped / error / aborted 的会话**不**跳过：续跑会把它们已完成的合格试次算在内（O11 复核意见）。
  - 可用试次（约定 §2.5，网页 QC 与 prepare_trial_dataset 同一条规则）：
        quality == "ok" 且 attempt == 1 且已评分
    旧数据（stimulus.csv 没有 quality 或 exposed 列）沿用旧规则：quality != "bad" 且 attempt == 1 且已评分。
  - fea.csv 有 ft_src 列时丢弃 ft_src == 2（音频驱动）的行。
  - 同一段时间既有 headset_batch 行又有 api_fea 兜底行时，丢弃 ±1 s 内的 api_fea 行（两种时钟混写，D17）。
  - 可用表演段（posed_usable）：不短于 posed_min_ms、没被暂停打断（interrupted / paused_ms 列；旧数据按
    events.csv 的 pause / auto_pause → resume 区间）、不长于 posed_hold_s × 1.5 + 500 ms。
  - 静息基线（clean_spans）：rest 阶段去掉暂停区间与 App 失焦区间（focus 事件 lost|paused → acquired：
    受试者按 Meta 键进了系统菜单，这段 FEA 不是静息）。
  - 刺激版本：stimulus.csv 的 sha 列（2026-11-23 追加）；旧会话按 meta.playlist 的同一 trial 补（stim_sha）。
    同一 stimulus_id 在不同会话里 sha 不同 = 重新生成过，是不同的刺激内容（sha_warnings）。
"""
import csv
import glob
import json
import os
import re
import sys

import numpy as np

CLASS_NAMES = ["angry", "disgust", "fear", "happy", "neutral", "sad", "surprise"]
FEA_DIM = 70
LEGACY_FEA_DIM = 63

# 约定 §2.1：现有 75 列之后追加的 11 列（顺序固定）
FEA_EXTRA_COLS = ["ft_src", "eye_valid", "gaze_l_yaw", "gaze_l_pitch", "gaze_r_yaw", "gaze_r_pitch", "gaze_conf",
                  "head_yaw", "head_pitch", "head_roll", "sdk_ms"]
GAZE_COLS = ["gaze_l_yaw", "gaze_l_pitch", "gaze_r_yaw", "gaze_r_pitch", "gaze_conf"]
HEAD_COLS = ["head_yaw", "head_pitch", "head_roll"]
_NUM_COLS = ["headset_ms", "conf_lower", "conf_upper"] + FEA_EXTRA_COLS
FT_SRC_AUDIO = 2
QUALITY_VALUES = ["ok", "bad", "not_shown", "skipped", "interrupted"]       # 约定 §2.5
SESSION_FILES = ["meta.json", "fea.csv", "events.csv", "stimulus.csv", "selfreport.csv", "posed.csv"]

USABLE_RULE = 'quality == "ok" 且 attempt == 1 且已评分（旧数据无 quality/exposed 列时：quality != "bad" 且 attempt == 1 且已评分）'


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _min_trials_default(fallback=14):
    """受试者有效试次下限：读后端 use_stimlib/protocol.py 的模块常量 MIN_TRIALS（约定 §2.11），读不到用 14。

    只做文本匹配、不 import 后端，保持脚本自包含；两边因此只有一个数（D4）。
    """
    p = os.path.join(_repo_root(), "CoreCode", "backend", "src", "use_stimlib", "protocol.py")
    try:
        with open(p, encoding="utf-8") as f:
            m = re.search(r"^MIN_TRIALS\s*(?::\s*int)?\s*=\s*(\d+)", f.read(), re.M)
        return int(m.group(1)) if m else fallback
    except OSError:
        return fallback


MIN_TRIALS = _min_trials_default()


def utf8_stdout():
    """Windows 控制台 / 管道默认 GBK，打印 ≥、– 之类会抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


# ── 小工具 ──────────────────────────────────────────────────────────
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def csv_header(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return next(csv.reader(f), []) or []


def read_json(path):
    """→ (dict, error)。文件不存在返回 ({}, "")；损坏返回 ({}, 错误说明)。"""
    if not os.path.exists(path):
        return {}, ""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return (d if isinstance(d, dict) else {}), ""
    except (OSError, ValueError) as e:
        return {}, f"{os.path.basename(path)} 读取失败：{e}"


def to_int(v, default=None):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def to_float(v, default=None):
    try:
        x = float(v)
        return x if np.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "on"}
    return bool(v)


# ── 会话发现与跳过规则 ───────────────────────────────────────────────
def session_info(sdir):
    """一个会话目录 → 元信息（meta.json + review.json）与默认跳过原因（不含 include_pilot 的判断）。"""
    subject = os.path.basename(os.path.dirname(sdir))
    session = os.path.basename(sdir)
    meta, meta_err = read_json(os.path.join(sdir, "meta.json"))
    review, review_err = read_json(os.path.join(sdir, "review.json"))
    pilot = truthy(review["pilot"]) if "pilot" in review else truthy(meta.get("pilot"))
    return {
        "dir": sdir, "subject": subject, "session": session, "meta": meta, "review": review,
        "errors": [e for e in (meta_err, review_err) if e],
        "kind": str(meta.get("kind") or ""), "status": str(meta.get("status") or ""),
        "source": str(meta.get("source") or ""), "pilot": pilot,
        "exclude": truthy(review.get("exclude")), "exclude_reason": str(review.get("exclude_reason") or ""),
        "created_ms": to_int(meta.get("created_ms"), 0) or 0,
        "resumed_from": str(meta.get("resumed_from") or ""),
    }


def skip_reason(info, include_pilot=False):
    """约定 §4.2：exclude / compare / pilot 三种默认跳过；其余（含 stopped / error / aborted）照常读取。"""
    if info["exclude"]:
        return "exclude"
    if info["kind"] == "compare":
        return "compare"
    if info["pilot"] and not include_pilot:
        return "pilot"
    return ""


def list_sessions(root, include_pilot=False, subjects=None, fallback_fea=False):
    """<root>/<subject>/<session>/meta.json → 会话列表（含被跳过的，每项带 "skip" 原因），按受试者、开始时间排序。

    fallback_fea=True：一个 meta.json 都没有时，退回按 fea.csv 找会话（旧时间轴数据）。
    """
    dirs = sorted({os.path.dirname(p) for p in glob.glob(os.path.join(root, "*", "*", "meta.json"))})
    if not dirs and fallback_fea:
        dirs = sorted({os.path.dirname(p) for p in glob.glob(os.path.join(root, "*", "*", "fea.csv"))})
    want = {str(x).lower() for x in subjects} if subjects else None      # 不分大小写（NTFS 上 P01 / p01 是同一目录）
    out = []
    for d in dirs:
        info = session_info(d)
        if want is not None and info["subject"].lower() not in want:
            continue
        info["skip"] = skip_reason(info, include_pilot)
        out.append(info)
    out.sort(key=lambda s: (s["subject"], s["created_ms"], s["session"]))
    return out


def report_skipped(sessions, tag="", file=None):
    """打印被默认规则跳过的会话（一行一个），返回 {原因: 数量}。"""
    counts = {}
    for s in sessions:
        if s["skip"]:
            counts[s["skip"]] = counts.get(s["skip"], 0) + 1
    if counts:
        print(f"{tag}[跳过] " + "，".join(f"{k}={v}" for k, v in sorted(counts.items()))
              + "（review.json exclude / kind=compare / pilot；pilot 可用 --include-pilot 保留）", file=file)
        for s in sessions:
            if s["skip"]:
                why = s["skip"] + (f"：{s['exclude_reason']}" if s["skip"] == "exclude" and s["exclude_reason"] else "")
                print(f"{tag}    {s['subject']}/{s['session']}  {why}", file=file)
    return counts


def _norm_subject(sid):
    """归一键：小写、只留字母数字、数字去前导零。后端 use_stimlib/playback._norm_subject 是同一规则（开始前检查
    subject_reuse 用它提示相近 ID），改一处同步另一处。"""
    s = re.sub(r"[^0-9a-z]", "", sid.lower())
    return re.sub(r"\d+", lambda m: str(int(m.group())), s)


def subject_id_warnings(sessions):
    """受试者 ID 是自由文本（D21）：p1 / p01 / P-01 这类近似 ID 会被当成两个人，LOSO 时同一人跨折泄漏。

    返回警告字符串列表：近似 ID 分组，以及 meta.subject_id 与目录名不一致的会话。
    """
    groups = {}
    for s in sessions:
        groups.setdefault(_norm_subject(s["subject"]), set()).add(s["subject"])
    warns = [f"受试者 ID 疑似同一人：{' / '.join(sorted(v))}（核对后改目录名或在 review.json 排除）"
             for v in groups.values() if len(v) > 1]
    for s in sessions:
        mid = str(s["meta"].get("subject_id") or "")
        if mid and mid != s["subject"]:
            warns.append(f"{s['subject']}/{s['session']}：meta.subject_id={mid} 与目录名不一致")
    return warns


def contract_warnings(info):
    """D19：meta.json 写了 fea_dim / emotion_order 时核对读取端常量。"""
    meta, out = info["meta"], []
    if meta.get("fea_dim") not in (None, FEA_DIM, LEGACY_FEA_DIM):
        out.append(f"meta.fea_dim={meta.get('fea_dim')}，读取端按 {FEA_DIM} 维")
    eo = meta.get("emotion_order")
    if eo and list(eo) != CLASS_NAMES:
        out.append(f"meta.emotion_order={eo} 与读取端 {CLASS_NAMES} 不同（标签按名字匹配，顺序差异不影响）")
    return out


# ── fea.csv ─────────────────────────────────────────────────────────
class Fea:
    """fea.csv 读取结果（按 timestamp_ms 稳定排序）。

    ts (n,) int64 服务器时钟；feats (n, 70) f32；cols {列名: (n,) f64，空串 / 非法为 NaN}（只含文件里有的附加列）；
    source (n,) str 或 None；stats 读取统计（原始行数、各类丢弃数）。
    """

    def __init__(self, ts, feats, cols, source, stats):
        self.ts, self.feats, self.cols, self.source, self.stats = ts, feats, cols, source, stats

    def __len__(self):
        return 0 if self.ts is None else len(self.ts)

    def has(self, *names):
        return all(n in self.cols for n in names)


def _num_array(vals):
    out = np.full(len(vals), np.nan)
    for i, v in enumerate(vals):
        if v != "":
            try:
                out[i] = float(v)
            except ValueError:
                pass
    return out


def _parse_rows(rows, n_f, col_idx, src_idx):
    """一块 csv 行 → (ts, feats (n,70), {附加列}, source, good)；无法解析的行 good=False。"""
    n = len(rows)
    ts = np.full(n, -1, dtype="int64")
    good = np.ones(n, dtype=bool)
    for i, row in enumerate(rows):
        try:
            ts[i] = int(float(row[0]))
        except ValueError:
            good[i] = False
    fv = [row[1:1 + n_f] for row in rows]
    try:
        feats = np.asarray(fv, dtype="float32")
        if feats.ndim != 2:
            raise ValueError
    except ValueError:                           # 行长不一 / 有非法值：逐行读
        feats = np.zeros((n, n_f), dtype="float32")
        for i, v in enumerate(fv):
            try:
                feats[i, :len(v)] = [float(x) for x in v]
            except ValueError:
                good[i] = False
    if feats.shape[1] < FEA_DIM:                 # 旧版 63 维：舌头 7 维补 0
        feats = np.concatenate([feats, np.zeros((n, FEA_DIM - feats.shape[1]), dtype="float32")], axis=1)
    cols = {k: _num_array([row[j] if j < len(row) else "" for row in rows]) for k, j in col_idx.items()}
    source = None if src_idx is None else np.asarray([row[src_idx] if src_idx < len(row) else "" for row in rows])
    return ts, feats[:, :FEA_DIM], cols, source, good


def load_fea(path, drop_audio=True, dedupe_api=True, min_conf=0.0):
    """读 fea.csv → Fea；文件不存在或没有有效行返回 None。

    f0..f69 按位置读（第 2 列起，旧版 63 维补零），附加列按表头名字读，所以旧文件（75 列或 71 列）照旧可读。
    drop_audio：丢弃 ft_src == 2 的行（约定 §4.2）。dedupe_api：丢弃与 headset_batch 行相距 ±1 s 内的 api_fea 行（D17）。
    min_conf > 0：丢弃 min(conf_lower, conf_upper) < min_conf 的行（缺置信度的行保留）。
    """
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", newline="") as f:
        r = csv.reader(f)
        header = next(r, None) or []
        n_f = 0
        for h in header[1:]:
            if re.fullmatch(r"f\d+", h.strip()):
                n_f += 1
            else:
                break
        if n_f not in (LEGACY_FEA_DIM, FEA_DIM):
            n_f = FEA_DIM
        idx = {h.strip(): i for i, h in enumerate(header)}
        col_idx = {name: idx[name] for name in _NUM_COLS if name in idx and idx[name] > n_f}
        src_idx = idx.get("source")
        # 分块解析：长会话（45 min × 90 Hz ≈ 24 万行 × 86 列）整表留成 Python 字符串要上 GB 内存
        parts, chunk = [], []
        for row in r:
            if len(row) >= LEGACY_FEA_DIM + 1:
                chunk.append(row)
                if len(chunk) >= 20000:
                    parts.append(_parse_rows(chunk, n_f, col_idx, src_idx))
                    chunk = []
        if chunk:
            parts.append(_parse_rows(chunk, n_f, col_idx, src_idx))
    if not parts:
        return None
    ts = np.concatenate([p[0] for p in parts])
    feats = np.concatenate([p[1] for p in parts])
    cols = {k: np.concatenate([p[2][k] for p in parts]) for k in col_idx}
    source = None if src_idx is None else np.concatenate([p[3] for p in parts])
    good = np.concatenate([p[4] for p in parts])
    stats = {"n_raw": len(ts), "n_bad_row": int((~good).sum()), "n_audio": 0, "n_api_dup": 0, "n_low_conf": 0}
    keep = good.copy()
    if drop_audio and "ft_src" in cols:
        audio = cols["ft_src"] == FT_SRC_AUDIO
        stats["n_audio"] = int((audio & keep).sum())
        keep &= ~audio
    if dedupe_api and source is not None:
        hb = np.sort(ts[keep & (source == "headset_batch")])
        api_idx = np.where(keep & (source == "api_fea"))[0]
        if len(hb) and len(api_idx):
            t = ts[api_idx]
            k = np.searchsorted(hb, t)
            left, right = hb[np.clip(k - 1, 0, len(hb) - 1)], hb[np.clip(k, 0, len(hb) - 1)]
            dup_idx = api_idx[np.minimum(np.abs(t - left), np.abs(t - right)) <= 1000]
            stats["n_api_dup"] = int(len(dup_idx))
            keep[dup_idx] = False
    if min_conf and min_conf > 0 and "conf_lower" in cols and "conf_upper" in cols:
        c = np.fmin(cols["conf_lower"], cols["conf_upper"])
        low = np.isfinite(c) & (c < min_conf)
        stats["n_low_conf"] = int((low & keep).sum())
        keep &= ~low
    if not keep.any():
        return None
    order = np.argsort(ts[keep], kind="stable")
    sel = np.where(keep)[0][order]
    return Fea(ts[sel], feats[sel], {k: v[sel] for k, v in cols.items()},
               None if source is None else source[sel], stats)


def measured_rate_hz(t):
    """相邻时间戳差（只取 > 0 的）的中位数换算成 Hz（约定 §2.2 的「实测中位数」）。"""
    if t is None or len(t) < 2:
        return None
    d = np.diff(np.asarray(t, dtype="float64"))
    d = d[d > 0]
    if not len(d):
        return None
    return round(1000.0 / float(np.median(d)), 2)


def coverage_bins(ts, on, off, bin_ms=100):
    """约定 §2.2：[on, off] 按 100 ms 分箱，至少有一帧的箱数 ÷ 总箱数（ts 已排序、已去掉 ft_src == 2）。"""
    if ts is None or off <= on:
        return 0.0
    nb = int(np.ceil((off - on) / bin_ms))
    lo, hi = np.searchsorted(ts, on, "left"), np.searchsorted(ts, off, "right")
    if hi <= lo:
        return 0.0
    b = np.clip((ts[lo:hi] - on) // bin_ms, 0, nb - 1)
    return round(len(np.unique(b)) / nb, 3)


def grid_window(ts, feats, start_ms, n, rate_hz, max_gap_ms):
    """[start, start + n/rate) 的等间隔网格；离最近真实帧超过 max_gap/2 的网格点视为空洞（mask=False，值为 0）。"""
    grid = start_ms + np.arange(n) * (1000.0 / rate_hz)
    out = np.zeros((n, feats.shape[1] if feats is not None else FEA_DIM), dtype="float32")
    mask = np.zeros(n, dtype=bool)
    if ts is None or len(ts) < 2 or n == 0:
        return out, mask
    lo, hi = np.searchsorted(ts, grid[0] - max_gap_ms), np.searchsorted(ts, grid[-1] + max_gap_ms)
    t, f = ts[lo:hi], feats[lo:hi]
    if len(t) < 2:
        return out, mask
    idx = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    near = np.minimum(np.abs(t[idx] - grid), np.abs(t[idx - 1] - grid))
    mask = (near <= max_gap_ms / 2) & (grid >= t[0]) & (grid <= t[-1])
    for k in range(out.shape[1]):
        out[:, k] = np.interp(grid, t, f[:, k])
    out[~mask] = 0.0
    return out, mask


def grid_extra(fea, names, start_ms, n, rate_hz, max_gap_ms, mask, angular=False):
    """注视 / 头部列放到与 FEA 同一网格上：(n, len(names)) f32，缺失（空串、空洞、FEA 无效帧）为 NaN。

    每列只用该列有值的行插值；angular=True 时按 360° 展开再插值，避免 ±180° 处跳变被插成 0。
    """
    out = np.full((n, len(names)), np.nan, dtype="float32")
    if fea is None or n == 0:
        return out
    grid = start_ms + np.arange(n) * (1000.0 / rate_hz)
    lo, hi = np.searchsorted(fea.ts, grid[0] - max_gap_ms), np.searchsorted(fea.ts, grid[-1] + max_gap_ms)
    t_all = fea.ts[lo:hi]
    for j, name in enumerate(names):
        if name not in fea.cols:
            continue
        v = fea.cols[name][lo:hi]
        ok = np.isfinite(v)
        t, x = t_all[ok], v[ok]
        if len(t) < 2:
            continue
        if angular:
            x = np.unwrap(x, period=360.0)
        idx = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
        near = np.minimum(np.abs(t[idx] - grid), np.abs(t[idx - 1] - grid))
        good = mask & (near <= max_gap_ms / 2) & (grid >= t[0]) & (grid <= t[-1])
        y = np.interp(grid, t, x)
        if angular:
            y = (y + 180.0) % 360.0 - 180.0
        out[good, j] = y[good]
    return out


def mean_between(ts, feats, a, b, min_frames=5):
    if ts is None:
        return None
    lo, hi = np.searchsorted(ts, a, "left"), np.searchsorted(ts, b, "left")
    return feats[lo:hi].mean(axis=0) if hi - lo >= min_frames else None


# ── events.csv ──────────────────────────────────────────────────────
def phase_rows(events):
    """events.csv 里 event == "phase" 的行 → [(ts_ms, phase, trial)]，按时间排序（trial 是字符串）。"""
    out = []
    for e in events:
        if e.get("event") != "phase":
            continue
        t = to_int(e.get("ts_ms"))
        if t is not None:
            out.append((t, e.get("phase") or "", str(e.get("trial") or "")))
    out.sort(key=lambda x: x[0])
    return out


def phase_spans(events, phase, end_fallback=None):
    """某阶段每次的 [开始, 结束)。结束 = 下一个阶段行；会话停在该阶段时取其后最后一个事件（stopped / done 等），
    再没有就用 end_fallback（一般是 fea 最后一帧），避免中途停止的会话丢掉静息段（D6）。"""
    prows = phase_rows(events)
    all_ts = sorted(t for t in (to_int(e.get("ts_ms")) for e in events) if t is not None)
    spans = []
    for i, (t, ph, _tr) in enumerate(prows):
        if ph != phase:
            continue
        if i + 1 < len(prows):
            end = prows[i + 1][0]
        else:
            later = [x for x in all_ts if x > t]
            end = later[-1] if later else (end_fallback if end_fallback and end_fallback > t else t)
        spans.append((t, end))
    return spans


def baseline_window(prows, trial, onset_ms, fix_s):
    """试次基线窗（D15）：该试次自己的注视期 [fixation 开始, 进入 stimulus 阶段)。

    不取到 onset：stimulus 阶段开始后、头显确认首帧前的等待期里头显还在加载，不是干净的注视基线。
    events.csv 里找不到（旧会话、提前跳过）时退回 [onset − fix_s, onset)。返回 (a, b, "phase" | "fixed")。
    """
    trial = str(trial)
    fix_t = stim_t = None
    for t, ph, tr in prows:
        if tr != trial:
            continue
        if ph == "fixation":
            fix_t, stim_t = t, None              # 同一 trial 多次进入注视（极少）取最后一次
        elif ph == "stimulus" and fix_t is not None and stim_t is None:
            stim_t = t
    if fix_t is not None and stim_t is not None and stim_t - fix_t >= 200 and stim_t <= onset_ms + 1:
        return fix_t, stim_t, "phase"
    return int(onset_ms - fix_s * 1000), int(onset_ms), "fixed"


def count_events(events, name):
    return sum(1 for e in events if e.get("event") == name)


PAUSE_EVENTS = ("pause", "auto_pause")          # 操作员暂停 / 掉线自动暂停（约定 §2.4）；结束于下一个 resume


def pause_intervals(events):
    """events.csv 行 → 暂停区间 [(开始 ms, 结束 ms)]，按时间排序。

    pause 或 auto_pause 开始，到其后第一个 resume 结束；已在暂停中再来的 pause / auto_pause 不另起一段，
    没有暂停时的 resume 忽略；没有配对 resume 的暂停一直延续到 +inf（会话在暂停中停止 / 崩溃）。
    先按 ts_ms 稳定排序再配对（手工合并 .pending.csv 可能打乱行序；服务器时钟回拨时 resume 排到 pause
    之前 → 该暂停延续到 +inf，宁可多丢段）。后端 playback._pause_intervals 是同一实现，改一处要同步另一处。
    """
    rows = []
    for e in events:
        ev = e.get("event") or ""
        if ev in PAUSE_EVENTS or ev == "resume":
            t = to_float(e.get("ts_ms"))
            if t is not None:
                rows.append((t, ev))
    rows.sort(key=lambda x: x[0])
    out, start = [], None
    for t, ev in rows:
        if ev == "resume":
            if start is not None:
                out.append((start, t))
                start = None
        elif start is None:
            start = t
    if start is not None:
        out.append((start, float("inf")))
    return out


def focus_intervals(events):
    """events.csv 的 focus 事件 → App 失焦区间 [(开始 ms, 结束 ms)]（2026-11-23 起的会话才有）。

    "lost since_ms=<n>" / "paused since_ms=<n>" 开始（起点取 since_ms，后端已换算到服务器时钟；读不出用 ts_ms），
    到其后第一个 "acquired" 结束；没有 acquired 的延续到 +inf。按 ts_ms 稳定排序后配对，同 pause_intervals。
    """
    rows = []
    for e in events:
        if (e.get("event") or "") != "focus":
            continue
        t = to_float(e.get("ts_ms"))
        if t is None:
            continue
        detail = (e.get("detail") or "").strip()
        if detail.startswith(("lost", "paused")):
            m = re.search(r"since_ms=(-?\d+)", detail)
            rows.append((t, "start", float(m.group(1)) if m else t))
        elif detail.startswith("acquired"):
            rows.append((t, "end", t))
    rows.sort(key=lambda x: x[0])
    out, start = [], None
    for _t, kind, v in rows:
        if kind == "end":
            if start is not None:
                out.append((start, v))
                start = None
        elif start is None:
            start = v
    if start is not None:
        out.append((start, float("inf")))
    return out


def excluded_intervals(events):
    """不能当基线的时间段：暂停区间（pause_intervals）∪ App 失焦区间（focus_intervals），按开始排序。"""
    return sorted(pause_intervals(events) + focus_intervals(events))


def clean_spans(spans, excluded, min_ms=0):
    """[(a, b)] 去掉 excluded 区间后剩下的子段（只留 ≥ min_ms 的）。"""
    out = []
    for a, b in spans:
        cur = [(a, b)]
        for s, e in excluded:
            nxt = []
            for x, y in cur:
                if e <= x or s >= y:
                    nxt.append((x, y))
                    continue
                if s > x:
                    nxt.append((x, s))
                if e < y:
                    nxt.append((e, y))
            cur = nxt
        out += [(x, y) for x, y in cur if y - x >= min_ms]
    return out


def rest_spans(events, end_fallback=None):
    """静息段（开头的静息基线 + 休息后的 after_break 静息）去掉暂停 / 失焦区间后的子段 [(a, b)]，按时间排序。
    每段附在哪个 rest 阶段里：返回 [(a, b, 阶段开始 ms)]，阶段开始用于「取最近的前一个静息段」。"""
    excl = excluded_intervals(events)
    out = []
    for a, b in phase_spans(events, "rest", end_fallback=end_fallback):
        out += [(x, y, a) for x, y in clean_spans([(a, b)], excl)]
    out.sort()
    return out


# ── stimulus.csv / selfreport.csv ───────────────────────────────────
def playlist_sha_by_trial(meta):
    """meta.playlist → {trial(str): sha}（旧会话 stimulus.csv 没有 sha 列时用）。"""
    out = {}
    for it in (meta or {}).get("playlist") or []:
        if isinstance(it, dict) and it.get("sha"):
            out[str(it.get("trial") or "")] = str(it["sha"])
    out.pop("", None)
    return out


def stim_sha(row, playlist_sha=None):
    """stimulus.csv 一行的刺激版本 sha：有 sha 列取它；没有（旧会话）按同一 trial 取 meta.playlist 的；都没有为空串。"""
    v = (row.get("sha") or "").strip()
    if v:
        return v
    return (playlist_sha or {}).get(str(row.get("trial") or ""), "")


def sha_warnings(rows):
    """rows = [(stimulus_id, sha, "<subject>/<session>")] → 同一 stimulus_id 出现多个 sha 时的警告（重新生成过）。"""
    by_id = {}
    for sid, sha, where in rows:
        if sid and sha:
            by_id.setdefault(sid, {}).setdefault(sha, set()).add(where)
    out = []
    for sid, shas in sorted(by_id.items()):
        if len(shas) > 1:
            parts = [f"{sha[:8]}（{len(w)} 场，如 {sorted(w)[0]}）" for sha, w in sorted(shas.items())]
            out.append(f"刺激 {sid} 在不同会话里是不同版本（sha {' / '.join(parts)}）：重新生成过，统计 / 训练时别混在一起")
    return out


def is_new_stimulus_format(stim_rows):
    """stimulus.csv 同时有 quality 与 exposed 列 → 按约定 §2.5 的新规则判可用；否则沿用旧规则。"""
    return bool(stim_rows) and "quality" in stim_rows[0] and "exposed" in stim_rows[0]


def trial_usable(row, rated, new_format, keep_repeats=False):
    """→ (可用?, 原因)。原因：""、"quality:<取值>"、"repeat"、"no_rating"。"""
    q = (row.get("quality") or "").strip()
    if new_format:
        if q != "ok":
            return False, f"quality:{q or '?'}"
    elif q == "bad":
        return False, "quality:bad"
    if (to_int(row.get("attempt"), 1) or 1) > 1 and not keep_repeats:
        return False, "repeat"
    if not rated:
        return False, "no_rating"
    return True, ""


def was_exposed(row):
    """该行刺激是否真的呈现给了受试者：有 exposed 列按它；旧数据以 onset_src 不是 timeout 视为曝光（约定 §2.6）。"""
    if "exposed" in row and (row.get("exposed") or "") != "":
        return (to_int(row.get("exposed"), 0) or 0) == 1
    return (row.get("onset_src") or "") != "timeout"


# ── posed.csv ───────────────────────────────────────────────────────
#
# 可用表演段的统一规则见 posed_usable（prepare_trial_dataset / analyze_yield / qc_sessions 共用，
# 后端 playback.py 复制了一份）。posed.csv 列：onset_ms, offset_ms, emotion, rep, fea_cov[, interrupted, paused_ms]
# ——后两列 2026-11-22 追加，含义同 stimulus.csv；旧会话没有，改按 events.csv 的暂停区间判断。
POSED_MIN_FRAC = 0.5      # 与后端 playback.POSED_MIN_FRAC 一致（续跑判「做过这一类表演」用同一条规则）
POSED_MIN_MS = 200
POSED_LONG_FRAC = 1.5     # 比 posed_hold_s × 1.5 + 500 ms 还长的段不收（暂停没记下来时把菜单 / 看电脑也算进去了）
POSED_LONG_PAD_MS = 500
POSED_DROP_REASONS = ("posed_short", "posed_interrupted", "posed_long")      # 约定 4.2 节只定义这三种


def posed_min_ms(meta):
    """一段表演至少多长才算有效：max(200 ms, posed_hold_s × 0.5)，posed_hold_s 取 meta.settings（没有时只用 200 ms）。

    被「停止」/「跳过」截断的 hold 后端也照实写进 posed.csv（offset = 截断时刻，可能只有零点几秒、
    受试者还没来得及做表情），读取时按这条规则丢弃，不能当成该类别的表演样本。
    """
    return max(POSED_MIN_MS, POSED_MIN_FRAC * _posed_hold_s(meta) * 1000.0)


def _posed_hold_s(meta):
    """meta.settings.posed_hold_s；没有 / 非法 / ≤ 0 时返回 0（= 未知）。"""
    hold = to_float(((meta or {}).get("settings") or {}).get("posed_hold_s"), 0.0) or 0.0
    return hold if hold > 0 else 0.0


def posed_max_ms(meta):
    """一段表演最长多长还算正常：posed_hold_s × 1.5 + 500 ms；posed_hold_s 未知时返回 None（不做这项检查）。"""
    hold = _posed_hold_s(meta)
    return hold * 1000.0 * POSED_LONG_FRAC + POSED_LONG_PAD_MS if hold else None


def posed_has_flags(row):
    """这一行按新格式判打断吗：interrupted 或 paused_ms 至少一格非空（同 was_exposed 的写法）。

    只看列在不在不够：崩溃时截断的末行由 DictReader 补成 None，新表头下的空格子也会出现；
    这种行没有可信的标记，退回旧数据规则（按 events.csv 暂停区间判），宁可多丢段。
    """
    return any(row.get(k) is not None and str(row.get(k)).strip() != "" for k in ("interrupted", "paused_ms"))


def posed_was_interrupted(row, pauses=None):
    """该段 hold 是否被打断。

    有标记（posed_has_flags）：interrupted ≠ 0 或 paused_ms > 0（无法解析的格子按 0）。
    没有标记（旧数据 5 列 / 截断行）：[onset, offset] 与 pause_intervals(events) 的任一暂停区间重叠
    （严格重叠：只碰到边界不算）。
    """
    if posed_has_flags(row):
        return (to_float(row.get("interrupted"), 0.0) or 0.0) != 0 or (to_float(row.get("paused_ms"), 0.0) or 0.0) > 0
    on, off = to_float(row.get("onset_ms")), to_float(row.get("offset_ms"))
    if on is None or off is None:
        return False
    return any(a < off and b > on for a, b in (pauses or ()))


def posed_usable(row, meta=None, pauses=None):
    """posed.csv 一行能不能当表演样本 → (ok, 原因)；原因：None / "posed_short" / "posed_interrupted" /
    "posed_long"（按此顺序判定，命中第一条即返回；约定 4.2 节）。

      - 时长 < posed_min_ms(meta)（被停止 / 跳过截断的 hold；onset / offset 缺失或非法按 0 ms）→ posed_short
      - 被暂停 / 自动暂停打断（posed_was_interrupted）           → posed_interrupted
      - 时长 > posed_hold_s × 1.5 + 500 ms（posed_hold_s 未知时不查）→ posed_long
    pauses = pause_intervals(events.csv)，只有没有标记的行（旧数据 / 截断行）用得到。

    后端 use_stimlib/playback.py 不能 import 这里，复制了同一条规则（_posed_usable / _pause_intervals：
    续跑判「表演集是否完整」、会话 QC）；改这里时同步改那边。
    """
    on, off = to_float(row.get("onset_ms")), to_float(row.get("offset_ms"))
    dur = (off - on) if on is not None and off is not None else 0.0
    if dur < posed_min_ms(meta):
        return False, "posed_short"
    if posed_was_interrupted(row, pauses):
        return False, "posed_interrupted"
    mx = posed_max_ms(meta)
    if mx is not None and dur > mx:
        return False, "posed_long"
    return True, None


def posed_rows(sdir, meta=None, events=None):
    """读会话的 posed.csv → [(row, ok, 原因)]（posed_usable 判定）。events 不给时读同目录的 events.csv。"""
    rows = read_csv(os.path.join(sdir, "posed.csv"))
    if not rows:
        return []
    if events is None:
        events = read_csv(os.path.join(sdir, "events.csv"))
    pauses = pause_intervals(events)
    return [(r, *posed_usable(r, meta, pauses)) for r in rows]


def reports_by_trial(rows):
    """selfreport.csv → {trial: 最后一次提交的行}。"""
    out = {}
    for r in rows:
        out[str(r.get("trial") or "")] = r
    out.pop("", None)
    return out
