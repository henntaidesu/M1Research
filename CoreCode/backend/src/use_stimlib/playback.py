"""头显播放控制 + 实验会话记录：网页发指令，头显轮询状态并照做，后端是唯一的时钟。

跨组件约定见 Docs/采集链路真机化_接口约定_2026-11-22.md（本模块实现第 2 节）。

外网部署下服务器连不进头显（见 CLAUDE.md），所以是「头显拉状态」：
GET /api/stimlib/playback?client=vr 每 0.3s 一次（兼作在线心跳，并带回 server_ms 供头显对时）。
头显每秒回报一次播放状态（POST /api/stimlib/playback/status，含 App 版本、权限、实测采样率、电量、
是否戴着……），并逐帧采 FEA、每秒批量上传（POST /api/stimlib/fea，附 batch_id 与头显估计的时钟偏移）。

模式：
  manual    网页手动选刺激 → 播放 / 暂停 / 跳转 / 灰屏 / 评分 / 停止（调试、演示）
  sequence  按流程自动跑一场实验，两种：
            protocol  正式实验：静息基线 → 表演校准 → [注视 → 刺激 → 自评 → 恢复] × 试次数（protocol.py），
                      各阶段时长 / 评分方式按刺激的 trial_class 取试次模板（trialtypes.py）；
                      中间按设定插休息；每个试次判 quality，按规则重排（见 _maybe_requeue）
            compare   图片线 vs 视频线预评定（A/B 平衡分组，见 build_compare_playlist）

开始前检查（preflight）：头显在线（最近一次 playback/status 回报 < 3 s）、新版 App、权限、视觉追踪、
采样率、时钟、缓存（按 "<id>@<sha>" 核对头显磁盘上的文件）、流程、App 焦点、生成任务、距离传感器……
有 error 级不通过时拒绝开始，除非 force（记进 meta.forced_checks）。

运行中掉线自动暂停：_wait_phase 每 50 ms 检查（休息阶段 break 不查，休息结束时查一次），按优先级
user_absent（没戴着 > 2 s）> app_unfocused（App 失去焦点 / 被系统挂起 > 0.5 s：受试者按了 Meta 键进系统菜单、
系统弹窗；头显回报停了也按最后一次的状态判）> headset_offline（回报 > 3 s 没来）> fea_stalled（FEA 批次 > 4 s
没来，只在 FEA_STALL_PHASES 判），任一满足就自动暂停（auto_pause 事件 + state.auto_pause_reason）。
暂停中原因可以升级为 user_absent / app_unfocused（写 auto_pause_reason 事件 "<旧>-><新>"，不算第二次 auto_pause）。
只能由操作员点「继续」恢复；原因是 app_unfocused / user_absent 且头显 3 s 内的回报仍显示该状况时拒绝继续
（RuntimeError → 409），除非 force（resume 事件 detail 记 "<原因> forced"）。
焦点：头显回报 app_focus=false / app_paused=true 时写 focus 事件（"lost|paused since_ms=<服务器时刻>"，
回到焦点写 "acquired dur_ms=<n>"）；与试次 [onset, offset] 或表演 hold 重叠的失焦区间把它记为 interrupted。

计时以后端为准，但**刺激阶段要等头显确认已开始呈现才计时**（或等待超时）：外网下载、
视频准备都要时间，否则受试者实际看到的时长会比设定短且每次不一样。
头显确认时带上 onset_headset_ms（首帧可见的头显时刻），用它回报的时钟偏移换算成服务器时钟作为 onset
（onset_src=headset）；没带就用服务器收到确认的时刻（server），等确认超时则记 timeout，
确认前就被跳过 / 停止记 none（并立刻撤下刺激）。超时或跳过之后才到的确认写 ack_late 事件，
并把该试次记为 exposed=1。等确认期间的暂停只有与曝光重叠的部分才算打断（interrupted）。
场景 / 模仿片段里的事件时刻（巨响、片段结束……）由头显打点，POST /api/stimlib/events 写进 events.csv。

每场实验直接落成训练用的时间轴格式（与 use_capture/session_store 同一套，切窗脚本可直接读）：
  Capture/<subject>/<session_id>/
    meta.json        受试者、流程快照、播放顺序、种子、实测 FEA 帧率、时钟偏移、头显信息、状态（原子写）
    fea.csv          timestamp_ms(服务器时钟), f0..f69, headset_ms, source, conf_lower, conf_upper,
                     ft_src, eye_valid, gaze_l_yaw, gaze_l_pitch, gaze_r_yaw, gaze_r_pitch, gaze_conf,
                     head_yaw, head_pitch, head_roll, sdk_ms（null / 旧头显缺的列写空串）
    events.csv       每个阶段的起止与事件（服务器时钟），…, detail, src(server/headset), headset_ms
    stimulus.csv     onset_ms, image_id, target_emotion(=条件), offset_ms, dwell_ms, scene_id, trial, line,
                     attempt, fea_cov, quality, onset_src, kind, trial_class, exposed, interrupted, paused_ms,
                     sha（呈现的那个文件的 sha，同 meta.playlist[].sha；同一 id 重新生成后 sha 会变）
    selfreport.csv   timestamp_ms, image_id, label7, valence, arousal, scene_id, trial, rating_ms, intensity, attempt,
                     rating_mode(full/quick), rating_src(headset/operator)
    posed.csv        onset_ms, offset_ms, emotion, rep, fea_cov, interrupted, paused_ms
                     （表演校准，标签就是提示的类别；hold 被暂停 / 跳过 / 停止截断记 interrupted=1，见 _run_posed）
    review.json      会后复核（排除标记、问卷分数、备注），POST .../review 合并写入
自评同时追加到 Stimulus/lib/ratings.csv（跨会话汇总，方案对比用）。
CSV 被占用（如在 Excel 里打开）时写进 <name>.pending.csv 并设置 state.write_warning，绝不中止实验（safe_io）。
"""
import bisect
import collections
import csv
import io
import json
import logging
import math
import os
import random
import re
import subprocess
import threading
import time

from .. import config
from ..safe_path import is_safe_id
from ..use_model.fea_emotion import FEA_DIM, OVR_FACE_EXPRESSIONS, normalize_blendshapes
from ..use_web import stimulus_control
from . import catalog, conditions, library, protocol, safe_io, scenes, trialtypes

logger = logging.getLogger(__name__)

SEQ_DEFAULTS = {"fixation_s": 5.0, "stimulus_s": 30.0, "rating_timeout_s": 0.0, "recovery_s": 10.0,
                "ack_timeout_s": 20.0, "rest_s": 0.0,
                # 以下默认关闭（compare 预评定用）；正式实验的取值来自 protocol.json
                "posed_reps": 0, "posed_hold_s": 4.0, "posed_relax_s": 3.0,
                "recovery_long_s": 30.0, "long_recovery_arousal": 0, "break_every": 0, "break_s": 120.0,
                "rest_after_break_s": 0.0, "require_label7": False, "ask_intensity": False,
                "min_fea_coverage": 0.8, "requeue_bad": False, "max_attempts": 1,
                "templates": {}}

# ── 约定里的阈值（接口约定 2.2–2.5）──
HEADSET_ONLINE_S = 3.0        # 最近一次 playback/status 回报距今 < 3 s 才算在线
USER_ABSENT_S = 2.0           # user_present == false 持续 > 2 s → 自动暂停
APP_UNFOCUS_S = 0.5           # app_focus == false 或 app_paused == true 持续 > 0.5 s → 自动暂停（break 以外的所有阶段）
RESUME_FRESH_S = 3.0          # 「继续」守卫：头显回报距今 < 3 s 且仍显示失焦 / 没戴时拒绝继续（除非 force）
UNFOCUS_BACKDATE_MS = 5000    # 失焦起点 = focus_lost_ms + 时钟偏移，最多往前追溯 5 s
# FEA 停传的兜底判断（新版 App 按 Meta 键会立刻回报 app_focus=false，0.5 s 就判 app_unfocused；
# 旧 App 不报焦点时只能靠这一条）。rating 不判：评分面板不需要 FEA。
# posed_relax 也判：hold 后段按 Meta 键时停传 4 s 才判出来，relax 不判的话自动暂停会落到下一段 hold 的开头
FEA_STALL_S = 4.0             # 最近一次 FEA 批次距今 > 4 s → 自动暂停（只在下列阶段判断）
FEA_STALL_PHASES = ("rest", "posed", "posed_relax", "fixation", "stimulus")
# 自动暂停原因的优先级（暂停中可升级为更高的 user_absent / app_unfocused）
AUTO_REASON_RANK = {"fea_stalled": 1, "headset_offline": 2, "app_unfocused": 3, "user_absent": 4}
AUTO_UPGRADE_TO = ("user_absent", "app_unfocused")
RESUME_REFUSE_MSG = {
    "app_unfocused": "头显 App 失去焦点：受试者按了 Meta 键（系统菜单）或系统弹窗挡住了 App，面部数据已停止。"
                     "请受试者再按一次 Meta 键回到 App，画面恢复后再点「继续」",
    "user_absent": "受试者还没戴回头显（头显仍回报没戴着）：戴好、画面恢复后再点「继续」",
}
MIN_FEA_HZ = 25.0             # 开始前检查：实测采样率下限
COVERAGE_BIN_MS = 100         # 覆盖率分箱宽度
MAX_REQUEUES = 3              # 每个刺激在一场里最多重排次数
BATCH_DEDUP_N = 500           # FEA 批次按 batch_id 去重的窗口
FT_SRC_AUDIO = 2              # fea 行的 ft_src：1 = 视觉，2 = 音频，0 = 未知；音频行照常落盘但不计覆盖率
POSED_MIN_FRAC = 0.5          # 一段表演至少有 posed_hold_s 的一半长（且 ≥ POSED_MIN_MS）才可用（_posed_usable）
POSED_MIN_MS = 200
POSED_LONG_FRAC = 1.5         # 一段表演比 posed_hold_s × 1.5 + POSED_LONG_PAD_MS 还长 → 不可用（计时出错 / 旧数据把暂停算进了 hold）
POSED_LONG_PAD_MS = 500

# ── CSV 表头（只在列尾追加新列，原有列顺序不变）──
FEA_EXTRA_COLS = ["ft_src", "eye_valid", "gaze_l_yaw", "gaze_l_pitch", "gaze_r_yaw", "gaze_r_pitch", "gaze_conf",
                  "head_yaw", "head_pitch", "head_roll", "sdk_ms"]
FEA_HEADER = (["timestamp_ms"] + [f"f{i}" for i in range(FEA_DIM)]
              + ["headset_ms", "source", "conf_lower", "conf_upper"] + FEA_EXTRA_COLS)
ROW_LEN_LEGACY = 1 + FEA_DIM + 2                       # 73：[headset_ms, f0..f69, conf_lower, conf_upper]
ROW_LEN = ROW_LEN_LEGACY + len(FEA_EXTRA_COLS)         # 84：再加 ft_src … sdk_ms
# 下标 73..83 的格式：(小数位 / "int" / "bool")
_EXTRA_FMT = ["int", "bool", 2, 2, 2, 2, 3, 2, 2, 2, "ms"]

EVENTS_HEADER = ["ts_ms", "trial", "phase", "event", "stimulus_id", "scene_id", "line", "condition", "detail",
                 "src", "headset_ms"]
STIMULUS_HEADER = ["onset_ms", "image_id", "target_emotion", "offset_ms", "dwell_ms", "scene_id", "trial", "line",
                   "attempt", "fea_cov", "quality", "onset_src", "kind", "trial_class",
                   "exposed", "interrupted", "paused_ms", "sha"]
SELFREPORT_HEADER = ["timestamp_ms", "image_id", "label7", "valence", "arousal", "scene_id", "trial", "rating_ms",
                     "intensity", "attempt", "rating_mode", "rating_src"]
POSED_HEADER = ["onset_ms", "offset_ms", "emotion", "rep", "fea_cov", "interrupted", "paused_ms"]
_CSV_HEADERS = {"events.csv": EVENTS_HEADER, "stimulus.csv": STIMULUS_HEADER,
                "selfreport.csv": SELFREPORT_HEADER, "posed.csv": POSED_HEADER}

QUALITIES = ("ok", "bad", "not_shown", "skipped", "interrupted")
REVIEW_Q_KEYS = ("ssq_total", "panas_pre_pos", "panas_pre_neg", "panas_post_pos", "panas_post_neg", "ipq")

_LOCK = threading.RLock()
_state = {
    "version": 0, "mode": "idle", "phase": "idle", "stimulus": None, "paused": False,
    "seek": {"pos_s": 0.0, "ver": 0}, "phase_started_ms": 0, "phase_duration_s": None,
    "waiting_headset": False, "run": None, "manual_subject": "anon",
    "cue": None,                  # 表演校准当前提示 {"emotion", "rep", "i", "n"}
    "upcoming": None,             # 注视阶段：接下来要呈现的刺激（头显据此把灰屏亮度匹配到该图）
    "rating_opts": {"require_label7": False, "ask_intensity": False},
    "auto_pause_reason": "",      # user_absent / app_unfocused / headset_offline / fea_stalled；操作员点「继续」才清空
    "write_warning": "",          # CSV / meta 写不进时的提示（已暂存到 .pending.csv）
}
_manual_prefetch: list = []
_prefetch_requested = False       # 本次后端启动后是否请求过预缓存（开始前检查的 cache 项：没请求过判失败）
_prefetch_all = False             # 上次请求的是 "all"（= 当前流程要用的刺激）：preflight / 开始前按当前流程刷新
_prefetch_ids: list = []          # 上次请求的显式 id 列表：刷新时逐个重新查 catalog（拿当前的 url / sha）

# 头显回报（playback/status）。新版 App 的字段见约定 1.5；旧版 App 不报的字段保持 None / ""。
# app_focus / focus_lost_ms / app_paused：焦点（C1）；dl_id / dl_progress / prefetch_error：预缓存进度。
# cached_keys（"<id>@<sha>" 列表）是 list，单独处理：没报为 None（旧 App → 退回按 cached_ids 核对）。
_HS_NEW_FIELDS = {
    "app_version": "str", "instance_id": "str", "ft_perm": "bool", "et_perm": "bool", "ft_src": "str",
    "fea_hz": "float", "display_hz": "float", "backlog": "int", "dropped": "int", "backend_url": "str",
    "transport": "str", "battery": "float", "battery_state": "str", "user_present": "bool",
    "phase_seen": "str", "version_seen": "int",
    "app_focus": "bool", "focus_lost_ms": "int", "app_paused": "bool",
    "dl_id": "str", "dl_progress": "float", "prefetch_error": "str",
}
_hs = {"stimulus_id": "", "state": "", "position_s": 0.0, "cached_ids": [], "cached_keys": None, "error": "",
       "ts_ms": 0, "clock_offset_ms": None, "fea_ok": None, "kind": "",
       **{k: ("" if t == "str" else None) for k, t in _HS_NEW_FIELDS.items()},
       "fea_rate_hz": None}       # 最近一批 FEA 声明的 rate_hz（头显按批实测）

_items: list = []                 # [{trial, stimulus, status, rating, attempt, fea_cov, quality, exposed, ...}]
_seq_thread = None
_seq_stop = threading.Event()
_seq_skip = threading.Event()
_run_gen = 0                      # 每开始一场 +1；旧线程只收尾自己那一场（防 stop / start 竞争）
_cur_item = None                  # 正在跑的试次（暂停 / 迟到确认要改它的标记）
_cur_posed = None                 # 正在进行的表演 hold {interrupted, paused_ms, _pause_from}（暂停要记进它）
_exposures = collections.Counter()  # 本受试者各刺激的曝光次数（续跑链 + 本场）→ attempt
_requeues = collections.Counter()   # 本场各刺激已重排次数
_run_private: dict = {}           # 不下发给头显的运行信息：subject_info / forced_checks / headset 汇总 …
_run_t0 = 0.0                     # 本场开始的 monotonic 时刻（算 elapsed_s）
_run_paused_s = 0.0               # 本场累计暂停秒数
_pause_mono = 0.0                 # 当前这次暂停开始的 monotonic 时刻；0 = 没在暂停
_live_ref_ms = 0                  # 掉线判断的起算点（开始 / 每次继续 / 休息结束时重置，给头显留出完整的阈值）
_absent_since = 0                 # user_present 变成 false 的服务器时刻；0 = 戴着或没回报
_unfocus_since = 0                # App 失焦 / 被挂起的起点（服务器时钟）；0 = 有焦点或没回报
_forced_skip: set = set()         # 强制继续越过的原因（user_absent / app_unfocused）：头显报告该状况解除前不再据此自动暂停
_unfocus_iv: list = []            # 本场已结束的失焦区间 [(start_ms, end_ms)]（判试次 / 表演 hold 是否被打断）
_hs_err_seen: set = set()         # 本场已写过 headset_error 事件的 (试次, 错误文本)

_accum_s = 0.0
_resume_t = 0.0
_counting = False
_phase_mono = 0.0                 # 进入当前阶段的 monotonic 时刻
_ack_wait_t = 0.0
_stim_onset_ms = 0
_ack_timed_out = False
_onset_src = ""

_session_dir = None
_fea_file = None
_fea_writer = None
_fea_last_flush = 0.0
_fea_rows = 0
_fea_batch_ms = 0                  # 最近一次收到（含有效行的）头显批量 FEA 的服务器时间
_fea_recent = collections.deque()  # (server_ms, n_rows)，估算实收帧率（只数通过校验的行）
_fea_ts: list = []                 # 本会话已落盘的非音频帧的服务器时间（升序），算覆盖率
_rate_hist = collections.Counter()  # 本会话相邻 headset_ms 差（ms）的直方图 → 实测帧率中位数
_last_hms = None
_rejected_rows = 0                 # 不合格式被丢弃的 FEA 行（累计）
_batch_seen: set = set()           # 最近 BATCH_DEDUP_N 个 batch_id
_batch_order = collections.deque()
_event_seen: set = set()           # 本会话已写的头显打点 (headset_ms, key, stimulus_id)，重试不重复写
_BACKEND_REV = None


def _now_ms() -> int:
    return int(time.time() * 1000)


def _bump() -> None:
    _state["version"] += 1


# ── 状态 ────────────────────────────────────────────────────────────
def _elapsed() -> float:
    if not _counting:
        return _accum_s
    return _accum_s + (time.monotonic() - _resume_t)


def _run_elapsed() -> float:
    """本场已运行时长（不含暂停）。"""
    if not _run_t0:
        return 0.0
    now = time.monotonic()
    paused = _run_paused_s + ((now - _pause_mono) if _pause_mono else 0.0)
    return max(0.0, now - _run_t0 - paused)


def state() -> dict:
    with _LOCK:
        s = json.loads(json.dumps(_state))
        s["phase_elapsed_s"] = round(_elapsed(), 2)
        s["lang"] = stimulus_control.get_control()["lang"]
        s["prefetch"] = _prefetch_list()
        s["recording"] = _fea_writer is not None
        s["server_ms"] = _now_ms()        # 头显用往返时间估计时钟偏移
        if s["run"] is not None and _state["mode"] == "sequence":
            s["run"]["elapsed_s"] = round(_run_elapsed(), 1)
    return s


def sequence_running() -> bool:
    """有一场实验在跑（含收尾）：生成线程此时不能替换刺激文件（app.py 的 /generate 据此返回 409）。"""
    return _state["mode"] == "sequence" or (_seq_thread is not None and _seq_thread.is_alive())


def _fea_hz() -> float:
    """后端最近 5 秒实收（通过校验）的 FEA 行速率。"""
    now = _now_ms()
    while _fea_recent and now - _fea_recent[0][0] > 5000:
        _fea_recent.popleft()
    return round(sum(n for _, n in _fea_recent) / 5.0, 1)


def _hs_age_s(now_ms: int | None = None):
    if not _hs["ts_ms"]:
        return None
    return ((now_ms or _now_ms()) - _hs["ts_ms"]) / 1000


def headset_online() -> bool:
    """头显在线 = 最近一次 playback/status 回报距今 < 3 s（不再用通用 presence，旧面板的心跳不算）。"""
    age = _hs_age_s()
    return age is not None and age < HEADSET_ONLINE_S


def headset_status() -> dict:
    """GET /playback/headset：头显回报的全部字段 + online / age_s + 后端实收帧率与缓存计数。

    fea_hz：新版 App 回报的头显端实测采样率；旧版 App 不报时用后端实收速率（fea_hz_recv）。
    cached_count / prefetch_count：预缓存列表里带媒体的刺激，头显磁盘上已有当前 sha 文件的个数 / 总数
    （新版 App 报 cached_keys 时按 "<id>@<sha>" 核对，旧版按 cached_ids 只比 id，见 _missing_media）。
    """
    with _LOCK:
        h = dict(_hs)
        h["cached_ids"] = list(_hs["cached_ids"])
        h["cached_keys"] = None if _hs["cached_keys"] is None else list(_hs["cached_keys"])
        recv = _fea_hz()
        h["fea_hz_recv"] = recv
        if h.get("fea_hz") is None:
            h["fea_hz"] = recv
        h["fea_rows"] = _fea_rows
        h["rejected_rows"] = _rejected_rows
        h["prefetch_requested"] = _prefetch_requested
        pref = _media_keys(_prefetch_list())
    age = _hs_age_s()
    h["age_s"] = round(age, 1) if age is not None else None
    h["online"] = age is not None and age < HEADSET_ONLINE_S
    h["cached_count"] = len(pref) - len(_missing_media(pref, h["cached_keys"], h["cached_ids"]))
    h["prefetch_count"] = len(pref)
    return h


def _media_keys(stims: list) -> list:
    """带媒体（有 url）的刺激 → 去重的 [(id, sha)]（按出现顺序）。"""
    out, seen = [], set()
    for s in stims:
        if s.get("url"):
            k = (s["id"], s.get("sha") or "")
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


def _missing_media(media: list, cached_keys, cached_ids) -> list:
    """media = [(id, sha)] 里头显还没缓存的项。cached_keys 不为 None（新版 App）时按 "<id>@<sha>" 核对
    （重新生成过的刺激 sha 变了，旧文件不算）；否则退回按 cached_ids 只比 id（旧版 App）。"""
    if cached_keys is not None:
        keys = set(cached_keys)
        return [(i, sha) for i, sha in media if f"{i}@{sha}" not in keys]
    ids = set(cached_ids or [])
    return [(i, sha) for i, sha in media if i not in ids]


def _prefetch_list() -> list:
    if _state["mode"] == "sequence" and _items:
        idx = (_state["run"] or {}).get("index", 0)
        return [it["stimulus"] for it in _items[max(0, idx - 1):]]
    return list(_manual_prefetch)


def _conv(kind: str, v):
    """头显回报字段的类型转换：非法值一律当没报（None / ""）。"""
    if kind == "str":
        return str(v if v is not None else "")[:300]
    if v is None or v == "":
        return None
    try:
        if kind == "bool":
            if isinstance(v, str):
                return v.strip().lower() in ("1", "true", "yes")
            return bool(v)
        if kind == "int":
            return int(float(v))
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def report(body: dict) -> dict:
    """头显回报：{stimulus_id, state(loading/playing/shown/paused/error), position_s, cached_ids, error,
    clock_offset_ms, fea_ok, onset_headset_ms?, kind?} + 新版 App 的 app_version / instance_id / 权限 /
    ft_src / fea_hz / display_hz / backlog / dropped / backend_url / transport / battery / user_present /
    phase_seen / version_seen（约定 1.5）。

    确认开始呈现时，onset 优先用头显首帧时刻 + 时钟偏移（服务器 − 头显）；换算结果不在
    [进入刺激阶段 − 1 s, 现在 + 1 s] 内（偏移没估好 / 头显时钟跳变）就退回服务器接收时刻。
    刺激时长从 onset 起算，所以头显打点更早时，后端会相应少等一点。
    instance_id 变了写 app_restart 事件，transport 变了写 transport 事件（detail 形如 wifi->usb）。
    新版 App 另报 app_focus / focus_lost_ms / app_paused（焦点，见 _note_focus）、cached_keys（"<id>@<sha>"）、
    dl_id / dl_progress / prefetch_error（预缓存进度）。实验中 error 非空时写 headset_error 事件
    （detail = error 前 200 字，同一试次同一文本只写一次）。
    """
    global _counting, _resume_t, _stim_onset_ms, _onset_src, _absent_since
    with _LOCK:
        now = _now_ms()
        prev_inst, prev_tr = _hs["instance_id"], _hs["transport"]
        ck = body.get("cached_keys")
        _hs.update({
            "stimulus_id": str(body.get("stimulus_id") or ""),
            "state": str(body.get("state") or ""),
            "position_s": _conv("float", body.get("position_s")) or 0.0,
            "cached_ids": [str(x) for x in (body.get("cached_ids") or [])][:2000],
            "cached_keys": [str(x) for x in ck][:4000] if isinstance(ck, list) else None,
            "error": str(body.get("error") or "")[:300],
            "ts_ms": now,
            "clock_offset_ms": _conv("int", body.get("clock_offset_ms")),
            "fea_ok": body.get("fea_ok"),
            "kind": str(body.get("kind") or ""),
        })
        for k, t in _HS_NEW_FIELDS.items():
            _hs[k] = _conv(t, body.get(k))
        if _hs["user_present"] is False:
            _absent_since = _absent_since or now
        else:
            _absent_since = 0
            _forced_skip.discard("user_absent")
        _note_focus(now)
        inst, tr = _hs["instance_id"], _hs["transport"]
        if prev_inst and inst and inst != prev_inst:
            _event("app_restart", detail=f"{prev_inst}->{inst}")
        if prev_tr and tr and tr != prev_tr:
            _event("transport", detail=f"{prev_tr}->{tr}")
        _note_headset_error()
        _note_headset_meta()

        stim = _state["stimulus"]
        if (_state["waiting_headset"] and stim and _hs["stimulus_id"] == stim["id"]
                and _hs["state"] in ("playing", "shown")):
            onset, src = now, "server"
            try:
                hms, off = body.get("onset_headset_ms"), body.get("clock_offset_ms")
                if hms is not None and off is not None:
                    cand = int(hms) + int(off)
                    if _state["phase_started_ms"] - 1000 <= cand <= now + 1000:
                        onset, src = min(cand, now), "headset"
            except (TypeError, ValueError):
                pass
            _state["waiting_headset"] = False
            _state["phase_started_ms"] = _stim_onset_ms = onset
            _onset_src = src
            _counting = not _state["paused"]
            _resume_t = time.monotonic() - (now - onset) / 1000
            it = _cur_item
            if it is not None and _state["mode"] == "sequence" and it["stimulus"]["id"] == stim["id"]:
                _note_ack_pauses(it, now, onset)
            _event("ack", detail=f"{_hs['state']} onset={src}")
            _bump()
        else:
            _check_late_ack()
    return {"ok": True}


def _hs_unfocused() -> bool:
    """最近一次回报显示 App 失焦或被挂起（旧 App 不报这两个字段 → False，后端行为与以前相同）。"""
    return _hs["app_focus"] is False or _hs["app_paused"] is True


def _note_focus(now: int) -> None:
    """头显回报后更新失焦状态（调用方持锁）。

    失焦（app_focus=false 或 app_paused=true）且之前有焦点：起点 = focus_lost_ms + clock_offset_ms，
    夹到 [now − 5 s, now]（没报 / 换算不了就用收到回报的时刻），写 focus 事件 "lost|paused since_ms=<起点>"。
    回到焦点（不再失焦）：把 [起点, now) 记进 _unfocus_iv，写 "acquired dur_ms=<n>"。
    """
    global _unfocus_since
    if _hs_unfocused():
        if not _unfocus_since:
            since = now
            lost, off = _hs["focus_lost_ms"], _hs["clock_offset_ms"]
            if lost is not None and off is not None:
                since = min(now, max(now - UNFOCUS_BACKDATE_MS, lost + off))
            _unfocus_since = since
            _event("focus", detail=f"{'paused' if _hs['app_paused'] is True else 'lost'} since_ms={since}")
    elif _unfocus_since:
        _unfocus_iv.append((_unfocus_since, now))
        del _unfocus_iv[:-500]
        _event("focus", detail=f"acquired dur_ms={max(0, now - _unfocus_since)}")
        _unfocus_since = 0
    if not _hs_unfocused():
        _forced_skip.discard("app_unfocused")


def _focus_overlap(on_ms: int, off_ms: int) -> bool:
    """[on, off] 与任一失焦区间（含还没结束的那段 [起点, now)）严格重叠（调用方持锁）。"""
    if not on_ms or off_ms <= on_ms:
        return False
    ivs = list(_unfocus_iv)
    if _unfocus_since:
        ivs.append((_unfocus_since, _now_ms()))
    return any(s < off_ms and e > on_ms for s, e in ivs)


def _note_headset_error() -> None:
    """实验中头显回报 error 非空：写 headset_error 事件（同一试次同一文本只写一次，调用方持锁）。
    视频解码失败 / 准备超时 / 下载失败的原因以前只在 _hs['error'] 里，会话数据只记 not_shown 没有原因。"""
    err = _hs["error"]
    run = _state.get("run")
    if not err or _state["mode"] != "sequence" or not run:
        return
    key = (run.get("index", 0), err)
    if key in _hs_err_seen:
        return
    if len(_hs_err_seen) > 2000:
        _hs_err_seen.clear()
    _hs_err_seen.add(key)
    _event("headset_error", detail=err[:200], stim=_cur_item["stimulus"] if _cur_item else None)


def _note_ack_pauses(it: dict, now_ms: int, onset_ms: int) -> None:
    """确认到达（调用方持锁）：等确认期间（受试者还没看到刺激）的暂停只把与曝光重叠的部分算作打断。

    onset 可能早于确认到达的时刻（头显首帧时刻 + 偏移），所以 [onset, 确认到达) 之间的暂停也算；
    确认在暂停中到达 → 记 interrupted，paused_ms 从 max(暂停开始, onset) 起算。
    整段暂停都在 onset 之前 → 曝光本身没被打断，照常按覆盖率判 ok / bad。
    """
    mono_now = time.monotonic()
    onset_mono = mono_now - max(0, now_ms - onset_ms) / 1000
    for s, e in it["_wait_pauses"]:
        ov = e - max(s, onset_mono)
        if ov > 0:
            it["interrupted"] = True
            it["paused_ms"] += int(ov * 1000)
    it["_wait_pauses"] = []
    if _state["paused"]:
        it["interrupted"] = True
        it["_pause_from"] = max(_pause_mono or mono_now, onset_mono)
    it["acked"] = True


def _check_late_ack() -> None:
    """迟到的确认（调用方持锁）：确认超时、或确认前被跳过 / 停止之后，头显才回报该试次刺激 playing / shown
    （受试者确实看到了，哪怕只有一瞬）→ 写 ack_late 事件，把该试次记为 exposed=1（onset 不改）。

    只在该试次的 stimulus.csv 还没写（quality 未定）时生效；头显离开刺激阶段后回报的 stimulus_id 为空，
    所以不会把之后的回报误算进来。
    """
    it = _cur_item
    if (it is None or _state["mode"] != "sequence" or it["quality"] or it["exposed"] or it["acked"]
            or not (it["ack_timed_out"] or it["stim_outcome"] in ("skip", "stop"))
            or _hs["stimulus_id"] != it["stimulus"]["id"] or _hs["state"] not in ("playing", "shown")):
        return
    it["exposed"] = True
    it["ack_late"] = True
    _event("ack_late", detail=f"{_hs['state']} after_{'timeout' if it['ack_timed_out'] else it['stim_outcome']}",
           stim=it["stimulus"])


def _note_headset_meta() -> None:
    """运行中把头显信息汇总进 meta.headset（instance_ids 累积，其余取最新的非空值）。"""
    h = _run_private.get("headset")
    if h is None or _state["mode"] != "sequence":
        return
    for k in ("app_version", "display_hz", "ft_src", "transport", "backend_url"):
        if _hs.get(k) not in (None, ""):
            h[k] = _hs[k]
    inst = _hs.get("instance_id")
    if inst and inst not in h["instance_ids"]:
        h["instance_ids"].append(inst)


# ── 手动模式 ────────────────────────────────────────────────────────
def _require_manual():
    if _state["mode"] == "sequence":
        raise RuntimeError("实验正在运行，请先停止")


def _enter_phase(phase: str, stimulus=None, duration=None, wait_ack=False) -> None:
    global _accum_s, _counting, _resume_t, _ack_wait_t, _stim_onset_ms, _ack_timed_out, _onset_src, _phase_mono
    _state["phase"] = phase
    _state["stimulus"] = stimulus
    _state["phase_duration_s"] = duration
    _state["phase_started_ms"] = _now_ms()
    _state["waiting_headset"] = wait_ack
    _state["cue"] = None
    _state["upcoming"] = None
    _accum_s = 0.0
    _resume_t = _phase_mono = time.monotonic()
    _ack_wait_t = _phase_mono
    _stim_onset_ms = 0 if wait_ack else _now_ms()
    _ack_timed_out = False
    _onset_src = "" if wait_ack else "server"
    _counting = not wait_ack and not _state["paused"]
    _bump()


def cmd_show(stim_id: str, subject_id: str = "") -> dict:
    stim = catalog.get_stimulus(stim_id)
    if not stim:
        raise ValueError(f"找不到刺激 {stim_id}")
    with _LOCK:
        _require_manual()
        _state["mode"] = "manual"
        _state["paused"] = False
        _state["seek"] = {"pos_s": 0.0, "ver": _state["seek"]["ver"] + 1}
        if subject_id:
            _state["manual_subject"] = subject_id
        _enter_phase("stimulus", stim, None)
    return state()


def cmd_blank() -> dict:
    with _LOCK:
        _require_manual()
        _state["mode"] = "manual"
        _state["paused"] = False
        _enter_phase("fixation", None, None)
    return state()


def cmd_rate() -> dict:
    with _LOCK:
        _require_manual()
        stim = _state["stimulus"]
        if not stim:
            raise RuntimeError("当前没有刺激可评分")
        _state["paused"] = True
        _enter_phase("rating", stim, None)
    return state()


def _close_stim_pause(it) -> None:
    """把刺激阶段（或表演 hold，it = _cur_posed）内这次暂停的时长记进 it 的 paused_ms。"""
    if it is not None and it.get("_pause_from"):
        it["paused_ms"] += int((time.monotonic() - it["_pause_from"]) * 1000)
        it["_pause_from"] = 0.0


def _set_paused(paused: bool, auto_reason: str = "", forced: bool = False) -> bool:
    """暂停 / 继续（调用方持锁）。auto_reason 非空 = 自动暂停。

    刺激呈现之后（已确认 onset）的暂停把当前试次记为 interrupted 并累计 paused_ms。
    等确认期间（头显还在加载，受试者还没看到）的暂停不算打断，也不算进确认超时；
    只记下这段暂停，确认到达时由 _note_ack_pauses 把与曝光重叠的部分（如有）补记为打断。
    表演 hold（phase=posed）里的暂停同样把当前 hold 记为 interrupted 并累计 paused_ms（_run_posed 据此补做）。
    继续时清空 auto_pause_reason，并重置掉线判断的起算点（给头显留出完整的阈值）。
    forced：操作员强制越过「继续」守卫（cmd_pause），resume 事件 detail 记 "<原因> forced"。
    """
    global _accum_s, _counting, _resume_t, _ack_wait_t, _pause_mono, _run_paused_s, _live_ref_ms
    if _state["paused"] == paused:
        return False
    now = time.monotonic()
    _state["paused"] = paused
    it = _cur_item
    in_stim = _state["mode"] == "sequence" and _state["phase"] == "stimulus" and it is not None
    in_posed = _state["mode"] == "sequence" and _state["phase"] == "posed" and _cur_posed is not None
    if paused:
        _accum_s = _elapsed()
        _counting = False
        _pause_mono = now
        if in_stim and not _state["waiting_headset"]:
            it["interrupted"] = True
            it["_pause_from"] = now
        if in_posed:
            _cur_posed["interrupted"] = True
            _cur_posed["_pause_from"] = now
        if auto_reason:
            _state["auto_pause_reason"] = auto_reason
            _event("auto_pause", detail=auto_reason)
        else:
            _event("pause")
    else:
        dur = (now - _pause_mono) if _pause_mono else 0.0
        _run_paused_s += dur
        if _state["waiting_headset"]:
            start = max(_pause_mono, _phase_mono) if _pause_mono else now   # 只算进入本阶段之后的部分
            _ack_wait_t += now - start          # 暂停的时间不算进确认超时
            if in_stim:
                it["_wait_pauses"].append((start, now))
        else:
            _resume_t = now
            _counting = True
        _pause_mono = 0.0
        _close_stim_pause(_cur_item)
        _close_stim_pause(_cur_posed)
        prev = _state["auto_pause_reason"]
        _state["auto_pause_reason"] = ""
        _live_ref_ms = _now_ms()
        if forced and prev in RESUME_REFUSE_MSG:
            _forced_skip.add(prev)      # 否则 0.5–2 s 后 _liveness_problem 又按同一状况暂停，强制继续形同虚设
        _event("resume", detail=f"{prev} forced".strip() if forced else prev)
    _bump()
    return True


def _resume_blocker() -> str:
    """「继续」守卫（调用方持锁）：自动暂停原因是 app_unfocused / user_absent，头显 3 s 内有回报且仍显示
    该状况 → 返回拒绝说明；否则空串。旧 App 不报焦点时 app_unfocused 不会出现。"""
    reason = _state["auto_pause_reason"]
    if not _state["paused"] or reason not in RESUME_REFUSE_MSG:
        return ""
    age = _hs_age_s()
    if age is None or age >= RESUME_FRESH_S:
        return ""
    still = _hs_unfocused() if reason == "app_unfocused" else _hs["user_present"] is False
    return RESUME_REFUSE_MSG[reason] if still else ""


def cmd_pause(paused: bool, force: bool = False) -> dict:
    """暂停 / 继续。继续时若 _resume_blocker 拒绝且没有 force → RuntimeError（app.py 转成 409）；
    force 越过守卫时 resume 事件记 "<原因> forced"。"""
    with _LOCK:
        if _state["mode"] == "idle":
            return state()
        forced = False
        if not paused:
            why = _resume_blocker()
            if why and not force:
                raise RuntimeError(why)
            forced = bool(why)
        _set_paused(paused, forced=forced)
    return state()


def cmd_seek(pos_s: float) -> dict:
    with _LOCK:
        _require_manual()
        _state["seek"] = {"pos_s": max(0.0, float(pos_s)), "ver": _state["seek"]["ver"] + 1}
        _bump()
    return state()


def cmd_stop() -> dict:
    if _state["mode"] == "sequence":
        _seq_stop.set()
        t = _seq_thread
        if t is not None:
            t.join(timeout=3)
    with _LOCK:
        _state["mode"] = "idle"
        _state["paused"] = False
        _state["auto_pause_reason"] = ""
        _enter_phase("idle", None, None)
    return state()


def _prefetch_stims(all_: bool, ids: list, items: list | None = None) -> list:
    """预缓存列表的当前内容。all_：当前流程要用到的全部刺激（items 不给时现解析；流程一个都解析不出时
    退回库里全部未剔除的）；否则按 ids 逐个重新查 catalog（拿当前的 url / sha）。"""
    if all_:
        stims = items if items is not None else protocol.resolve()["items"]
        if not stims:
            stims = [s for m in library.list_pairs() if m.get("qc") != "reject" for s in m["stimuli"]]
        return list(stims)
    return [s for s in (catalog.get_stimulus(i) for i in ids) if s]


def set_prefetch(ids) -> dict:
    """手动模式的预缓存列表；'all' = 当前流程要用到的全部刺激（流程有问题时退回库里全部未剔除的）。
    记下请求的是 'all' 还是哪些 id：之后开始前检查 / 开始时按当前流程与刺激库刷新（refresh_prefetch）。"""
    global _manual_prefetch, _prefetch_requested, _prefetch_all, _prefetch_ids
    all_ = ids == "all"
    id_list = [] if all_ else [str(i) for i in ids]
    stims = _prefetch_stims(all_, id_list)
    with _LOCK:
        _manual_prefetch = stims
        _prefetch_all, _prefetch_ids = all_, id_list
        _prefetch_requested = all_ or bool(id_list)
        _bump()
    return state()


def refresh_prefetch(items: list | None = None) -> bool:
    """把手动预缓存列表刷新成当前内容（preflight 与 start_sequence 在检查之前调）。

    set_prefetch 点击时的列表是快照：之后 ④ 换了图片 / 视频线、或 ③ 重新生成了刺激（sha 变了），
    头显会一直按旧列表下载。(id, sha) 集合与当前不同时替换并 _bump()，头显下一次轮询就按新列表下载。
    items：调用方已解析好的当前流程刺激（只在上次请求的是 'all' 时用）。实验运行中不刷新
    （那时预缓存列表取本场的播放列表）。返回是否换了。
    """
    global _manual_prefetch
    with _LOCK:
        if not _prefetch_requested or _state["mode"] == "sequence":
            return False
        all_, ids = _prefetch_all, list(_prefetch_ids)
    try:
        if all_:
            # 自动刷新不走「退回库里全部」：流程暂时一个都解析不出（④ 刚换到视频线但视频还没生成、
            # 或全部被门槛挡住）时保留现有列表，不能悄悄换成全库两条线的全部刺激。
            # 退回全库只在操作员显式点 set_prefetch('all') 时发生。
            stims = list(items if items is not None else protocol.resolve()["items"])
            if not stims:
                return False
        else:
            stims = _prefetch_stims(False, ids)
    except Exception:                       # noqa: BLE001 —— 刷新失败就保留旧列表，不能挡住开始前检查
        logger.exception("刷新预缓存列表失败")
        return False
    key = lambda lst: [(s["id"], s.get("sha") or "", s.get("url") or "") for s in lst]      # noqa: E731
    with _LOCK:
        if _state["mode"] == "sequence" or not _prefetch_requested or (_prefetch_all, _prefetch_ids) != (all_, ids):
            return False
        if key(stims) == key(_manual_prefetch):
            return False
        _manual_prefetch = stims
        _bump()
    return True


# ── 序列（一场实验）────────────────────────────────────────────────
def build_compare_playlist(cb_group: str, conds: list, qc_only: bool, seed: int) -> list:
    """图片线 vs 视频线的预评定播放列表（平衡分组）。

    A / B   同一受试者每对只看一种版本（避免同一场景看两遍带来的熟悉化）；每个条件内按 pair_id
            排序后交替分配图片 / 视频，A、B 起点相反，两组互补
    both    每对两种都看（有熟悉化混淆，只建议预览时用）
    image / video  只看一条线
    """
    pairs = [m for m in library.list_pairs() if m.get("status") in ("ok", "image_only")
             and m.get("qc") != "reject" and (not qc_only or m.get("qc") == "ok")
             and (not conds or m.get("condition") in conds)]
    chosen = []
    for cond in conditions.CONDITION_KEYS:
        cp = sorted([m for m in pairs if m["condition"] == cond], key=lambda m: m["pair_id"])
        for j, m in enumerate(cp):
            by_line = {s["line"]: s for s in m["stimuli"]}
            if cb_group in ("A", "B"):
                want = "image" if (j % 2 == 0) == (cb_group == "A") else "video"
                s = by_line.get(want) or by_line.get("image")
                if s:
                    chosen.append(s)
            elif cb_group == "both":
                chosen.extend(by_line.values())
            elif cb_group in by_line:
                chosen.append(by_line[cb_group])
    rng = random.Random(seed)
    for _ in range(300):
        rng.shuffle(chosen)
        if _order_ok(chosen):
            break
    return chosen


def _order_ok(items: list) -> bool:
    run = 1
    for a, b in zip(items, items[1:]):
        if a["pair_id"] == b["pair_id"]:
            return False
        run = run + 1 if a["condition"] == b["condition"] else 1
        if run > 2:
            return False
    return True


# ── 开始前检查（GET /api/stimlib/preflight 与 start_sequence 共用）──────
def _subject_dir_name(subject_id: str) -> str:
    """Capture 下已有同名（不分大小写）的受试者目录就沿用它的写法（NTFS 不分大小写，P01 / p01 本是同一个目录）。"""
    try:
        low = subject_id.lower()
        for d in config.CAPTURE_DIR.iterdir():
            if d.is_dir() and d.name.lower() == low:
                return d.name
    except OSError:
        pass
    return subject_id


def _subject_sessions(subject_id: str) -> list:
    """该受试者已有的会话（有 meta.json 的目录名，按名字排序）。"""
    if not subject_id or not is_safe_id(subject_id):
        return []
    d = config.CAPTURE_DIR / _subject_dir_name(subject_id)
    try:
        return sorted(p.parent.name for p in d.glob("*/meta.json"))
    except OSError:
        return []


def _norm_subject(sid: str) -> str:
    """受试者 ID 的归一键：小写、只留字母数字、数字去前导零（p1 / P01 / p-01 → p1）。
    与 DataSet/MyDataSet/capture_io.py 的 _norm_subject 是同一规则（后端不能 import DataSet 下的脚本），改一处同步另一处。"""
    s = re.sub(r"[^0-9a-z]", "", sid.lower())
    return re.sub(r"\d+", lambda m: str(int(m.group())), s)


def _near_subjects(subject_id: str) -> list:
    """Capture 下归一键相同、但名字不同（不分大小写比较）的受试者目录：p1 / p01 / P-01 很可能是同一人。"""
    key, low = _norm_subject(subject_id), subject_id.lower()
    if not key:
        return []
    try:
        return sorted(d.name for d in config.CAPTURE_DIR.iterdir()
                      if d.is_dir() and d.name.lower() != low and _norm_subject(d.name) == key)
    except OSError:
        return []


def _check(key: str, level: str, ok: bool, msg: str) -> dict:
    return {"key": key, "ok": bool(ok), "level": level, "msg": msg}


def _protocol_desc(p: dict | None, items: list, kind: str = "protocol") -> str:
    """开始前检查 protocol 项的说明：「视频线 · 20 个场景 · 每人随机」。"""
    if kind == "compare":
        return f"图片 / 视频对比预评定 · {len(items)} 个刺激"
    p = p or {}
    n_scene = sum(1 for s in items if s.get("scene_id"))
    extra = len(items) - n_scene
    line = {"video": "视频线", "image": "图片线"}.get(p.get("line") or "", p.get("line") or "?")
    order = "每人随机" if p.get("order") == "random" else "固定顺序"
    return f"{line} · {n_scene} 个场景" + (f" + {extra} 个附加刺激" if extra else "") + f" · {order}"


def _prox_state() -> dict | None:
    """tools/quest.ps1 prox off|on 写的 <ROOT>/QuestProScene/Logs/prox_state.json：
    {"state": "off"|"on", "serial": str, "ts_ms": int}。没有 / 读不出返回 None（PowerShell 5.1 可能带 BOM）。"""
    try:
        v = json.loads((config.ROOT / "QuestProScene" / "Logs" / "prox_state.json").read_text(encoding="utf-8-sig"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _fmt_local_ms(ms) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(int(ms) / 1000))
    except (TypeError, ValueError, OverflowError, OSError):
        return "时间未知"


def _preflight_checks(subject_id: str, playlist: list, problems: list, sessions: list,
                      subject_hidden: bool = False, proto_desc: str = "") -> list:
    """约定 2.3 的检查，顺序与 key 固定：online, app, ft_perm, ft_src, fea_hz, clock, user_present, cache,
    protocol, trials, subject_reuse, battery, et_perm，之后追加 app_focus, generator, prox（C3）。
    subject_hidden：未登录调用方，subject_reuse 不检查。proto_desc：protocol 项说明线 / 场景数 / 顺序。"""
    with _LOCK:
        hs = dict(_hs)
        cached_ids = list(_hs["cached_ids"])
        cached_keys = None if _hs["cached_keys"] is None else list(_hs["cached_keys"])
        recv = _fea_hz()
        requested = _prefetch_requested
        pref = set(_media_keys(_prefetch_list()))
    age = _hs_age_s()
    out = []

    online = age is not None and age < HEADSET_ONLINE_S
    if online:
        msg = f"头显在线（{age:.1f} s 前回报）"
    elif age is None:
        msg = "头显从未回报播放状态（采集 App 没在运行，或连不上后端）"
    else:
        msg = f"头显离线：最近一次回报在 {age:.0f} s 前"
    out.append(_check("online", "error", online, msg))

    inst = hs["instance_id"]
    out.append(_check("app", "error", bool(inst),
                      f"新版采集 App（版本 {hs['app_version'] or '?'}，实例 {inst}）" if inst
                      else "头显没有回报 instance_id：可能装的是旧版 App，请重新安装"))

    fp = hs["ft_perm"]
    out.append(_check("ft_perm", "error", fp is True,
                      "面部追踪权限已授予" if fp is True
                      else ("面部追踪权限未授予" if fp is False else "头显没有回报面部追踪权限")))

    src = hs["ft_src"]
    out.append(_check("ft_src", "error", src == "visual",
                      "面部数据来源：视觉" if src == "visual"
                      else (f"面部数据来源是「{src or '未知'}」：权限已授予但没有数据——检查头显系统设置"
                            "「动作追踪 → 面部追踪」是否打开，头显是否戴好"
                            if fp is True else
                            f"面部数据来源是「{src or '未知'}」，需要视觉追踪（检查权限、头显是否戴好）")))

    hz_hs = hs["fea_hz"]
    hz = recv if hz_hs is None else min(float(hz_hs), recv)
    out.append(_check("fea_hz", "error", hz >= MIN_FEA_HZ,
                      f"FEA 采样率：头显 {'-' if hz_hs is None else round(hz_hs, 1)} Hz，后端实收 {recv} Hz"
                      f"（要求 ≥ {MIN_FEA_HZ:.0f} Hz）"))

    clk = hs["clock_offset_ms"]
    out.append(_check("clock", "error", clk is not None,
                      f"时钟偏移已知（{clk} ms）" if clk is not None else "时钟偏移未知（头显还没成功对时）"))

    up = hs["user_present"]
    out.append(_check("user_present", "warn", up is True,
                      "头显戴在头上" if up is True
                      else ("头显没戴在头上" if up is False else "头显没有回报是否戴着")))

    media = _media_keys(playlist)
    missing = _missing_media(media, cached_keys, cached_ids)
    if not requested:
        out.append(_check("cache", "error", False, "还没有请求预缓存：请先点「预缓存」，等头显下载完"))
    else:
        msg = f"带媒体的刺激已缓存 {len(media) - len(missing)}/{len(media)}"
        if missing:
            if any(k not in pref for k in missing):
                msg = ("预缓存列表与当前流程不一致（换了图片/视频线或刺激已重新生成），请重新点「让头显预缓存」"
                       f"（{msg}）")
            else:
                msg += "，未缓存：" + "、".join(i for i, _ in missing[:5]) + ("…" if len(missing) > 5 else "")
                if hs.get("dl_id"):
                    prog = hs.get("dl_progress")
                    msg += f"；正在下载 {hs['dl_id']}" + (f" {prog * 100:.0f}%" if prog is not None and prog >= 0 else "")
            if hs.get("prefetch_error"):
                msg += f"；头显报错：{hs['prefetch_error'][:120]}"
            if cached_keys is None:
                msg += "（旧版 App 只按 id 核对，不认 sha）"
        out.append(_check("cache", "error", not missing, msg))

    desc = f"（{proto_desc}）" if proto_desc else ""
    out.append(_check("protocol", "error", not problems,
                      (f"流程可以运行：{proto_desc}" if proto_desc else "流程可以运行") if not problems
                      else f"流程有问题{desc}：" + "；".join(problems[:5])
                      + (f"（另有 {len(problems) - 5} 条）" if len(problems) > 5 else "")))

    n = protocol.n_rated_trials(playlist)
    out.append(_check("trials", "warn", n >= protocol.MIN_TRIALS,
                      f"计划 {n} 个需评分试次（建议 ≥ {protocol.MIN_TRIALS}）"))

    if not subject_id:
        out.append(_check("subject_reuse", "warn", True, "还没填受试者 ID"))
    elif subject_hidden:
        out.append(_check("subject_reuse", "warn", False, "未登录：没有检查该受试者 ID 是否已有会话（登录后可见）"))
    else:
        near = _near_subjects(subject_id)
        msg = (f"受试者 {subject_id} 还没有会话" if not sessions
               else f"受试者 {subject_id} 已有 {len(sessions)} 场会话（{sessions[-1]}…）：确认不是换了人还用旧 ID")
        if near:
            msg += f"；已有相近 ID {' / '.join(near[:5])}：确认是不是同一人"
        out.append(_check("subject_reuse", "warn", not sessions and not near, msg))

    bat, bst = hs["battery"], hs["battery_state"] or ""
    charging = bst in ("Charging", "Full")
    ok = charging or (bat is not None and bat >= 0.3)
    if bat is None or bat < 0:
        bmsg = f"电量未知（{bst or '未回报'}）"
    else:
        bmsg = f"电量 {bat * 100:.0f}%" + ("（充电中）" if charging else "") + ("" if ok else "，低于 30%，请先充电")
    out.append(_check("battery", "warn", ok, bmsg))

    ep = hs["et_perm"]
    out.append(_check("et_perm", "warn", ep is True,
                      "眼动追踪权限已授予" if ep is True
                      else ("眼动追踪权限未授予（注视列会为空）" if ep is False else "头显没有回报眼动追踪权限")))

    # ── C3 追加的三项 ──
    af, ap = hs["app_focus"], hs["app_paused"]
    out.append(_check("app_focus", "error", af is not False and ap is not True,
                      "App 在前台" if af is True and ap is not True
                      else ("头显 App 没有焦点（系统菜单或弹窗挡着）：请受试者按 Meta 键回到 App"
                            if af is False or ap is True else "旧版 App 未回报焦点")))

    out.append(_generator_check(playlist))

    ps = _prox_state()
    if ps and str(ps.get("state") or "").lower() == "off":
        out.append(_check("prox", "warn", False,
                          f"距离传感器已被 quest.ps1 prox off 停用（{_fmt_local_ms(ps.get('ts_ms'))}）："
                          "摘下头显不会触发 user_absent；正式采集前运行 quest.ps1 prox on（头显重启过则已自动恢复）"))
    elif ps:
        out.append(_check("prox", "warn", True, f"距离传感器正常（quest.ps1 prox on，{_fmt_local_ms(ps.get('ts_ms'))}）"))
    else:
        out.append(_check("prox", "warn", True, "距离传感器状态未记录（没用过 quest.ps1 prox off）"))
    return out


def _generator_check(playlist: list) -> dict:
    """generator 项：生成线程在跑 mode=video（会替换已选对的 still / video 与 sha）或正在处理本场要用的对
    → error；在跑别的（出新候选全景）→ warn（GPU 占满时后端可能变慢）。懒加载 generator，只读 status。"""
    try:
        from . import generator
        st = generator.status()
    except Exception:               # noqa: BLE001
        return _check("generator", "warn", False, "读不到刺激生成状态")
    if not st.get("running"):
        return _check("generator", "error", True, "没有刺激生成任务在运行")
    cur = str((st.get("current") or {}).get("pair_id") or "")
    pids = {s.get("pair_id") for s in playlist if s.get("pair_id")}
    try:                            # 正在生成的对已被流程检查排除出 playlist 时也要认出来：查各场景的选定对
        pids |= {s["selected"]["pair_id"] for s in scenes.list_scenes() if s.get("selected")}
    except Exception:               # noqa: BLE001
        pass
    prog = f"（{st.get('done', 0)}/{st.get('total', 0)}）"
    if st.get("mode") == "video" or (cur and cur in pids):
        return _check("generator", "error", False,
                      f"刺激生成正在运行{prog}，会替换本场要用的刺激文件：等生成结束或点停止")
    return _check("generator", "warn", False,
                  f"刺激生成正在运行{prog}（出新候选，不替换本场的刺激）：GPU 占满时后端可能变慢")


def preflight(subject_id: str = "", redact_subject: bool = False) -> dict:
    """GET /api/stimlib/preflight：按当前 ④ 实验流程做开始前检查（网页每 2 秒调一次）。

    redact_subject：开了登录、调用方没带会话 Cookie（tools/quest.ps1 status 没设 M1_PASSWORD 时）——
    不返回该受试者的已有会话（subject_sessions 为空），subject_reuse 项记为「未检查」。
    """
    subject_id = str(subject_id or "").strip()
    if subject_id and not is_safe_id(subject_id):
        raise ValueError("受试者 ID 只能用字母、数字、_、-")
    p = protocol.get()
    res = protocol.resolve(p)
    items = res["items"]
    refresh_prefetch(items)                 # 换了线 / 重新生成过：先把预缓存列表刷新成当前流程的 (id, sha)
    sessions = [] if redact_subject else _subject_sessions(subject_id)
    checks = _preflight_checks(subject_id, items, res["problems"], sessions, subject_hidden=redact_subject,
                               proto_desc=_protocol_desc(p, items))
    est = res.get("estimate") or protocol.estimate_range(p, items)
    return {"ok": not any(not c["ok"] and c["level"] == "error" for c in checks), "checks": checks,
            "subject_sessions": sessions, "planned_trials": protocol.n_rated_trials(items),
            "min_trials": protocol.MIN_TRIALS,
            "est_minutes": round(protocol.estimate_s(p, len(items), items) / 60, 1),
            "est_expected_minutes": round(est["expected_s"] / 60, 1),
            "est_upper_minutes": round(est["upper_s"] / 60, 1),
            "warnings": res.get("warnings", [])}


# ── 续跑：沿 resumed_from 链读前序会话 ──────────────────────────────
def _read_json(path):
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _read_csv(path) -> list:
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def _exposed_of(row: dict) -> bool:
    """stimulus.csv 一行算不算曝光：有 exposed 列看它；旧数据没有该列时 onset_src 不为 timeout 算曝光。"""
    v = row.get("exposed")
    if v not in (None, ""):
        return str(v).strip().lower() in ("1", "true")
    return (row.get("onset_src") or "") != "timeout"


# ── 表演段可用规则 ──────────────────────────────────────────────────
# 与 DataSet/MyDataSet/capture_io.py 的 posed_usable / 暂停区间提取是同一条规则（后端不能 import DataSet 下的脚本，
# 所以在这里复制了一份）：改任一处都要同步另一处，以及接口约定 4.2 节。
def _num(v, default=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _pause_intervals(events: list) -> list:
    """events.csv 的行 → [(暂停开始 ms, 继续 ms)]：pause / auto_pause 到其后第一个 resume；没有 resume 的到 +inf。
    已在暂停中再来的 pause 不另起一段，没有暂停时的 resume 忽略。先按 ts_ms 稳定排序再配对（手工合并 .pending.csv
    可能打乱行序；时钟回拨时 resume 排到 pause 之前 → 该暂停延续到 +inf，宁可多丢段）。"""
    rows = []
    for e in events:
        ev = e.get("event") or ""
        if ev in ("pause", "auto_pause", "resume"):
            t = _num(e.get("ts_ms"))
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
        out.append((start, math.inf))
    return out


def _posed_has_flags(row: dict) -> bool:
    """interrupted 或 paused_ms 至少一格非空 → 按标记判打断；都空（旧 5 列数据、崩溃截断的末行被 DictReader
    补成 None、空格子）→ 按 events.csv 暂停区间判（宁可多丢段）。"""
    return any(row.get(k) is not None and str(row.get(k)).strip() != "" for k in ("interrupted", "paused_ms"))


def _posed_usable(row: dict, meta: dict, pauses: list) -> tuple:
    """posed.csv 一行能不能当表演样本 → (ok, 原因 | None)，按顺序判：
      时长 < max(200 ms, posed_hold_s × 0.5)（onset / offset 缺失或非法按 0 ms） → posed_short
      有标记（_posed_has_flags）：interrupted ≠ 0 或 paused_ms > 0（无法解析按 0） → posed_interrupted
      没有标记（旧数据 / 截断行）：与任一暂停区间严格重叠（只碰到边界不算）     → posed_interrupted
      时长 > posed_hold_s × 1000 × 1.5 + 500（不知道 posed_hold_s 时不判）       → posed_long
    posed_hold_s 取该会话 meta.settings（非法 / ≤ 0 = 不知道）；pauses 来自 _pause_intervals(该会话 events.csv)。
    """
    hold = max(0.0, _num(((meta or {}).get("settings") or {}).get("posed_hold_s"), 0.0) or 0.0)
    on, off = _num(row.get("onset_ms")), _num(row.get("offset_ms"))
    dur = (off - on) if on is not None and off is not None else 0.0
    if dur < max(POSED_MIN_MS, POSED_MIN_FRAC * hold * 1000):
        return False, "posed_short"
    if _posed_has_flags(row):
        if (_num(row.get("interrupted"), 0.0) or 0.0) != 0 or (_num(row.get("paused_ms"), 0.0) or 0.0) > 0:
            return False, "posed_interrupted"
    elif any(s < off and e > on for s, e in pauses):
        return False, "posed_interrupted"
    if hold > 0 and dur > hold * 1000 * POSED_LONG_FRAC + POSED_LONG_PAD_MS:
        return False, "posed_long"
    return True, None


def _judge_posed(d, meta: dict, events: list | None = None) -> list:
    """读会话目录 d 的 posed.csv，逐行判可用 → [(row, ok, 原因)]。
    只有没有标记的行（旧数据 / 截断行）才用到暂停区间：events 不给时那时再读 events.csv。"""
    rows = _read_csv(d / "posed.csv")
    pauses: list = []
    if not all(_posed_has_flags(r) for r in rows):
        pauses = _pause_intervals(events if events is not None else _read_csv(d / "events.csv"))
    return [(r, *_posed_usable(r, meta, pauses)) for r in rows]


def _chain_history(subject_id: str, session_id: str) -> dict:
    """沿 resumed_from 链读取 session_id 及其全部前序会话。

    返回 {metas, missing, rated_ok, ok, exposures, posed}：
      rated_ok   已评分且 quality 为 ok 的刺激（已完成）
      ok         quality 为 ok 的刺激（rating=none 的刺激据此算完成）
      exposures  各刺激的曝光次数（stimulus.csv 的 exposed 列求和）
      posed      {表演类别: 可用段数}（posed.csv，按 _posed_usable 判；被暂停打断 / 太短 / 太长的段不算）
    """
    metas, dirs, missing = [], [], []
    sid, seen = session_id, set()
    while sid and sid not in seen and len(metas) < 50:
        seen.add(sid)
        d = config.CAPTURE_DIR / subject_id / sid
        m = _read_json(d / "meta.json") if is_safe_id(sid) else None
        if m is None:
            if not metas:
                raise ValueError(f"找不到会话 {subject_id}/{sid}")
            missing.append(sid)
            logger.warning("续跑链中的会话 %s/%s 找不到，曝光次数可能少算", subject_id, sid)
            break
        metas.append(m)
        dirs.append(d)
        sid = str(m.get("resumed_from") or "")
    rated_ok, ok = set(), set()
    exposures, posed = collections.Counter(), collections.Counter()
    for d, m in zip(dirs, metas):
        rated = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in _read_csv(d / "selfreport.csv")}
        for r in _read_csv(d / "stimulus.csv"):
            img = r.get("image_id") or ""
            if not img:
                continue
            if _exposed_of(r):
                exposures[img] += 1
            if r.get("quality") == "ok":
                ok.add(img)
                if (str(r.get("trial") or ""), img) in rated:
                    rated_ok.add(img)
        for it in m.get("playlist") or []:
            if it.get("status") == "rated" and it.get("quality") == "ok" and it.get("stimulus_id"):
                rated_ok.add(it["stimulus_id"])
                ok.add(it["stimulus_id"])
        for r, usable, _why in _judge_posed(d, m):
            if usable:
                posed[r.get("emotion") or ""] += 1
    return {"metas": metas, "missing": missing, "rated_ok": rated_ok, "ok": ok,
            "exposures": exposures, "posed": posed}


def _resume_plan(subject_id: str, resume: str, seed: int) -> dict:
    """续跑一场 protocol 会话：刺激集合取原会话 meta.protocol 的设置，按当前 catalog 重新解析。

    顺序沿用链首（最初那场）的 meta.playlist；已完成（已评分且 ok）的刺激去掉；
    attempt = 链上该刺激的曝光次数 + 1；前序会话没有全 7 类可用表演（_posed_usable）时保留 posed_reps。
    """
    if not is_safe_id(resume):
        raise ValueError(f"找不到会话 {subject_id}/{resume}")
    hist = _chain_history(subject_id, resume)
    first = hist["metas"][0]
    if (first.get("kind") or "protocol") != "protocol":
        raise ValueError("只能续跑正式实验（protocol）会话")
    snap = first.get("protocol")
    if not isinstance(snap, dict):
        raise ValueError(f"会话 {resume} 没有流程快照，无法续跑")
    p = {**protocol.DEFAULTS, **snap}
    if seed < 0:
        try:
            seed = int(first.get("seed") or 0)
        except (TypeError, ValueError):
            seed = 0

    entries, seen = [], set()
    for m in reversed(hist["metas"]):                      # 链首（最初那场）的顺序优先
        for e in m.get("playlist") or []:
            sid = str(e.get("stimulus_id") or "")
            if sid and sid not in seen:
                seen.add(sid)
                entries.append(e)
    if not entries:                                        # 极旧的 meta 没有 playlist：按快照重新展开
        entries = [{"stimulus_id": s["id"], "scene_id": s.get("scene_id", ""), "scene_name": s.get("scene_name", ""),
                    "condition": s.get("condition", "")} for s in protocol.playlist(p, seed)]

    scene_no = {s["id"]: s.get("no") for s in scenes.list_scenes()}
    stims, missing, problems = [], [], []
    for e in entries:
        sid = str(e["stimulus_id"])
        s = catalog.get_stimulus(sid, seed)
        if not s:
            missing.append(sid)
            continue
        if ":" not in sid:
            problems += catalog.problems_of(catalog.get(sid), sid)
        s = dict(s)
        if e.get("scene_id"):
            s.update({"scene_id": e["scene_id"], "scene_name": e.get("scene_name") or s.get("scene_name", ""),
                      "scene_no": scene_no.get(e["scene_id"])})
        if e.get("condition"):
            s["condition"] = e["condition"]
        stims.append(s)
    if missing:
        raise ValueError("续跑所需的刺激在当前刺激库里找不到：" + "、".join(missing))

    done = set(hist["rated_ok"]) | {s["id"] for s in stims
                                    if (s.get("rating") or "full") == "none" and s["id"] in hist["ok"]}
    playlist = [s for s in stims if s["id"] not in done]
    if not playlist:
        raise ValueError(f"会话 {resume} 的试次都已完成")
    # 刺激版本：原会话 meta.playlist 记了当时的 sha；之后重新生成过（文件已变）→ 续跑会给受试者看不同版本
    old_sha = {str(e.get("stimulus_id") or ""): str(e.get("sha") or "") for e in entries}
    gen_pid = protocol.generating_pair_id()
    for s in playlist:
        was, now_sha = old_sha.get(s["id"], ""), s.get("sha") or ""
        if was and now_sha and was != now_sha:
            problems.append(f"续跑：刺激 {s['id']} 在原会话之后重新生成过（文件已变），续跑会给受试者看不同版本")
        if ":" in s["id"] and s.get("pair_id"):          # 图片库刺激：与新流程同一套质检 / 视频线门槛
            label = f"场景{s['scene_no']}「{s.get('scene_name', '')}」" if s.get("scene_no") else f"刺激 {s['id']}"
            problems += protocol.pair_gate(s["pair_id"], s.get("line") or "", label, s,
                                           float(p.get("stimulus_s") or 0), gen_pid)["problems"]
    settings = {k: p.get(k, v) for k, v in SEQ_DEFAULTS.items()}
    settings["rest_s"] = min(float(settings["rest_s"]), 30.0)
    if all(hist["posed"].get(e, 0) >= 1 for e in protocol.POSED_ORDER):
        settings["posed_reps"] = 0                         # 前序会话已有完整表演集（每类至少 1 段可用的）
    return {"protocol": snap, "settings": settings, "playlist": playlist, "seed": seed, "problems": problems,
            "exposures": hist["exposures"], "chain": [m.get("session_id", "") for m in hist["metas"]],
            "chain_missing": hist["missing"]}


def _backend_rev() -> str:
    """git rev-parse --short HEAD（缓存；失败为空串）。"""
    global _BACKEND_REV
    if _BACKEND_REV is None:
        try:
            r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(config.ROOT), capture_output=True,
                               text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _BACKEND_REV = r.stdout.strip() if r.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            _BACKEND_REV = ""
    return _BACKEND_REV


def _new_session_id(subject_id: str) -> str:
    base = "stim_" + time.strftime("%Y%m%d_%H%M%S")
    sid, n = base, 2
    while (config.CAPTURE_DIR / subject_id / sid).exists():
        sid = f"{base}_{n}"
        n += 1
    return sid


def _busy() -> str:
    if _state["mode"] == "sequence":
        return "已有实验在运行"
    if _seq_thread is not None and _seq_thread.is_alive():
        return "上一场还在收尾，请过几秒再开始"
    return ""


def start_sequence(body: dict) -> dict:
    """开始一场实验。kind=protocol（默认，按 ④ 实验流程）或 compare（图片 vs 视频预评定）。

    body：subject_id, kind, seed, consent_tier2, resume_session, force, pilot, subject_info,
    （compare：cb_group, conditions, qc_only 与各阶段时长）。
    开始前检查有 error 级不通过且 force 不为 true 时返回 400「开始前检查未通过：…」。
    """
    global _items, _seq_thread, _run_gen, _exposures, _requeues, _run_private, _run_t0, _run_paused_s
    global _pause_mono, _live_ref_ms, _cur_item, _cur_posed, _absent_since, _unfocus_since, _unfocus_iv
    raw = str(body.get("subject_id") or "").strip()
    if not is_safe_id(raw):
        raise ValueError("请填写受试者 ID（只能用字母、数字、_、-）")
    subject_id = _subject_dir_name(raw)
    kind = str(body.get("kind") or "protocol")
    try:
        seed = int(body.get("seed", -1))
    except (TypeError, ValueError):
        raise ValueError("seed 必须是整数")
    force = bool(body.get("force"))
    pilot = bool(body.get("pilot"))
    subject_info = body.get("subject_info") or {}
    if not isinstance(subject_info, dict):
        raise ValueError("subject_info 必须是对象")
    if len(json.dumps(subject_info, ensure_ascii=False)) > 20000:
        raise ValueError("subject_info 太大")
    with _LOCK:
        if _busy():
            raise RuntimeError(_busy())

    exposures = collections.Counter()
    problems: list = []
    extra: dict = {}
    desc = ""
    if kind == "protocol":
        resume = str(body.get("resume_session") or "").strip()
        if resume:                      # 接着上一场没做完的试次跑（崩溃 / 中途停止后不必从头来）
            r = _resume_plan(subject_id, resume, seed)
            seed, settings, playlist = r["seed"], r["settings"], r["playlist"]
            problems, exposures = r["problems"], r["exposures"]
            extra.update(protocol=r["protocol"], resumed_from=resume, resume_chain=r["chain"])
            if r["chain_missing"]:
                extra["resume_chain_missing"] = r["chain_missing"]
            desc = "续跑 " + _protocol_desc(r["protocol"], playlist)
            refresh_prefetch()
        else:
            if seed < 0:
                seed = random.randint(0, 2 ** 31 - 1)
            p = protocol.get()
            res = protocol.resolve(p, seed)
            problems = res["problems"]
            playlist = protocol.playlist(p, seed)
            settings = {k: p.get(k, v) for k, v in SEQ_DEFAULTS.items()}
            extra["protocol"] = p
            desc = _protocol_desc(p, playlist)
            refresh_prefetch(res["items"])
        tier2 = sorted({x["id"] for x in playlist if int(x.get("ethics_tier") or 0) >= 2})
        if tier2 and not body.get("consent_tier2"):
            raise ValueError("流程含伦理等级 2 的刺激（惊吓 / 欺骗类：" + "、".join(tier2)
                             + "），需确认受试者已签署单独知情同意（consent_tier2）")
        extra["consent_tier2"] = bool(body.get("consent_tier2"))
        cb_group = ""
    elif kind == "compare":
        if seed < 0:
            seed = random.randint(0, 2 ** 31 - 1)
        cb_group = str(body.get("cb_group") or "A")
        if cb_group not in ("A", "B", "both", "image", "video"):
            raise ValueError("cb_group 只能是 A / B / both / image / video")
        settings = dict(SEQ_DEFAULTS)
        for k in ("fixation_s", "stimulus_s", "rating_timeout_s", "recovery_s", "ack_timeout_s", "rest_s"):
            if k in body:
                settings[k] = max(0.0, float(body[k]))
        playlist = build_compare_playlist(cb_group, body.get("conditions") or [], bool(body.get("qc_only")), seed)
        desc = _protocol_desc(None, playlist, kind="compare")
        refresh_prefetch()
    else:
        raise ValueError("kind 只能是 protocol / compare")
    if not playlist:
        raise ValueError("没有可播放的刺激")

    sessions = _subject_sessions(subject_id)
    checks = _preflight_checks(subject_id, playlist, problems, sessions, proto_desc=desc)
    failed = [c for c in checks if not c["ok"]]
    failed_err = [c for c in failed if c["level"] == "error"]
    if failed_err and not force:
        raise ValueError("开始前检查未通过：" + "；".join(c["msg"] for c in failed_err))
    est = protocol.estimate_s(settings, len(playlist), playlist)
    est_range = protocol.estimate_range(settings, playlist)
    rev = _backend_rev()

    with _LOCK:
        if _busy():
            raise RuntimeError(_busy())
        session_id = _new_session_id(subject_id)
        _open_session(subject_id, session_id)
        _run_gen += 1
        gen = _run_gen
        _exposures = collections.Counter(exposures)
        _requeues = collections.Counter()
        _items = [_new_item(i + 1, s, _exposures[s["id"]] + 1) for i, s in enumerate(playlist)]
        _state["mode"] = "sequence"
        _state["paused"] = False
        _state["auto_pause_reason"] = ""
        _state["write_warning"] = ""
        _state["rating_opts"] = {"require_label7": bool(settings["require_label7"]),
                                 "ask_intensity": bool(settings["ask_intensity"])}
        _state["run"] = {"run_id": session_id, "session_id": session_id, "subject_id": subject_id,
                         "kind": kind, "cb_group": cb_group, "seed": seed, "settings": settings,
                         "index": 0, "total": len(_items), "started_ms": _now_ms(), "pilot": pilot,
                         "est_total_s": round(est, 1), "est_expected_s": est_range["expected_s"],
                         "est_upper_s": est_range["upper_s"], "elapsed_s": 0.0, **extra}
        _run_private = {
            "subject_info": subject_info, "forced_checks": failed_err if force else [],
            "preflight_failed": failed, "backend_rev": rev, "lang": stimulus_control.get_control()["lang"],
            "headset": {"app_version": _hs["app_version"], "instance_ids": [_hs["instance_id"]] if _hs["instance_id"] else [],
                        "display_hz": _hs["display_hz"], "ft_src": _hs["ft_src"], "transport": _hs["transport"],
                        "backend_url": _hs["backend_url"]},
        }
        _run_t0 = time.monotonic()
        _run_paused_s = 0.0
        _pause_mono = 0.0
        _live_ref_ms = _now_ms()
        _cur_item = None
        _cur_posed = None
        _unfocus_since = 0              # 开始前就失焦的话，下一次回报会重新记 focus 事件（在本场里）
        _unfocus_iv = []
        _forced_skip.clear()
        _hs_err_seen.clear()
        _seq_stop.clear()
        _seq_skip.clear()
        _write_meta(status="running")
        if force and failed_err:
            _event("forced_start", detail=",".join(c["key"] for c in failed_err))
        if _hs_unfocused():             # 强制开始时头显仍失焦：按最后一次回报，从现在起算（回报停了也照样判）
            _unfocus_since = _now_ms()
            _event("focus", detail=f"{'paused' if _hs['app_paused'] is True else 'lost'} since_ms={_unfocus_since}")
        _seq_thread = threading.Thread(target=_seq_loop, args=(gen,), name="stimlib-seq", daemon=True)
        _seq_thread.start()
    return state()


def _new_item(trial: int, stim: dict, attempt: int) -> dict:
    return {"trial": trial, "stimulus": stim, "status": "pending", "rating": None, "rating_src": "",
            "attempt": attempt, "fea_cov": None, "quality": "", "onset_ms": 0, "offset_ms": 0, "acked": False,
            "onset_src": "", "exposed": False, "ack_timed_out": False, "ack_late": False, "interrupted": False,
            "paused_ms": 0, "_pause_from": 0.0, "_wait_pauses": [], "stim_outcome": "", "stall_n": 0}


def seq_skip() -> dict:
    """跳过当前试次剩下的阶段（记 skip 事件），直接进下一个试次。"""
    with _LOCK:
        if _state["mode"] != "sequence":
            raise RuntimeError("没有在运行的实验")
        idx = _state["run"]["index"]
        if 0 < idx <= len(_items) and _items[idx - 1]["status"] == "running":
            _items[idx - 1]["status"] = "skipped"
        _event("skip")
        _seq_skip.set()
    return state()


def run_items() -> list:
    with _LOCK:
        return [{"trial": it["trial"], "stimulus_id": it["stimulus"]["id"], "line": it["stimulus"]["line"],
                 "condition": it["stimulus"]["condition"], "scene_id": it["stimulus"].get("scene_id", ""),
                 "scene_name": it["stimulus"].get("scene_name", ""), "scene_no": it["stimulus"].get("scene_no"),
                 "status": it["status"], "rating": it["rating"], "rating_src": it["rating_src"],
                 "attempt": it["attempt"], "fea_cov": it["fea_cov"], "quality": it["quality"],
                 "kind": it["stimulus"].get("kind", ""), "trial_class": it["stimulus"].get("trial_class", "immersive"),
                 "onset_src": it["onset_src"], "exposed": int(bool(it["exposed"])),
                 "interrupted": int(bool(it["interrupted"])), "paused_ms": it["paused_ms"]}
                for it in _items]


def _is_current(gen: int) -> bool:
    return gen == _run_gen and _state.get("run") is not None


def _seq_loop(gen: int) -> None:
    global _cur_item, _cur_posed, _pause_mono
    status = "error"
    try:
        st = _state["run"]["settings"]
        if st.get("rest_s", 0) > 0 and not _seq_stop.is_set():
            _phase("rest", None, st["rest_s"])          # 整场一次的静息基线
            if _wait_phase() == "stop":
                _seq_stop.set()
        _seq_skip.clear()
        if int(st.get("posed_reps", 0)) > 0 and not _seq_stop.is_set():
            _run_posed(st)
        i = 0
        since_break = 0
        while i < len(_items) and not _seq_stop.is_set() and _is_current(gen):
            it = _items[i]
            i += 1
            if st.get("break_every") and since_break >= int(st["break_every"]):
                since_break = 0
                if _run_break(st) == "stop":
                    break
            since_break += 1
            _seq_skip.clear()
            with _LOCK:
                _state["run"]["index"] = i
                it["status"] = "running"
                _cur_item = it
            outcome = _run_trial(it, st)
            _judge_trial(it, st)
            with _LOCK:
                if not _is_current(gen):
                    break
                if it["exposed"]:
                    _exposures[it["stimulus"]["id"]] += 1
                _maybe_requeue(it, st, outcome)
                _cur_item = None
                _write_meta(status="running")
            if outcome == "stop":
                break
        status = "stopped" if _seq_stop.is_set() else "done"
    except Exception:          # noqa: BLE001 —— 线程里的异常必须收尾，否则状态卡在 sequence
        logger.exception("stimlib sequence crashed")
        status = "error"
    finally:
        with _LOCK:
            _cur_item = None
            if _is_current(gen):
                _cur_posed = None
                try:
                    _event({"done": "done", "stopped": "stopped"}.get(status, "error"))
                except Exception:      # noqa: BLE001
                    logger.exception("写结束事件失败")
                run = _state["run"]
                run["elapsed_s"] = round(_run_elapsed(), 1)
                run["ended_ms"] = _now_ms()
                _pause_mono = 0.0
                _state["paused"] = False
                _state["auto_pause_reason"] = ""
                _enter_phase("done" if status == "done" else "idle", None, None)
                try:
                    _write_meta(status=status)
                except Exception:      # noqa: BLE001
                    logger.exception("写 meta 失败")
                _close_session()
                _state["mode"] = "idle"
                _seq_skip.clear()
                _bump()


def _run_break(st: dict) -> str:
    """中途休息 break_s（「跳过」= 提前结束）→ 返回 done / skip / stop。

    休息期间不判掉线（_wait_phase）：受试者可以摘下头显，App 被系统挂起也不会把休息计时冻住。
    休息结束时检查一次（_liveness_problem）：不通过就自动暂停，阶段仍是 break（开放时长，头显继续显示休息画面），
    等操作员「继续」之后才进下一个注视；通过则重置掉线判断的起算点（给头显留出完整阈值）。
    rest_after_break_s > 0 时再做一段静息（phase=rest，事件 detail=after_break）：重新戴上后面部追踪的基线会变。
    """
    global _live_ref_ms
    _seq_skip.clear()
    _phase("break", None, st["break_s"])
    if _wait_phase() == "stop":
        return "stop"
    with _LOCK:
        if _state["mode"] != "sequence":
            return "stop"
        if not _state["paused"]:
            reason = _liveness_problem(_now_ms())
            if reason:
                _set_paused(True, auto_reason=reason)
            else:
                _live_ref_ms = _now_ms()
        hold = _state["paused"]
        if hold:
            _state["phase_duration_s"] = None
            _event("phase", detail="break_hold")
            _bump()
    if hold:
        _seq_skip.clear()
        if _wait_phase(until_resumed=True) == "stop":
            return "stop"
    rab = float(st.get("rest_after_break_s") or 0)
    if rab > 0 and not _seq_stop.is_set():
        _seq_skip.clear()
        with _LOCK:
            _enter_phase("rest", None, rab)
            _event("phase", detail="after_break")
        if _wait_phase() == "stop":
            return "stop"
    return "done"


def _maybe_requeue(it: dict, st: dict, outcome: str) -> None:
    """按约定 2.5 重排（调用方持锁）：
    not_shown（受试者没看到）→ 原样补到队尾，attempt 不变；
    bad / interrupted（以及确认迟到的 not_shown）→ attempt < max_attempts 且 ethics_tier 为 0 时重看，
        attempt = 已曝光次数 + 1；
    skipped → 永不重排；每个刺激在一场里最多重排 MAX_REQUEUES 次；stop 时不重排。
    """
    q = it["quality"]
    if outcome == "stop" or not st.get("requeue_bad") or q not in ("not_shown", "bad", "interrupted"):
        return
    stim = it["stimulus"]
    sid = stim["id"]
    if _requeues[sid] >= MAX_REQUEUES:
        _event("requeue_limit", detail=f"trial {it['trial']} {sid}")
        return
    if not it["exposed"]:
        attempt = it["attempt"]
    else:
        if it["attempt"] >= int(st.get("max_attempts", 1)) or int(stim.get("ethics_tier") or 0) != 0:
            return
        attempt = _exposures[sid] + 1
    _requeues[sid] += 1
    _items.append(_new_item(len(_items) + 1, stim, attempt))
    _state["run"]["total"] = len(_items)
    _event("requeue", detail=f"trial {it['trial']} -> {len(_items)} ({q}, attempt {attempt})")


def _run_trial(it: dict, st: dict) -> str:
    """一个试次：注视 → 刺激（等头显确认）→ 自评 → 恢复。返回 done / skip / stop。

    各阶段时长按刺激 trial_class 的模板（trialtypes.plan，注视随机时长按 运行种子+试次 确定）；
    rating=none 时跳过自评阶段。
    """
    plan = trialtypes.plan(it["stimulus"], st, _state["run"]["seed"], it["trial"])
    for name in ("fixation", "stimulus", "rating", "recovery"):
        if name == "rating" and plan["rating"] == "none":
            continue
        stim = it["stimulus"] if name in ("stimulus", "rating") else None
        dur = {"fixation": plan["fixation_s"], "stimulus": plan["stimulus_s"],
               "rating": plan["rating_timeout_s"], "recovery": plan["recovery_s"]}[name]
        if name == "recovery":
            with _LOCK:
                if it["status"] == "running":
                    it["status"] = "rated" if it["rating"] else "no_rating"
            thr = int(st.get("long_recovery_arousal") or 0)
            if thr and it["rating"] and it["rating"]["arousal"] >= thr:
                dur = max(dur, float(st["recovery_long_s"]))
        _phase(name, stim, dur, wait_ack=(name == "stimulus"))
        if name == "fixation":
            with _LOCK:
                _state["upcoming"] = it["stimulus"]
                _bump()
        # 暂停中进入刺激阶段：此时还在等确认（受试者没看到），由 _set_paused / _note_ack_pauses 按是否与曝光重叠判打断
        outcome = _wait_phase(rating=(name == "rating"))
        with _LOCK:
            if name == "stimulus":
                it["offset_ms"] = _now_ms()
                acked = bool(_stim_onset_ms) and not _ack_timed_out
                it["onset_ms"] = _stim_onset_ms or it["offset_ms"]
                it["acked"] = acked
                it["ack_timed_out"] = it["ack_timed_out"] or _ack_timed_out
                it["onset_src"] = "timeout" if _ack_timed_out else ((_onset_src or "server") if acked else "none")
                it["exposed"] = acked or it["ack_late"]
                it["stim_outcome"] = outcome
                _close_stim_pause(it)
            if outcome != "done" and name in ("stimulus", "rating") and _state["mode"] == "sequence":
                # 跳过 / 停止：马上撤下刺激 / 评分面板（头显下一次轮询就停掉画面和声音），
                # 不能让 _judge_trial 等迟到 FEA 的那 2 秒里受试者还看着被跳过的刺激。
                # 进入不计时的恢复阶段（灰屏 + 注视点），phase 事件标出刺激段在此结束；
                # 这之后头显才回报的 playing / shown 由 _check_late_ack 记为 ack_late + exposed=1。
                _enter_phase("recovery", None, None)
                _event("phase", detail=f"after_{outcome}")
        if outcome != "done":
            return outcome
    return "done"


def _judge_trial(it: dict, st: dict) -> None:
    """刺激期间的 FEA 覆盖率 + 曝光 / 跳过 / 暂停 → quality，写 stimulus.csv。

    not_shown  确认超时，或确认前被跳过 / 停止（之后才到的确认记 exposed=1，quality 仍是 not_shown）
    skipped    呈现后在刺激阶段被操作员跳过，或被「停止」截断（呈现不完整，不能记 ok：
               否则 rating=none 的刺激续跑时会被当成已完成、QC 的 n_ok 也虚高；停止本来就不重排）
    interrupted 刺激阶段内、与曝光 [onset, offset] 重叠的暂停（含自动暂停）；
               只发生在等确认期间、确认前就已继续的暂停不算（受试者那时还没看到刺激）；
               或与 [onset, offset] 重叠的 App 失焦区间（focus 事件；不到 0.5 s 没触发自动暂停的也算：
               受试者在系统菜单里时覆盖率仍可能 ≥ 0.8，不能记成 ok）
    bad        已呈现但覆盖率 < min_fea_coverage
    头显每秒才批量上传一次，所以等刺激结束后至少 2 秒再数（跳过 / 停止时刺激已在 _run_trial 里撤下）。
    quality 与 stimulus.csv 在同一把锁里定下，之后 _check_late_ack 不再改该试次。
    该试次期间头显报的 evt:video_stall 次数记进 stall_n（meta.playlist），>0 时写 video_stalls 事件；不改 quality。
    """
    if not it["onset_ms"]:
        return                              # 刺激阶段之前就被跳过 / 停止
    wait = it["offset_ms"] + 2000 - _now_ms()
    if wait > 0:
        time.sleep(wait / 1000)
    with _LOCK:
        if it["acked"] and _focus_overlap(it["onset_ms"], it["offset_ms"]):
            it["interrupted"] = True
        if it.get("stall_n"):
            _event("video_stalls", detail=f"trial {it['trial']} n={it['stall_n']}", stim=it["stimulus"])
        it["fea_cov"] = _coverage(it["onset_ms"], it["offset_ms"])
        if it["ack_timed_out"] or not it["acked"]:
            q = "not_shown"                 # 迟到确认（ack_late）仍记 not_shown，但 exposed=1
        elif it["stim_outcome"] in ("skip", "stop"):
            q = "skipped"
        elif it["interrupted"]:
            q = "interrupted"
        elif it["fea_cov"] < float(st.get("min_fea_coverage", 0)):
            q = "bad"
        else:
            q = "ok"
        it["quality"] = q
        _log_stimulus(it)


def _coverage(on_ms: int, off_ms: int) -> float:
    """[on, off] 按 100 ms 分箱，至少有一帧（ft_src ≠ 2）的箱数 ÷ 总箱数（不依赖声明的采样率）。"""
    if off_ms <= on_ms:
        return 0.0
    n_bins = max(1, math.ceil((off_ms - on_ms) / COVERAGE_BIN_MS))
    lo, hi = bisect.bisect_left(_fea_ts, on_ms), bisect.bisect_right(_fea_ts, off_ms)
    bins = {min(n_bins - 1, (t - on_ms) // COVERAGE_BIN_MS) for t in _fea_ts[lo:hi]}
    return round(len(bins) / n_bins, 3)


def _run_posed(st: dict) -> None:
    """表演校准：提示「请做出 X 的表情」保持 posed_hold_s，再放松 posed_relax_s。

    标签就是提示的类别，和 FEA 不同源；用于个人归一化，以及「表演 → 自发」迁移分析。
    每段的覆盖率等到 off + 2 s（头显每秒才上传一批）再算、再写 posed.csv。

    hold 里发生过暂停（手动或自动，含暂停中被跳过进来的 hold）→ 该段 interrupted=1，paused_ms = 段内暂停时长
    （与刺激试次同一套记账：_set_paused 记 _cur_posed）；被跳过 / 停止截断的 hold 也记 interrupted=1。
    补做（每轮每类最多补一次，补到本轮末尾，写 posed_retry 事件，detail = 类别；补做的那段是正常的 hold）：
      - 被暂停打断的 hold（停止除外；暂停后又被跳过也算）：hold 一结束就补排；
      - 正常做完、没暂停但覆盖率 < min_fea_coverage 的 hold：写 posed.csv 时（off + 2 s 之后）补排。
        受试者 hold 中途按 Meta 键时，FEA 停传要 4 s 才判 fea_stalled，自动暂停常落在 hold 结束之后
        （relax 也判 fea_stalled，见 FEA_STALL_PHASES），这一段只有覆盖率能看出来。
    单纯被跳过（没暂停）的不补；停止照旧立刻结束表演校准。
    """
    global _cur_posed
    cues = protocol.posed_cues(st, _state["run"]["seed"])
    pending: list = []                              # [(on, off, cue, interrupted, paused_ms, outcome)] 还没写的段
    retried: set = set()                            # 已补排过的 (rep, emotion)
    min_cov = float(st.get("min_fea_coverage", 0) or 0)
    k = 0                                           # 下一段在 cues 里的下标

    def requeue(c: dict) -> None:
        """把 c 的类别补到本轮（含已补排的）最后一段之后（调用方持锁）。"""
        key = (c["rep"], c["emotion"])
        if key in retried or _seq_stop.is_set():
            return
        retried.add(key)
        end = k
        while end < len(cues) and cues[end]["rep"] == c["rep"]:
            end += 1
        cues.insert(end, {**c, "retry": True})
        _event("posed_retry", detail=c["emotion"])

    def flush(wait_all: bool, allow_retry: bool = True) -> None:
        if wait_all and pending:
            wait = pending[-1][1] + 2000 - _now_ms()
            if wait > 0:
                time.sleep(wait / 1000)
        with _LOCK:
            while pending and (wait_all or pending[0][1] + 2000 <= _now_ms()):
                on, off, c, intr, pms, outcome = pending.pop(0)
                cov = _coverage(on, off)
                # 与 hold 重叠的 App 失焦（不到 0.5 s 没触发自动暂停的快速 Meta 键也算）：该段 interrupted=1，
                # 照「被暂停打断」补做（requeue 自己去重：每轮每类最多一次）
                focus = not intr and _focus_overlap(on, off)
                if focus:
                    intr = 1
                _append("posed.csv", POSED_HEADER, [on, off, c["emotion"], c["rep"], cov, intr, pms])
                if allow_retry and outcome != "stop" and (focus or (outcome == "done" and not intr and cov < min_cov)):
                    requeue(c)

    try:
        while True:
            if k >= len(cues):
                if not pending or _seq_stop.is_set():
                    break
                flush(True)                         # 最后几段：等覆盖率算出来，不足的还能补到末尾
                continue
            c = cues[k]
            k += 1
            if _seq_stop.is_set():
                return
            _seq_skip.clear()
            with _LOCK:
                _enter_phase("posed", None, st["posed_hold_s"])
                on = _state["phase_started_ms"]     # 计时起点（写事件可能因文件占用重试而慢几百毫秒）
                paused = bool(_state["paused"])     # 暂停中被跳过进来的 hold：一开始就算被打断
                hold = {"interrupted": paused, "paused_ms": 0, "_pause_from": time.monotonic() if paused else 0.0}
                _cur_posed = hold
                _state["cue"] = {"emotion": c["emotion"], "rep": c["rep"], "i": k, "n": len(cues),
                                 "retry": bool(c.get("retry"))}
                _event("phase", detail=f"posed:{c['emotion']}")
            outcome = _wait_phase()
            with _LOCK:
                off = _now_ms()
                _close_stim_pause(hold)             # 仍在暂停中（暂停时被跳过 / 停止）：暂停记到 offset 为止
                if _cur_posed is hold:
                    _cur_posed = None
                if hold["interrupted"] and outcome != "stop":
                    requeue(c)
            pending.append((on, off, c, int(hold["interrupted"] or outcome in ("skip", "stop")),
                            int(hold["paused_ms"]), outcome))
            if outcome == "skip":
                _seq_skip.clear()                   # 跳过的是 hold，relax 照常
            if outcome != "stop":
                _phase("posed_relax", None, st["posed_relax_s"])
                outcome = _wait_phase()
            flush(False)
            if outcome == "stop":
                return
    finally:
        with _LOCK:
            _cur_posed = None
        flush(True, allow_retry=False)              # 停止 / 异常退出：照写剩下的段，不再补排


def _phase(name: str, stim, duration, wait_ack=False) -> None:
    with _LOCK:
        _enter_phase(name, stim, duration, wait_ack=wait_ack)
        _event("phase", detail=f"{duration if duration is not None else 'open'}")


def _liveness_problem(now_ms: int) -> str:
    """运行中是否该自动暂停（约定 2.4），按优先级 user_absent > app_unfocused > headset_offline > fea_stalled。

    各项都从最近一次「开始 / 继续 / 休息结束」起算，给头显留出完整阈值。user_absent / app_unfocused 按最后一次
    回报的状态判：头显挂起后回报停了，这两项照样成立（比 headset_offline 更能说明原因）。
    调用方负责不在 break 阶段调用（休息时允许摘头显）。
    """
    if (_hs["user_present"] is False and _absent_since and "user_absent" not in _forced_skip
            and now_ms - max(_absent_since, _live_ref_ms) > USER_ABSENT_S * 1000):
        return "user_absent"
    if (_unfocus_since and "app_unfocused" not in _forced_skip
            and now_ms - max(_unfocus_since, _live_ref_ms) > APP_UNFOCUS_S * 1000):
        return "app_unfocused"
    if now_ms - max(_hs["ts_ms"], _live_ref_ms) > HEADSET_ONLINE_S * 1000:
        return "headset_offline"
    if _state["phase"] in FEA_STALL_PHASES and now_ms - max(_fea_batch_ms, _live_ref_ms) > FEA_STALL_S * 1000:
        return "fea_stalled"
    return ""


def _maybe_upgrade_reason() -> None:
    """自动暂停中（调用方持锁）：现在的状况是更高优先级的 user_absent / app_unfocused 时改写原因，
    写 auto_pause_reason 事件 "<旧>-><新>"（不是第二次 auto_pause，n_auto_pause 与暂停区间不变）。
    例：受试者按了 Meta 键（app_unfocused）后又把头显摘了（user_absent）；旧 fea_stalled 暂停后焦点回报才到。"""
    old = _state["auto_pause_reason"]
    if not old:
        return
    new = _liveness_problem(_now_ms())
    if new in AUTO_UPGRADE_TO and new != old and AUTO_REASON_RANK.get(new, 0) > AUTO_REASON_RANK.get(old, 0):
        _state["auto_pause_reason"] = new
        _event("auto_pause_reason", detail=f"{old}->{new}")
        _bump()


def _wait_phase(rating: bool = False, until_resumed: bool = False) -> str:
    """等当前阶段结束：返回 "done" / "skip" / "stop"。每 50 ms 检查一次掉线（未暂停、且不在 break 阶段时）；
    自动暂停中检查原因是否该升级。until_resumed：不看时长，等到不再暂停就返回 "done"（休息结束时的掉线暂停）。"""
    global _counting, _resume_t, _stim_onset_ms, _ack_timed_out, _onset_src
    while not _seq_stop.is_set():
        if _seq_skip.is_set():
            return "skip"
        with _LOCK:
            if rating and _state["phase"] != "rating":
                return "done"                        # 评分已提交，submit_rating 切走了阶段
            if until_resumed and not _state["paused"]:
                return "done"
            if _state["mode"] == "sequence":
                if not _state["paused"]:
                    if _state["phase"] != "break":
                        reason = _liveness_problem(_now_ms())
                        if reason:
                            _set_paused(True, auto_reason=reason)
                elif _state["auto_pause_reason"]:
                    _maybe_upgrade_reason()
            if _state["waiting_headset"]:
                ack_to = _state["run"]["settings"]["ack_timeout_s"]
                if not _state["paused"] and time.monotonic() - _ack_wait_t > ack_to:
                    _state["waiting_headset"] = False
                    _counting = True
                    _resume_t = time.monotonic()
                    _stim_onset_ms = _now_ms()
                    _ack_timed_out = True
                    _onset_src = "timeout"
                    if _cur_item is not None:
                        _cur_item["ack_timed_out"] = True
                    _event("ack_timeout")
                    _bump()
            dur = _state["phase_duration_s"]
            if dur is not None and not _state["waiting_headset"] and _elapsed() >= dur:
                return "done"
        time.sleep(0.05)
    return "stop"


# ── 自评 ────────────────────────────────────────────────────────────
def submit_rating(body: dict) -> dict:
    """自评：{stimulus_id, valence, arousal, label7?, intensity?, rating_ms?, mode?(full/quick), src?(headset/operator)}。

    quick = 情感网格快评（V/A 来自网格，不问强度，intensity 记 0）；require_label7 两种都生效。
    src=operator：受试者手柄失灵时操作员在网页代评（selfreport.csv 的 rating_src 列记 operator）。
    先写 selfreport.csv 与 ratings.csv，写成功后才改试次状态（写不进就返回 409，头显会重试）。
    """
    stim_id = str(body.get("stimulus_id") or "")
    mode = str(body.get("mode") or "full")
    if mode not in ("full", "quick"):
        raise ValueError("mode 只能是 full / quick")
    src = str(body.get("src") or "headset")
    if src not in ("headset", "operator"):
        raise ValueError("src 只能是 headset / operator")
    try:
        v, a = int(body.get("valence")), int(body.get("arousal"))
    except (TypeError, ValueError):
        raise ValueError("valence / arousal 必须是 1–9 的整数")
    if not (1 <= v <= 9 and 1 <= a <= 9):
        raise ValueError("valence / arousal 必须在 1–9")
    label7 = str(body.get("label7") or "")
    if label7 and label7 not in config.TRAIN_CLASSES:
        label7 = ""
    try:
        intensity = int(body.get("intensity") or 0)
    except (TypeError, ValueError):
        intensity = 0
    intensity = intensity if 1 <= intensity <= 5 and mode == "full" else 0
    if _state["mode"] == "sequence" and _state["rating_opts"].get("require_label7") and not label7:
        raise ValueError("请选择最接近的情绪")
    stim = catalog.get_stimulus(stim_id)
    if not stim:
        raise ValueError(f"找不到刺激 {stim_id}")
    try:
        rating_ms = int(body.get("rating_ms") or 0)
    except (TypeError, ValueError):
        rating_ms = 0

    with _LOCK:
        run = _state["run"] if _state["mode"] == "sequence" else None
        trial = ""
        attempt = 1
        it = None
        if run:
            idx = run["index"]
            it = _items[idx - 1] if 0 < idx <= len(_items) else None
            if not it or it["stimulus"]["id"] != stim_id or _state["phase"] != "rating":
                raise RuntimeError("当前不在该刺激的评分阶段")
            trial = it["trial"]
            attempt = it["attempt"]
            stim = it["stimulus"]
        now = _now_ms()
        row = {
            "ts_ms": now, "run_id": run["run_id"] if run else "manual",
            "subject_id": run["subject_id"] if run else _state["manual_subject"],
            "cb_group": run["cb_group"] if run else "", "trial": trial, "stimulus_id": stim_id,
            "pair_id": stim["pair_id"], "line": stim["line"], "condition": stim["condition"],
            "valence": v, "arousal": a, "label7": label7, "rating_ms": rating_ms,
            "scene_id": stim.get("scene_id", ""), "intensity": intensity, "attempt": attempt, "rating_mode": mode,
            "rating_src": src,
        }
        if run:
            ok = _append("selfreport.csv", SELFREPORT_HEADER,
                         [now, stim_id, label7, v, a, stim.get("scene_id", ""), trial, rating_ms, intensity, attempt,
                          mode, src])
            if not ok:
                raise RuntimeError("评分写盘失败（selfreport.csv 与暂存文件都写不进），请重试")
        res = library.append_rating(row)
        _note_write(res, "lib/ratings.csv")
        if run:
            it["rating"] = {"valence": v, "arousal": a, "label7": label7, "intensity": intensity, "mode": mode}
            it["rating_src"] = src
            it["status"] = "rated"
            _event("rating", detail=f"v={v} a={a} {label7} i={intensity} {mode} src={src}")
            _state["phase"] = "rating_done"      # _wait_phase(rating=True) 看到后进入恢复期
            _bump()
        elif _state["phase"] == "rating":
            _state["paused"] = False
            _enter_phase("fixation", None, None)
    return {"ok": True, "row": row}


# ── 会话落盘 ────────────────────────────────────────────────────────
def _open_session(subject_id: str, session_id: str) -> None:
    global _session_dir, _fea_file, _fea_writer, _fea_rows, _fea_ts, _last_hms, _fea_last_flush
    d = config.CAPTURE_DIR / subject_id / session_id
    d.mkdir(parents=True, exist_ok=False)
    f = open(d / "fea.csv", "w", encoding="utf-8", newline="")
    w = csv.writer(f)
    # 前 71 列与 Capture 格式一致（timestamp_ms, f0..f69），切窗脚本只读这些；之后是附加信息（只在列尾追加）
    w.writerow(FEA_HEADER)
    _session_dir, _fea_file, _fea_writer = d, f, w
    _fea_rows = 0
    _fea_ts = []
    _rate_hist.clear()
    _last_hms = None
    _fea_last_flush = time.monotonic()
    _event_seen.clear()


def _close_session() -> None:
    global _fea_file, _fea_writer
    if _fea_file:
        try:
            _fea_file.close()
        except OSError:
            pass
    _fea_file = None
    _fea_writer = None
    if _session_dir is not None:                     # 结束时再试一次把暂存的行并回主文件
        for name in _CSV_HEADERS:
            p = _session_dir / name
            pend = safe_io.pending_path(p)
            if pend.exists():
                if not safe_io.merge_pending(p):
                    _state["write_warning"] = (f"{name} 仍有暂存行在 {pend.name}，关闭占用后手工合并"
                                               f"（若有 {pend.stem}.merged.json，跳过其中记的前 N 行）")
                elif pend.exists():
                    _state["write_warning"] = (f"{name} 的暂存行已全部并回，但 {pend.name} 被占用删不掉："
                                               "关闭占用后直接删除它，不要再合并")
            # 本会话之后不会再写这些文件：不再跟踪它们的降级状态（否则以后每场的 write_warning 都清不掉）
            safe_io.forget(p)


def _note_write(res: str, name: str) -> None:
    """safe_io 的结果 → state.write_warning（写回主文件且没有残留暂存时清空）。"""
    if res == "ok":
        if _state["write_warning"] and not safe_io.has_degraded():
            _state["write_warning"] = ""
            _bump()
        return
    if res == "pending":
        msg = (f"{name} 写不进（可能被 Excel 等程序打开占用），已暂存到 "
               f"{name.rsplit('/', 1)[-1].rsplit('.', 1)[0]}.pending.csv；关闭占用后会自动并回")
    else:
        msg = f"{name} 写盘失败（暂存文件也写不进），请检查磁盘与文件占用"
    if _state["write_warning"] != msg:
        _state["write_warning"] = msg
        _bump()


def _append(name: str, header: list, row: list) -> bool:
    """追加一行到会话目录下的 CSV。失败不抛异常（返回 False），绝不因写日志失败而中止实验。"""
    if _session_dir is None:
        return False
    res = safe_io.append_row(_session_dir / name, header, row)
    _note_write(res, name)
    return res != "failed"


def _event(kind: str, detail: str = "", stim: dict | None = None) -> None:
    """写一行 events.csv。stim 不给时取当前阶段的刺激（迟到确认等已离开刺激阶段的事件要显式给出）。"""
    run = _state.get("run")
    if _state["mode"] != "sequence" or not run:
        return
    stim = stim or _state["stimulus"] or {}
    _append("events.csv", EVENTS_HEADER,
            [_now_ms(), run["index"], _state["phase"], kind, stim.get("id", ""), stim.get("scene_id", ""),
             stim.get("line", ""), stim.get("condition", ""), detail, "server", ""])


def record_events(body: dict) -> dict:
    """头显打点：{offset_ms, events: [{headset_ms, key, stimulus_id, detail}]} → events.csv（event = "evt:"+key）。

    ts_ms = headset_ms + offset_ms（服务器时钟，与 fea.csv 同一换算）；trial 按 stimulus_id 回找最近的试次
    （批量上传会晚到 0.5–1 s，那时可能已进入下一阶段）。只在实验运行中落盘，返回写入条数。
    同一会话里 (headset_ms, key, stimulus_id) 相同的打点只写一次（上传超时重试不会重复）。
    """
    try:
        offset = int(body.get("offset_ms") or 0)
    except (TypeError, ValueError):
        offset = 0
    written = 0
    with _LOCK:
        run = _state.get("run")
        if _state["mode"] != "sequence" or not run or _session_dir is None:
            return {"ok": True, "written": 0}
        for e in (body.get("events") or [])[:500]:
            if not isinstance(e, dict):
                continue
            try:
                hms = int(e.get("headset_ms"))
            except (TypeError, ValueError):
                continue
            key = str(e.get("key") or "").strip()
            key = key[4:] if key.startswith("evt:") else key        # 头显已带前缀也只加一次
            if not key:
                continue
            sid = str(e.get("stimulus_id") or "")
            if (hms, key, sid) in _event_seen:
                continue
            _event_seen.add((hms, key, sid))
            idx = run["index"]
            it = next((x for x in reversed(_items[:idx]) if x["stimulus"]["id"] == sid), None) if sid else None
            s = it["stimulus"] if it else {}
            if it is not None and key == "video_stall":
                it["stall_n"] = it.get("stall_n", 0) + 1
            _append("events.csv", EVENTS_HEADER,
                    [hms + offset, it["trial"] if it else idx, _state["phase"], "evt:" + key[:60], sid,
                     s.get("scene_id", ""), s.get("line", ""), s.get("condition", ""),
                     str(e.get("detail") or "")[:200], "headset", hms])
            written += 1
    return {"ok": True, "written": written}


def _log_stimulus(it: dict) -> None:
    """试次结束时写一行 stimulus.csv（onset 取头显确认开始呈现的时刻）。"""
    s = it["stimulus"]
    on, off = it["onset_ms"], it["offset_ms"]
    _append("stimulus.csv", STIMULUS_HEADER,
            [on, s["id"], s["condition"], off, off - on, s.get("scene_id", ""), it["trial"], s["line"],
             it["attempt"], it["fea_cov"], it["quality"], it["onset_src"], s.get("kind", ""),
             s.get("trial_class", "immersive"), int(bool(it["exposed"])), int(bool(it["interrupted"])),
             int(it["paused_ms"]), s.get("sha", "")])


def _fea_rate_measured():
    """本会话实测 FEA 帧率：相邻 headset_ms 差的中位数换算成 Hz（样本太少时为 None）。"""
    total = sum(_rate_hist.values())
    if total < 10:
        return None
    half, acc = total / 2, 0
    for d in sorted(_rate_hist):
        acc += _rate_hist[d]
        if acc >= half:
            return round(1000.0 / d, 1)
    return None


def _write_meta(status: str) -> None:
    run = _state.get("run")
    if not run or _session_dir is None:
        return
    rated = sum(1 for it in _items if it["status"] == "rated")
    first = _items[0]["stimulus"] if _items else {}
    rate = _fea_rate_measured()
    priv = _run_private
    meta = {
        "subject_id": run["subject_id"], "session_id": run["session_id"], "source": "stimlib",
        "kind": run["kind"], "status": status, "created_ms": run["started_ms"], "updated_ms": _now_ms(),
        "seed": run["seed"], "consent_tier2": run.get("consent_tier2", False), "cb_group": run["cb_group"], "settings": run["settings"],
        "protocol": run.get("protocol"), "line": first.get("line", ""), "resumed_from": run.get("resumed_from", ""),
        "n_trials": len(_items), "n_rated": rated, "fea_rows": _fea_rows,
        "n_bad": sum(1 for it in _items if it["quality"] == "bad"),
        "fea_rate_hz": rate, "clock_offset_ms": _hs.get("clock_offset_ms"),
        "sync_offset_ms": 0,   # fea.csv 已换算到服务器时钟
        "fea_dim": FEA_DIM, "fea_names": OVR_FACE_EXPRESSIONS, "fea_columns": FEA_HEADER,
        "emotion_order": list(config.TRAIN_CLASSES), "device": "Meta Quest Pro",
        # 约定 2.8 新增
        "pilot": bool(run.get("pilot")), "subject_info": priv.get("subject_info") or {},
        "headset": priv.get("headset") or {}, "fea_rate_measured": rate, "backend_rev": priv.get("backend_rev", ""),
        "forced_checks": priv.get("forced_checks") or [], "est_total_s": run.get("est_total_s"),
        "est_expected_s": run.get("est_expected_s"), "est_upper_s": run.get("est_upper_s"),
        # 附加信息（只增不改）
        "elapsed_s": run.get("elapsed_s") if status != "running" else round(_run_elapsed(), 1),
        "lang": priv.get("lang", ""), "preflight_failed": priv.get("preflight_failed") or [],
        "resume_chain": run.get("resume_chain", []), "quality_counts": dict(collections.Counter(
            it["quality"] for it in _items if it["quality"])),
        "playlist": [{"trial": it["trial"], "stimulus_id": it["stimulus"]["id"],
                      "scene_id": it["stimulus"].get("scene_id", ""), "scene_name": it["stimulus"].get("scene_name", ""),
                      "condition": it["stimulus"]["condition"], "status": it["status"],
                      "attempt": it["attempt"], "fea_cov": it["fea_cov"], "quality": it["quality"],
                      "kind": it["stimulus"].get("kind", ""),
                      "trial_class": it["stimulus"].get("trial_class", "immersive"),
                      "onset_src": it["onset_src"], "exposed": int(bool(it["exposed"])),
                      "interrupted": int(bool(it["interrupted"])), "paused_ms": it["paused_ms"],
                      "rating_src": it["rating_src"], "sha": it["stimulus"].get("sha", ""),
                      "target_emotion": it["stimulus"].get("target_emotion", ""),
                      "stall_n": it.get("stall_n", 0)} for it in _items],
    }
    if run.get("resume_chain_missing"):
        meta["resume_chain_missing"] = run["resume_chain_missing"]
    if not safe_io.write_json_atomic(_session_dir / "meta.json", meta):
        msg = "meta.json 写不进（可能被其他程序占用），下一个试次结束时会再写"
        if _state["write_warning"] != msg:
            _state["write_warning"] = msg
            _bump()


# ── FEA ─────────────────────────────────────────────────────────────
def _fmt(v, kind):
    """fea.csv 附加列的格式化：None / 非数 / 非有限 → 空串。"""
    if v is None or v == "":
        return ""
    try:
        if kind == "bool":
            return str(int(bool(v))) if isinstance(v, bool) else str(int(float(v)))
        f = float(v)
        if not math.isfinite(f):
            return ""
        if kind == "int":
            return str(int(f))
        if kind == "ms":
            return str(int(f)) if f == int(f) else f"{f:.3f}"
        return f"{f:.{kind}f}"
    except (TypeError, ValueError, OverflowError):
        return ""


def _parse_row(r):
    """一行 FEA → (headset_ms, 70 维, conf(2), 附加列(11), ft_src)；格式不对返回 None。

    84 个元素 = 新格式（下标见约定 1.4，多出的元素忽略）；73 个元素 = 旧头显，附加列写空串。
    """
    if not isinstance(r, (list, tuple)) or not (len(r) == ROW_LEN_LEGACY or len(r) >= ROW_LEN):
        return None
    try:
        hms = int(float(r[0]))
        ws = normalize_blendshapes(list(r[1:1 + FEA_DIM]))
    except (TypeError, ValueError, OverflowError):
        return None
    conf = (_fmt(r[1 + FEA_DIM], 3), _fmt(r[2 + FEA_DIM], 3))
    if len(r) >= ROW_LEN:
        extra = [_fmt(r[ROW_LEN_LEGACY + i], k) for i, k in enumerate(_EXTRA_FMT)]
        src = extra[0]
        ft_src = int(src) if src not in ("",) else None
    else:
        extra = [""] * len(FEA_EXTRA_COLS)
        ft_src = None
    return hms, ws, conf, extra, ft_src


def _write_fea_batch(parsed: list, offset: int) -> int:
    """一批 FEA 行整批写进 fea.csv（调用方持锁），返回写入行数。

    先在内存里格式化好、一次 write + flush；失败时把文件截回本批之前的位置再抛 OSError，
    这样头显用同一 batch_id 重试时不会出现「前半批写了两遍」。计数 / 覆盖率 / 帧率统计只在整批写成后更新。
    """
    global _fea_rows, _fea_last_flush, _last_hms
    buf = io.StringIO()
    w = csv.writer(buf)                              # 与 _fea_writer 同一方言（excel，\r\n）
    for hms, ws, conf, extra, _src in parsed:
        w.writerow([hms + offset] + [f"{x:.4f}" for x in ws] + [hms, "headset_batch", *conf] + extra)
    _fea_file.flush()                                # 先落下之前缓冲的内容，记下本批起点
    pos = _fea_file.tell()
    try:
        _fea_file.write(buf.getvalue())
        _fea_file.flush()
    except OSError:
        try:
            _fea_file.seek(pos)
            _fea_file.truncate()
        except OSError:
            logger.exception("fea.csv 截回本批之前失败，重试可能留下重复行")
        raise
    _fea_last_flush = time.monotonic()
    for hms, _ws, _conf, _extra, ft_src in parsed:
        ts = hms + offset
        if ft_src != FT_SRC_AUDIO:                   # 音频驱动的帧照常落盘，但不计覆盖率
            if not _fea_ts or ts >= _fea_ts[-1]:
                _fea_ts.append(ts)
            else:
                bisect.insort(_fea_ts, ts)
        if _last_hms is not None and 0 < hms - _last_hms < 1000:
            _rate_hist[hms - _last_hms] += 1
        _last_hms = hms
    _fea_rows += len(parsed)
    return len(parsed)


def _remember_batch(bid: str) -> None:
    _batch_seen.add(bid)
    _batch_order.append(bid)
    while len(_batch_order) > BATCH_DEDUP_N:
        _batch_seen.discard(_batch_order.popleft())


def record_fea_batch(body: dict) -> dict:
    """头显批量 FEA：{batch_id, offset_ms, rate_hz, display_hz, rows: [[下标见约定 1.4], ...]}。

    offset_ms = 服务器时钟 − 头显时钟（头显用轮询往返时间估计，取最小往返那次），
    据此把每帧换算到服务器时钟，和 events.csv 对齐。不在实验中时只计帧率不落盘
    （网页上要能在开始前就看到「FEA 正常」）。
    batch_id 在最近 500 个里出现过的批次直接返回 ok、不写入（头显上传失败会原样重试）。
    行长度不是 84（新）或 73（旧）、权重不是数字的行丢弃并计入 rejected；offset_ms 缺失的批次不落盘。
    """
    global _fea_batch_ms, _rejected_rows
    rows = body.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    bid = str(body.get("batch_id") or "")[:120]
    now = _now_ms()
    with _LOCK:
        if bid and bid in _batch_seen:
            return {"ok": True, "written": 0, "duplicate": True}
        try:
            offset = int(float(body["offset_ms"])) if body.get("offset_ms") is not None else None
        except (TypeError, ValueError, OverflowError):
            offset = None
        rate = _conv("float", body.get("rate_hz"))
        if rate is not None:
            _hs["fea_rate_hz"] = rate
        dhz = _conv("float", body.get("display_hz"))
        if dhz is not None:
            _hs["display_hz"] = dhz
        parsed, rejected = [], 0
        for r in rows[:20000]:
            p = _parse_row(r)
            if p is None:
                rejected += 1
            else:
                parsed.append(p)
        if offset is None and parsed:                # 时钟偏移未知：不落盘（新版 App 本就不会这样上传）
            rejected += len(parsed)
            parsed = []
        _rejected_rows += rejected
        if parsed:
            _fea_recent.append((now, len(parsed)))
            _fea_batch_ms = now
        written = 0
        if parsed and _fea_writer is not None and _state["mode"] == "sequence":
            try:
                written = _write_fea_batch(parsed, offset)
            except OSError as e:                     # 本批已截回、没记 batch_id：头显原样重试即可
                logger.exception("fea.csv 写入失败")
                _note_write("failed", "fea.csv")
                raise RuntimeError(f"fea.csv 写入失败：{e}")
        if bid:
            _remember_batch(bid)
    return {"ok": True, "written": written, "accepted": len(parsed), "rejected": rejected}


def record_fea(headset_ms: int, blendshapes) -> None:
    """/api/fea 单帧（QuestProFaceCapture）：不再落进刺激库会话的 fea.csv（约定 2.1）。

    以前在头显批量上传中断 3 s 时用服务器接收时刻兜底写入，和批量行的头显时钟混写（B11 / D17），
    并虚增覆盖率，已删除。函数保留为空，调用方不必改。
    """
    return None


# ── 会话列表（⑥ 数据）──────────────────────────────────────────────
def _session_dir_of(subject_id: str, session_id: str):
    if not is_safe_id(subject_id) or not is_safe_id(session_id):
        raise ValueError("会话不存在")
    d = config.CAPTURE_DIR / subject_id / session_id
    if not (d / "meta.json").exists():
        raise ValueError("会话不存在")
    return d


def _is_live_dir(d) -> bool:
    """d 是不是当前在跑（或正在收尾）的那场会话的目录（调用方持锁）。"""
    alive = _state["mode"] == "sequence" or (_seq_thread is not None and _seq_thread.is_alive())
    return (alive and _session_dir is not None
            and os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(_session_dir)))


def _mark_if_orphan(path, m: dict) -> dict:
    """status 为 running 的 meta：在锁里重新确认它不是当前在跑的会话、并重读一遍文件后才标 aborted。

    列表在线程池里跑，可能和 start_sequence 并发：start_sequence 在同一把锁里建目录、设 _state["run"]、
    写 running 的 meta，所以锁里看到的「不是当前会话」才可靠（不能用锁外先取的 session_id 比较）。
    """
    with _LOCK:
        if _is_live_dir(path.parent):
            return m
        cur = _read_json(path)
        if cur is None or cur.get("status") != "running":
            return cur or m
        cur["status"] = "aborted"
        cur["aborted_ms"] = _now_ms()
        safe_io.write_json_atomic(path, cur)
        return cur


def mark_orphaned_sessions() -> int:
    """后端启动时：status 仍为 running、但不是当前在跑的会话 → 标成 aborted。返回标记数。"""
    if not config.CAPTURE_DIR.exists():
        return 0
    n = 0
    for p in config.CAPTURE_DIR.glob("*/*/meta.json"):
        m = _read_json(p)
        if m and m.get("source") == "stimlib" and m.get("status") == "running":
            if _mark_if_orphan(p, m).get("status") == "aborted":
                n += 1
    if n:
        logger.info("把 %d 个中断遗留的 running 会话标为 aborted", n)
    return n


def _read_review(d) -> dict:
    return _read_json(d / "review.json") or {}


def _session_qc(d, meta: dict) -> dict:
    """qc 摘要。可用试次 = quality 为 ok 且 attempt 为 1 且已评分（约定 2.5，网页与 prepare_trial_dataset 同一规则）。
    表演段：n_posed 总段数、n_posed_usable 可用段数、n_posed_interrupted 因暂停 / 截断不可用的段数（_posed_usable）。"""
    stim = _read_csv(d / "stimulus.csv")
    rated = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in _read_csv(d / "selfreport.csv")}
    counts = collections.Counter(r.get("quality") or "" for r in stim)
    usable = 0
    for r in stim:
        try:
            attempt = int(float(r.get("attempt") or 1))
        except ValueError:
            attempt = 1
        if r.get("quality") == "ok" and attempt == 1 and (str(r.get("trial") or ""), r.get("image_id") or "") in rated:
            usable += 1
    events = _read_csv(d / "events.csv")
    n_auto = sum(1 for r in events if r.get("event") == "auto_pause")
    n_focus = sum(1 for r in events if r.get("event") == "focus"
                  and (r.get("detail") or "").startswith(("lost", "paused")))
    posed = _judge_posed(d, meta, events)
    return {"usable_trials": usable, "n_trials": len(stim), "n_rated": len(rated),
            "n_ok": counts["ok"], "n_bad": counts["bad"], "n_not_shown": counts["not_shown"],
            "n_skipped": counts["skipped"], "n_interrupted": counts["interrupted"],
            "fea_rate_measured": meta.get("fea_rate_measured"), "n_auto_pause": n_auto, "n_focus_lost": n_focus,
            "n_posed": len(posed), "n_posed_usable": sum(1 for _r, ok, _w in posed if ok),
            "n_posed_interrupted": sum(1 for _r, _ok, why in posed if why == "posed_interrupted")}


def list_sessions() -> list:
    """⑥ 数据：全部刺激库会话，每项附 review（review.json，没有为 {}）与 qc 摘要。

    status 仍为 running 但不是当前在跑的会话（进程崩溃遗留）就地标成 aborted。
    """
    out = []
    if not config.CAPTURE_DIR.exists():
        return out
    for p in config.CAPTURE_DIR.glob("*/*/meta.json"):
        m = _read_json(p)
        if m is None or m.get("source") != "stimlib":
            continue
        if m.get("status") == "running":
            m = _mark_if_orphan(p, m)
        m.pop("fea_names", None)
        m.pop("fea_columns", None)
        m.pop("playlist", None)
        m["dir"] = str(p.parent.relative_to(config.ROOT)) if p.parent.is_relative_to(config.ROOT) else str(p.parent)
        m["review"] = _read_review(p.parent)
        m["qc"] = _session_qc(p.parent, m)
        out.append(m)
    out.sort(key=lambda m: m.get("created_ms", 0), reverse=True)
    return out


def session_detail(subject_id: str, session_id: str) -> dict:
    """会话详情：meta、评分、逐试次表（stimulus.csv）、表演段（posed.csv 每行附 usable 0/1 与 drop_reason）、review、qc。"""
    d = _session_dir_of(subject_id, session_id)
    meta = _read_json(d / "meta.json")
    if meta is None:
        raise ValueError("会话的 meta.json 读不出来")
    meta.pop("fea_names", None)
    posed = [{**r, "usable": int(ok), "drop_reason": why or ""} for r, ok, why in _judge_posed(d, meta)]
    return {"meta": meta, "ratings": _read_csv(d / "selfreport.csv"), "trials": _read_csv(d / "stimulus.csv"),
            "posed": posed, "review": _read_review(d), "qc": _session_qc(d, meta)}


def _num_or_none(k: str, v):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError(f"questionnaires.{k} 必须是数字")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"questionnaires.{k} 必须是数字")
    if not math.isfinite(f):
        raise ValueError(f"questionnaires.{k} 必须是有限数字")
    return int(f) if f == int(f) else f


def save_review(subject_id: str, session_id: str, body: dict) -> dict:
    """POST .../review：{exclude?, exclude_reason?, pilot?, notes?, questionnaires?: {ssq_total?, panas_pre_pos?,
    panas_pre_neg?, panas_post_pos?, panas_post_neg?, ipq?}} 合并写入会话目录下的 review.json，返回合并后的结果。"""
    d = _session_dir_of(subject_id, session_id)
    body = body or {}
    cur = _read_review(d)
    if "exclude" in body:
        cur["exclude"] = bool(body["exclude"])
    if "exclude_reason" in body:
        cur["exclude_reason"] = str(body["exclude_reason"] or "")[:500]
    if "pilot" in body:
        cur["pilot"] = bool(body["pilot"])
    if "notes" in body:
        cur["notes"] = str(body["notes"] or "")[:4000]
    if "questionnaires" in body:
        q = body["questionnaires"] or {}
        if not isinstance(q, dict):
            raise ValueError("questionnaires 必须是对象")
        merged = dict(cur.get("questionnaires") or {})
        for k in REVIEW_Q_KEYS:
            if k in q:
                merged[k] = _num_or_none(k, q[k])
        cur["questionnaires"] = merged
    cur["updated_ms"] = _now_ms()
    if not safe_io.write_json_atomic(d / "review.json", cur):
        raise RuntimeError("review.json 写不进，请重试")
    return cur
