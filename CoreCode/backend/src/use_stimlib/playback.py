"""头显播放控制 + 实验会话记录：网页发指令，头显轮询状态并照做，后端是唯一的时钟。

跨组件约定见 Docs/采集链路真机化_接口约定_2026-11-22.md（本模块实现第 2 节）。

外网部署下服务器连不进头显（见 CLAUDE.md），所以是「头显拉状态」：
GET /api/stimlib/playback?client=vr 每 0.3s 一次（兼作在线心跳，并带回 server_ms 供头显对时）。
头显每秒回报一次播放状态（POST /api/stimlib/playback/status，含 App 版本、权限、实测采样率、电量、
是否戴着……），并逐帧采 blendshape、每秒批量上传（POST /api/stimlib/fea，附 batch_id 与头显估计的时钟偏移）。

模式：
  manual    网页手动选刺激 → 播放 / 暂停 / 跳转 / 灰屏 / 评分 / 停止（调试、演示）
  sequence  按流程自动跑一场实验，两种：
            protocol  正式实验（v3 流程，protocol.py）：指导语 instructions → 静息基线 → [练习试次] →
                      [注视 → 刺激 → 自评 → 恢复] × 正式试次 → 结束静息（rest, detail=end）→
                      表演校准（posed_intro → posed_ready / posed / posed_relax …；posed_position=start 时在练习之前）→
                      [结束刺激 closing] → done。
                      各阶段时长 / 评分方式按刺激的 trial_class 取试次模板（trialtypes.py）；
                      中间按设定插休息；每个试次判 quality，按规则重排（见 _maybe_requeue）
            compare   图片线 vs 视频线预评定（A/B 平衡分组，见 build_compare_playlist）
  结束后阶段停在 done，state.end_status = done / stopped / error（头显据此显示结束 / 中止文本），下一场开始时清空。
  「停止」带原因（cmd_stop(reason, note)，写 stop 事件与 meta.stop_reason / stop_note）。
  运行中操作员标注：add_note → events.csv op_note（watch 日志 src=watch）。受试者长按 B/Y：头显打点 subject_pause
  → 自动暂停（原因 subject_request，优先级最高，继续不拒绝）。
  单人模式（2026-12-03，start body.solo；没有实验员在场）：佩戴相关的开始前检查推迟（_solo_defer）；指导语一定显示、
  期间不判掉线；读完后核对佩戴（_run_solo_gate，state.solo_gate）；暂停中受试者长按扳机 / A → 打点 subject_resume
  → 按「继续」守卫继续（_subject_resume）。头显据 state.solo 换掉「実験者がまいります」等说法。
  受试者退出（2026-12-04）：头显评分面板 / 暂停画面上的「実験をやめる」确认后打点 subject_quit → 按 participant_request
  停止（_subject_quit），数据保留；state.end_reason 告诉头显换结束语。

崩溃安全：ack / ack_late 事件 detail 末尾带 onset_ms=<服务器时刻>；后端重启时 mark_orphaned_sessions 把遗留的
running 会话标 aborted，并按 events.csv 的 ack 补写没来得及写的 stimulus.csv 行（quality=aborted、exposed=1）。
曝光（attempt）：新会话把该受试者以前全部会话的曝光计入（stimulus.csv exposed + 有 ack 无行），续跑沿 resumed_from 链。

开始前检查（preflight）：头显在线（最近一次 playback/status 回报 < 3 s）、新版 App、权限、视觉追踪、
采样率（含 sdk_ms 去重后的面部追踪更新率）、时钟、缓存（按 "<id>@<sha>" 核对头显磁盘上的文件）、流程、App 焦点、
生成任务、距离传感器，以及规格 v3 D 的数据盘、手柄、眼动有效率、知情同意 / 筛查 / 开始前清单（subject_info，
clean_subject_info 白名单校验）、登录、后端工作区、刺激集冻结、视频复核、备份、前测问卷……
按会话用途分级：formal 的 consent / screening / checklist / battery / prox / subject_reuse 等是 error，pilot / norming 只警告。
有 error 级不通过时拒绝开始，除非 force（记进 meta.forced_checks）。
实例绑定：开始时绑定头显 instance_id；运行中别的实例的 blendshape（409）/ 状态 / 评分 / 打点被拒（foreign_instance 事件），
绑定实例离线 ≥ 3 s 后出现的新实例视为 App 重启、改绑（_accept_instance / _adopt_waiting_instance）。
sdk_ms 没前进的重复帧照常落盘，但不计覆盖率与传感器更新率（meta.fea_sensor_hz）。
会话列表 / 详情的 qc 带结论 verdict（ok / resume_recommended / below_min_trials / posed_incomplete / check_data，
_add_verdicts，与 qc_sessions.py 同一规则）；复核 review.json 的每次修改追加 review_log.jsonl。

运行中掉线自动暂停：_wait_phase 每 50 ms 检查（休息阶段 break 不查，休息结束时查一次），按优先级
user_absent（没戴着 > 2 s）> app_unfocused（App 失去焦点 / 被系统挂起 > 0.5 s：受试者按了 Meta 键进系统菜单、
系统弹窗；头显回报停了也按最后一次的状态判）> headset_offline（回报 > 3 s 没来）> fea_stalled（blendshape 批次 > 4 s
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
    meta.json        受试者、流程快照、播放顺序、种子、实测 blendshape 帧率、时钟偏移、头显信息、状态（原子写）
    fea.csv          timestamp_ms(服务器时钟), f0..f69, headset_ms, source, conf_lower, conf_upper,
                     ft_src, eye_valid, gaze_l_yaw, gaze_l_pitch, gaze_r_yaw, gaze_r_pitch, gaze_conf,
                     head_yaw, head_pitch, head_roll, sdk_ms（null / 旧头显缺的列写空串）
    events.csv       每个阶段的起止与事件（服务器时钟），…, detail, src(server/headset), headset_ms
    stimulus.csv     onset_ms, image_id, target_emotion(=条件), offset_ms, dwell_ms, scene_id, trial, line,
                     attempt, fea_cov, quality, onset_src, kind, trial_class, exposed, interrupted, paused_ms,
                     sha（呈现的那个文件的 sha，同 meta.playlist[].sha；同一 id 重新生成后 sha 会变）,
                     condition（V/A 条件，同 target_emotion；v3 追加）
                     trial_class=practice / closing 的行是练习 / 结束刺激（不进训练）；quality=aborted 是崩溃后重建的行
    selfreport.csv   timestamp_ms, image_id, label7, valence, arousal, scene_id, trial, rating_ms, intensity, attempt,
                     rating_mode(full/quick), rating_src(headset/operator),
                     va_points, intensity_points, valence_raw, arousal_raw, intensity_raw（2026-12-03 追加）
                     valence / arousal 是 1–9 的等价值、intensity 是 1–5 的等价值（5 档 → 1,3,5,7,9；3 档 → 1,3,5），
                     受试者实际按的档与面板档数在 *_raw / *_points；之前的会话没有这几列（= 9 / 5 档，原值即等价值）
    posed.csv        onset_ms, offset_ms, emotion, rep, fea_cov, interrupted, paused_ms
                     （表演校准，标签就是提示的类别；hold 被暂停 / 跳过 / 停止截断记 interrupted=1，见 _run_posed）
    review.json      会后复核（排除标记、撤回 withdrawn、问卷分数、备注），POST .../review 合并写入；
                     review_log.jsonl 每改一个字段追加一行 {ts_ms, field, old, new, by}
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
import shutil
import subprocess
import threading
import time

from .. import config
from ..safe_path import is_safe_id
from ..use_model.fea_emotion import FEA_DIM, OVR_FACE_EXPRESSIONS, normalize_blendshapes
from . import catalog, conditions, library, protocol, safe_io, scenes, trialtypes, voice

logger = logging.getLogger(__name__)

SEQ_DEFAULTS = {"fixation_s": 5.0, "stimulus_s": 30.0, "rating_timeout_s": 0.0, "recovery_s": 10.0,
                "ack_timeout_s": 20.0, "rest_s": 0.0,
                # 以下默认关闭（compare 预评定用）；正式实验的取值来自 protocol.json
                "posed_reps": 0, "posed_hold_s": 4.0, "posed_relax_s": 3.0,
                "recovery_long_s": 30.0, "long_recovery_arousal": 0, "break_every": 0, "break_s": 120.0,
                "rest_after_break_s": 0.0, "require_label7": False, "ask_intensity": False,
                "va_points": 5, "intensity_points": 3,
                # 2026-12-04：边看边评 / 只问不快－快 / 每场抽场景 / 封顶（protocol.py 的同名字段；这里是旧行为）
                "rating_after_s": 0.0, "ask_arousal": True, "sample_per_condition": 0, "max_session_s": 0.0,
                "allow_neutral": True,
                "min_fea_coverage": 0.8, "requeue_bad": False, "max_attempts": 1,
                "templates": {},
                # v3 流程（protocol.py 的 A1 字段；这里是 compare / 旧快照的「关闭」值）
                "instructions": False, "posed_position": "start", "posed_intro_s": 0.0, "posed_lead_s": 0.0,
                "rest_end_s": 0.0, "closing_s": 60.0, "rebaseline_after_pause_s": 0.0}

# ── 约定里的阈值（接口约定 2.2–2.5）──
HEADSET_ONLINE_S = 3.0        # 最近一次 playback/status 回报距今 < 3 s 才算在线
USER_ABSENT_S = 2.0           # user_present == false 持续 > 2 s → 自动暂停
APP_UNFOCUS_S = 0.5           # app_focus == false 或 app_paused == true 持续 > 0.5 s → 自动暂停（break 以外的所有阶段）
RESUME_FRESH_S = 3.0          # 「继续」守卫：头显回报距今 < 3 s 且仍显示失焦 / 没戴时拒绝继续（除非 force）
UNFOCUS_BACKDATE_MS = 5000    # 失焦起点 = focus_lost_ms + 时钟偏移，最多往前追溯 5 s
# blendshape 停传的兜底判断（新版 App 按 Meta 键会立刻回报 app_focus=false，0.5 s 就判 app_unfocused；
# 旧 App 不报焦点时只能靠这一条）。rating 不判：评分面板不需要 blendshape。
# posed_relax 也判：hold 后段按 Meta 键时停传 4 s 才判出来，relax 不判的话自动暂停会落到下一段 hold 的开头
FEA_STALL_S = 4.0             # 最近一次 blendshape 批次距今 > 4 s → 自动暂停（只在下列阶段判断）
FEA_STALL_PHASES = ("rest", "posed", "posed_relax", "fixation", "stimulus", "instructions", "posed_ready",
                    "posed_intro")
# 自动暂停原因的优先级（暂停中可升级为更高的 user_absent / app_unfocused；subject_request = 受试者长按 B/Y，最高）
AUTO_REASON_RANK = {"fea_stalled": 1, "headset_offline": 2, "app_unfocused": 3, "user_absent": 4,
                    "subject_request": 5}
NO_REQUEUE_REASONS = ("user_absent", "subject_request")   # 打断试次的暂停原因里有这些 → 不重排（requeue_skip）
SIDE_CLASSES = protocol.SIDE_CLASSES          # practice / closing：不算正式试次、不重排
STOP_REASONS = ("participant_request", "sickness", "distress", "technical", "operator", "other")
NOTE_KINDS = ("talk", "cough", "laugh", "adjust", "noise", "sickness", "fms", "other", "watch")
NOTE_SRCS = ("operator", "watch")
SCHEMA_VERSION = 3            # meta.json schema_version（v3：purpose / cb_index / stop_reason / manifest …）
PURPOSES = ("formal", "pilot", "norming")    # 会话用途（start body.purpose）；formal 以外 meta.pilot = true
RESUME_GAP_MAX_S = 7200       # 续跑距原会话结束超过 2 h → problems（error 级，可强制）
REBASELINE_DEFAULT_S = 10.0   # 暂停后补的静息：rest_after_break_s 为 0 时用它（2026-12-03 用户要求 30 → 10 s）
AUTO_UPGRADE_TO = ("user_absent", "app_unfocused")
RESUME_REFUSE_MSG = {
    "app_unfocused": "头显 App 失去焦点：受试者按了 Meta 键（系统菜单）或系统弹窗挡住了 App，面部数据已停止。"
                     "请受试者再按一次 Meta 键回到 App，画面恢复后再点「继续」",
    "user_absent": "受试者还没戴回头显（头显仍回报没戴着）：戴好、画面恢复后再点「继续」",
}
# 单人模式（2026-12-03，start body.solo）：没有实验员在场，戴头显的人自己在网页上点开始、戴上头显读完指导语就开始，
# 暂停后在头显里长按扳机 / A 自己继续。开始时头显多半摘着（App 休眠），佩戴相关的检查推迟到读完指导语之后（_run_solo_gate）
SOLO_DEFERRED = ("online", "ft_src", "fea_hz", "user_present", "app_focus", "controllers", "gaze")
SOLO_ONLINE_GRACE_S = 1800    # 单人模式开始时头显可以不在线，但 30 min 内要回报过（从没回报过照样不通过）
SOLO_GATE_OK_S = 2.0          # 佩戴核对：各项连续通过 2 s 才往下走
MIN_FEA_HZ = 25.0             # 开始前检查：实测采样率下限
MIN_SENSOR_HZ = 20.0          # 开始前检查：sdk_ms 去重后的面部追踪更新率下限（有 sdk_ms 时）
GAZE_MIN_FRAC = 0.8           # 开始前检查 gaze：最近 5 s blendshape 行里 eye_valid=1 的比例下限
DISK_ERROR_GB, DISK_WARN_GB = 2.0, 20.0     # CAPTURE_DIR 所在盘剩余空间：< 2 GB error，< 20 GB warn
BATT_BASE_PCT, BATT_PER_MIN, BATT_CAP_PCT = 15.0, 1.2, 95.0   # 头显电量要求 = 15 + 1.2 × 预计上限分钟（≤ 95 %）
CTRL_BATT_MIN = 20            # 手柄电量 < 20 % → warn
BACKUP_STALE_S = 7200         # 会话结束超过 2 h 仍没有备份记录 → backup 项 warn
FOREIGN_EVENT_GAP_MS = 10000  # 同一个外来实例 10 s 内只写一次 foreign_instance 事件
PROX_STATE_PATH = config.ROOT / "QuestProScene" / "Logs" / "prox_state.json"   # quest.ps1 prox off|on 写的状态
GIT_DIRTY_IGNORE = ("DataSet/", "QuestProScene/Logs/", "comfyui/")   # backend_rev 项不算这些目录下的改动
# ── 会话 QC 结论（规格 H2；与 DataSet/MyDataSet/qc_sessions.py 的 add_verdicts 同一规则，改一处同步另一处）──
VERDICTS = ("resume_recommended", "below_min_trials", "posed_incomplete", "check_data")
RESUME_WINDOW_MS = 2 * 3600 * 1000   # 结束 ≤ 2 h 才建议续跑
RESUMABLE_STOP = ("technical", "operator")
GAP_CHECK_S = 2.0             # 暂停 / 休息 / 失焦以外 blendshape 空档 > 2 s → check_data
AUTO_PAUSE_LEAD_MS = 5000     # 自动暂停前这段停传算进暂停（停传 ~4 s 才判出 fea_stalled / headset_offline）
# 复核问卷总分的范围（规格 I）：越界 400
REVIEW_Q_RANGES = {"ssq_total": (0.0, 235.62), "panas_pre_pos": (10.0, 50.0), "panas_pre_neg": (10.0, 50.0),
                   "panas_post_pos": (10.0, 50.0), "panas_post_neg": (10.0, 50.0), "ipq": (0.0, 84.0)}
# ── subject_info（规格 E：白名单 + 类型校验，未知键丢弃）──
SI_ENUMS = {"gender": ("female", "male", "other", "undisclosed"), "handedness": ("right", "left", "ambi"),
            "glasses": ("none", "glasses", "contacts"), "native_lang": ("ja", "zh", "ko", "en", "other"),
            "ja_proficiency": ("native", "fluent", "intermediate", "basic")}
SI_INTS = {"age": (16, 99), "headset_fit": (1, 5), "vr_experience": (0, 4)}
SI_FLOATS = {"ipd_mm": (50.0, 80.0)}
SI_TRIBOOLS = ("eye_makeup", "facial_hair")
SI_STRS = {"operator": 40, "notes": 500}
CONSENT_BOOLS = ("general", "share_dataset", "secondary_use", "recontact")
SCREENING_KEYS = ("age_ok", "no_epilepsy", "no_severe_motion_sickness", "no_heart_condition", "not_pregnant",
                  "no_alcohol_today", "vision_ok")
CHECKLIST_REQUIRED = ("consent_signed", "screening_done", "ipd_fit", "et_calibrated", "instructions_read")
CHECKLIST_OPTIONAL = ("panas_pre_done", "ssq_pre_done", "boundary_set", "hygiene_done")
COVERAGE_BIN_MS = 100         # 覆盖率分箱宽度
MAX_REQUEUES = 3              # 每个刺激在一场里最多重排次数
BATCH_DEDUP_N = 500           # blendshape 批次按 batch_id 去重的窗口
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
                   "exposed", "interrupted", "paused_ms", "sha", "condition"]
SELFREPORT_HEADER = ["timestamp_ms", "image_id", "label7", "valence", "arousal", "scene_id", "trial", "rating_ms",
                     "intensity", "attempt", "rating_mode", "rating_src",
                     "va_points", "intensity_points", "valence_raw", "arousal_raw", "intensity_raw"]
POSED_HEADER = ["onset_ms", "offset_ms", "emotion", "rep", "fea_cov", "interrupted", "paused_ms"]
_CSV_HEADERS = {"events.csv": EVENTS_HEADER, "stimulus.csv": STIMULUS_HEADER,
                "selfreport.csv": SELFREPORT_HEADER, "posed.csv": POSED_HEADER}

QUALITIES = ("ok", "bad", "not_shown", "skipped", "interrupted", "aborted")
REVIEW_Q_KEYS = ("ssq_total", "panas_pre_pos", "panas_pre_neg", "panas_post_pos", "panas_post_neg", "ipq")

_LOCK = threading.RLock()
_state = {
    "version": 0, "mode": "idle", "phase": "idle", "stimulus": None, "paused": False,
    "seek": {"pos_s": 0.0, "ver": 0}, "phase_started_ms": 0, "phase_duration_s": None,
    "waiting_headset": False, "run": None, "manual_subject": "anon",
    "cue": None,                  # 表演校准当前提示 {"emotion", "rep", "i", "n"}
    "upcoming": None,             # 注视阶段：接下来要呈现的刺激（头显据此把灰屏亮度匹配到该图）
    "rating_opts": {"require_label7": False, "ask_intensity": False, "va_points": 5, "intensity_points": 3,
                    "ask_arousal": True, "rating_after_s": 0.0, "allow_neutral": True},
    "auto_pause_reason": "",      # user_absent / app_unfocused / headset_offline / fea_stalled / subject_request；
                                  # 操作员点「继续」才清空
    "write_warning": "",          # CSV / meta 写不进时的提示（已暂存到 .pending.csv）
    "end_status": "",             # 上一场的结束状态 done / stopped / error（阶段 done 时头显据此显示文本）；开始时清空
    "end_reason": "",             # 上一场 stopped 时的停止原因（STOP_REASONS；participant_request = 受试者自己退出，
                                  # 头显换成「実験を終了しました」的结束语，2026-12-04）；开始时清空
    "solo": False,                # 本场（或上一场）是单人模式：头显换成没有实验员的说法、允许长按扳机继续；开始时重设
    "solo_gate": [],              # 单人模式读完指导语后的佩戴核对还没通过的项（_run_solo_gate；空 = 没在核对或都通过）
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
    # v3（规格 C）：手柄连接 / 电量（0–100，拿不到为 null）、系统 / 机型 / 打包版本、头显侧统计的 sdk_ms 更新率；
    # conn_mode（规格 P2：usb / lan / server）
    "ctrl_r": "bool", "ctrl_l": "bool", "ctrl_r_batt": "int", "ctrl_l_batt": "int",
    "os_version": "str", "device_model": "str", "build_rev": "str", "fea_sensor_hz": "float", "conn_mode": "str",
}
_hs = {"stimulus_id": "", "state": "", "position_s": 0.0, "cached_ids": [], "cached_keys": None, "error": "",
       "ts_ms": 0, "clock_offset_ms": None, "fea_ok": None, "kind": "",
       **{k: ("" if t == "str" else None) for k, t in _HS_NEW_FIELDS.items()},
       "fea_rate_hz": None}       # 最近一批 blendshape 声明的 rate_hz（头显按批实测）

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
_instr_src = ""                   # 指导语阶段收到结束信号的来源：headset（打点 instructions_done）
_rebaseline_pending = False       # 继续后要在下一个注视之前补一段静息（rebaseline_after_pause_s）
_time_up = False                  # 本场到了 max_session_s（2026-12-04）：_seq_stop 已置位，但按正常结束（done）收尾
RATING_EARLY_SLACK_S = 1.0        # 边看边评：头显按自己的时钟在 rating_after_s 时亮面板，后端早这么多秒内的提交也收
_pause_reasons_cur: set = set()   # 当前这次暂停出现过的原因（含升级；手动暂停记 manual）
# 实例绑定（规格 H）：开始时记下头显 instance_id；运行中别的实例的 blendshape / 状态 / 评分 / 打点，在绑定实例 3 s 内
# 回报过时一律拒绝（foreign_instance 事件）；绑定实例离线 ≥ 3 s 后出现的新实例视为 App 重启，改绑（见 _accept_instance）
_bound_inst = ""                  # 本场绑定的实例；"" = 还没绑定（开始时头显没报 instance_id）
_bound_seen_ms = 0                # 绑定实例最近一次状态回报的服务器时刻
_foreign: dict = {}               # 外来实例 → {ts_ms, via, evt_ms, body(最近一次状态回报), status_ms}

_sdk_prev = None                  # 上一行 blendshape 的 sdk_ms（格式化后的字符串；跨批次比较是否前进）
_sensor_recent = collections.deque()  # (server_ms, n_sdk 行, n 前进, hms 首, hms 末, n 有 eye_valid, n eye_valid=1)
_sdk_sess: dict = {}              # 本会话 sdk_ms 统计 {n, n_adv, span_ms, last_hms, freeze_from, max_freeze_ms}
_git_cache = {"t": 0.0, "dirty": None}
_backup_cache = {"t": 0.0, "res": None}
_qc_cache: dict = {}              # 会话目录 → (文件签名, qc 基础字段)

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
_fea_batch_ms = 0                  # 最近一次收到（含有效行的）头显批量 blendshape 的服务器时间
_fea_recent = collections.deque()  # (server_ms, n_rows)，估算实收帧率（只数通过校验的行）
_fea_ts: list = []                 # 本会话已落盘的非音频帧的服务器时间（升序），算覆盖率
_rate_hist = collections.Counter()  # 本会话相邻 headset_ms 差（ms）的直方图 → 实测帧率中位数
_last_hms = None
_rejected_rows = 0                 # 不合格式被丢弃的 blendshape 行（累计）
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
        # 头显（受试者）界面语言：实验运行中用开始时锁定的值，空闲 / 手动时用当前流程的 headset_lang
        # （与操作员网页语言、旧面板的 stimulus_control.lang 无关，见 protocol.py）
        s["lang"] = (_run_private.get("lang") if _state["mode"] == "sequence" else "") or protocol.headset_lang()
        # 头显语音提示（protocol.headset_voice）：同上，运行中用开始时锁定的值（头显只在 sequence 模式念）
        s["voice"] = bool(_run_private.get("voice")) if _state["mode"] == "sequence" else protocol.headset_voice()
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
    """后端最近 5 秒实收（通过校验）的 blendshape 行速率。"""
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
        rs = _recent_sensor()
        h["sensor_hz"] = rs["sensor_hz"]          # 后端按 sdk_ms 去重算的面部追踪更新率（最近 5 s；没有 sdk_ms 为 None）
        h["gaze_valid_frac"] = rs["eye_frac"]     # 最近 5 s blendshape 行里 eye_valid=1 的比例（旧 App 没有该列为 None）
        h["bound_instance"] = _bound_inst if _state["mode"] == "sequence" else ""
        now = _now_ms()
        h["foreign_instances"] = [{"instance_id": k, "age_s": round((now - v["ts_ms"]) / 1000, 1), "via": v.get("via", "")}
                                  for k, v in _foreign.items() if now - v["ts_ms"] < 60000]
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
    v3（规格 C）：ctrl_r / ctrl_l / ctrl_*_batt（手柄）、os_version / device_model / build_rev、fea_sensor_hz。
    实例绑定（规格 H）：运行中别的实例的回报（绑定实例 3 s 内回报过）只记在线信息（headset_status 的
    foreign_instances），不改 _hs / run 状态、不确认刺激，返回 {ok, foreign: true}。
    """
    with _LOCK:
        now = _now_ms()
        if not _accept_instance(_conv("str", body.get("instance_id")), "status", now, body):
            return {"ok": True, "foreign": True}
        _apply_report(body, now)
    return {"ok": True}


def _apply_report(body: dict, now: int, ts_ms: int | None = None) -> None:
    """把一次状态回报写进 _hs 并处理确认 / 焦点 / 事件（调用方持锁）。ts_ms：回报到达的时刻（缺省 now；
    改绑时重放外来实例最近一次回报用它，在线判断按真正收到的时刻算）。"""
    global _counting, _resume_t, _stim_onset_ms, _onset_src, _absent_since
    prev_inst, prev_tr, prev_drop = _hs["instance_id"], _hs["transport"], _hs["dropped"]
    ck = body.get("cached_keys")
    _hs.update({
        "stimulus_id": str(body.get("stimulus_id") or ""),
        "state": str(body.get("state") or ""),
        "position_s": _conv("float", body.get("position_s")) or 0.0,
        "cached_ids": [str(x) for x in (body.get("cached_ids") or [])][:2000],
        "cached_keys": [str(x) for x in ck][:4000] if isinstance(ck, list) else None,
        "error": str(body.get("error") or "")[:300],
        "ts_ms": now if ts_ms is None else ts_ms,
        "clock_offset_ms": _conv("int", body.get("clock_offset_ms")),
        "fea_ok": body.get("fea_ok"),
        "kind": str(body.get("kind") or ""),
    })
    for k, t in _HS_NEW_FIELDS.items():
        _hs[k] = _conv(t, body.get(k))
    for k in ("ctrl_r_batt", "ctrl_l_batt"):           # 0–100 或 null
        if _hs[k] is not None and not 0 <= _hs[k] <= 100:
            _hs[k] = None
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
    drop = _hs["dropped"]
    if (isinstance(prev_drop, int) and isinstance(drop, int) and drop > prev_drop
            and (not prev_inst or not inst or inst == prev_inst)):
        # 头显积压超上限丢掉的 blendshape 行（App 重启后计数从 0 重来，不算）
        if _event("fea_dropped", detail=f"+{drop - prev_drop} total={drop}"):
            hm = _run_private.get("headset")
            if isinstance(hm, dict):            # meta.headset.dropped_total：本场累计（各实例的增量之和）
                hm["dropped_total"] = int(hm.get("dropped_total") or 0) + (drop - prev_drop)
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
        # onset_ms：后端崩溃重启后由 mark_orphaned_sessions 据此重建 stimulus.csv 行（A5）
        _event("ack", detail=f"{_hs['state']} onset={src} onset_ms={onset}")
        _bump()
    else:
        _check_late_ack()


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
        # 操作员强制越过 app_unfocused（_forced_skip，焦点误报时才会这么做）：头显真正回到焦点之前不再开新的失焦区间，
        # 否则之后每个试次都与这段「失焦」重叠 → 全部 interrupted 并重排（审查 2026-11-26）
        if not _unfocus_since and "app_unfocused" not in _forced_skip:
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


def _close_unfocus_forced(why: str) -> None:
    """强制越过 app_unfocused 时（调用方持锁）：把还开着的失焦区间在此刻收尾，之后到头显真正回到焦点前不再记失焦
    （_note_focus 看 _forced_skip）。写 focus 事件 "ignored <why> dur_ms=<n>"。"""
    global _unfocus_since
    now = _now_ms()
    dur = 0
    if _unfocus_since:
        dur = max(0, now - _unfocus_since)
        _unfocus_iv.append((_unfocus_since, now))
        del _unfocus_iv[:-500]
        _unfocus_since = 0
    _event("focus", detail=f"ignored {why} dur_ms={dur}")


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
    _event("ack_late", detail=f"{_hs['state']} after_{'timeout' if it['ack_timed_out'] else it['stim_outcome']}"
                              f" onset_ms={_now_ms()}", stim=it["stimulus"])


def _note_headset_meta() -> None:
    """运行中把头显信息汇总进 meta.headset（instance_ids 累积，其余取最新的非空值）。"""
    h = _run_private.get("headset")
    if h is None or _state["mode"] != "sequence":
        return
    for k in ("app_version", "display_hz", "ft_src", "transport", "backend_url", "os_version", "device_model",
              "build_rev"):
        if _hs.get(k) not in (None, ""):
            h[k] = _hs[k]
    if _hs.get("fea_sensor_hz") is not None:     # 头显侧统计的 sdk_ms 更新率（最新值）；后端自己算的见 meta.fea_sensor_hz
        h["sensor_hz"] = _hs["fea_sensor_hz"]
    inst = _hs.get("instance_id")
    if inst and inst not in h["instance_ids"]:
        h["instance_ids"].append(inst)


# ── 实例绑定（规格 H）────────────────────────────────────────────────
def _accept_instance(inst: str, via: str, now: int, body: dict | None = None) -> bool:
    """运行中收到 instance=inst 的 blendshape 批次 / 状态 / 评分 / 打点（via = fea / status / rating / event）能不能收（调用方持锁）。

    不在运行、或请求没带实例（旧 App；评分 / 打点目前都不带）→ 收。还没绑定 → 绑定它。是绑定实例 → 收
    （状态回报刷新 _bound_seen_ms）。别的实例：绑定实例 3 s 内回报过 → 拒绝（记进 _foreign，写 foreign_instance
    事件，同一实例 10 s 内只写一次）；否则视为 App 重启，改绑到它（app_restart 事件照旧由状态回报写）。
    """
    global _bound_inst, _bound_seen_ms
    if _state["mode"] != "sequence" or not _state.get("run") or not inst:
        return True
    if not _bound_inst:
        _bound_inst, _bound_seen_ms = inst, now
        return True
    if inst == _bound_inst:
        if via == "status":
            _bound_seen_ms = now
        return True
    if now - _bound_seen_ms < HEADSET_ONLINE_S * 1000:
        f = _foreign.setdefault(inst, {"evt_ms": 0})
        f.update(ts_ms=now, via=via)
        if via == "status" and body is not None:
            f["body"], f["status_ms"] = body, now
        if now - f["evt_ms"] >= FOREIGN_EVENT_GAP_MS:
            f["evt_ms"] = now
            _event("foreign_instance", detail=f"{inst} via={via} bound={_bound_inst}")
        return False
    _rebind(inst, now)
    return True


def _rebind(inst: str, now: int) -> None:
    """绑定实例离线 ≥ 3 s 后出现的新实例 = App 重启：改绑，并重置掉线判断的起算点（新实例的 blendshape 要过一两秒
    才能收齐，不能马上判 fea_stalled / headset_offline）。调用方持锁。"""
    global _bound_inst, _bound_seen_ms, _live_ref_ms
    logger.info("头显实例改绑 %s -> %s（原实例离线 ≥ %.0f s）", _bound_inst, inst, HEADSET_ONLINE_S)
    _bound_inst, _bound_seen_ms = inst, now
    _foreign.pop(inst, None)
    _live_ref_ms = now


def _adopt_waiting_instance(now: int) -> bool:
    """_liveness_problem 判 headset_offline 之前（调用方持锁）：绑定实例已离线 ≥ 3 s、而另一个实例 1.5 s 内回报过
    （App 刚重启，新实例一直在回报但被当成外来实例拒绝）→ 改绑到它并重放它最近一次状态回报（确认 / 在线信息
    立即生效），不判掉线。返回是否改绑了。"""
    if not _bound_inst or now - _bound_seen_ms < HEADSET_ONLINE_S * 1000:
        return False
    cands = [(v.get("status_ms") or 0, k) for k, v in _foreign.items() if v.get("body") is not None
             and now - (v.get("status_ms") or 0) <= 1500]
    if not cands:
        return False
    ts, inst = max(cands)
    body = _foreign[inst]["body"]
    _rebind(inst, now)
    _apply_report(body, now, ts_ms=ts)
    return True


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


def _note_pause_reason(reason: str) -> None:
    """记下当前这次暂停的原因（调用方持锁）；刺激阶段里的还记进当前试次的 _pause_reasons。"""
    _pause_reasons_cur.add(reason)
    it = _cur_item
    if (it is not None and _state["mode"] == "sequence" and _state["phase"] == "stimulus"
            and reason not in it["_pause_reasons"]):
        it["_pause_reasons"].append(reason)


def _set_paused(paused: bool, auto_reason: str = "", forced: bool = False, src: str = "") -> bool:
    """暂停 / 继续（调用方持锁）。auto_reason 非空 = 自动暂停。

    刺激呈现之后（已确认 onset）的暂停把当前试次记为 interrupted 并累计 paused_ms。
    等确认期间（头显还在加载，受试者还没看到）的暂停不算打断，也不算进确认超时；
    只记下这段暂停，确认到达时由 _note_ack_pauses 把与曝光重叠的部分（如有）补记为打断。
    表演 hold（phase=posed）里的暂停同样把当前 hold 记为 interrupted 并累计 paused_ms（_run_posed 据此补做）。
    继续时清空 auto_pause_reason，并重置掉线判断的起算点（给头显留出完整的阈值）。
    forced：操作员强制越过「继续」守卫（cmd_pause），resume 事件 detail 记 "<原因> forced"。
    src：继续的来源（单人模式受试者在头显里长按 = headset，见 _subject_resume），非空时 resume 事件 detail 末尾加 " src=<src>"。
    刺激阶段里的暂停把原因记进该试次的 _pause_reasons（_maybe_requeue：有 user_absent / subject_request 不重排）。
    继续时：这次暂停 ≥ rebaseline_after_pause_s 或其间出现过 user_absent → _rebaseline_pending（下一个注视前补静息）。
    """
    global _accum_s, _counting, _resume_t, _ack_wait_t, _pause_mono, _run_paused_s, _live_ref_ms
    global _rebaseline_pending, _pause_reasons_cur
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
        _pause_reasons_cur = set()
        _note_pause_reason(auto_reason or "manual")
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
        thr = float(((_state.get("run") or {}).get("settings") or {}).get("rebaseline_after_pause_s") or 0)
        if (_state["mode"] == "sequence" and thr > 0
                and (dur >= thr or "user_absent" in _pause_reasons_cur)):
            _rebaseline_pending = True
        _pause_reasons_cur = set()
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
            if prev == "app_unfocused":
                _close_unfocus_forced("forced_resume")
        detail = f"{prev} forced".strip() if forced else prev
        _event("resume", detail=f"{detail} src={src}".strip() if src else detail)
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


def cmd_stop(reason: str = "operator", note: str = "") -> dict:
    """停止。实验运行中（B1）：reason ∈ STOP_REASONS（缺省 operator），note ≤ 500 字；写 stop 事件
    （detail = "reason=<r>[ note=<n>]"）与 meta.stop_reason / stop_note，立即结束（不做结束静息 / 表演 / 结束刺激），
    收尾后阶段为 done、end_status=stopped（_seq_loop 的 finally）。手动模式：回到 idle（行为不变）。"""
    reason = str(reason or "").strip() or "operator"
    if reason not in STOP_REASONS:
        raise ValueError("reason 只能是 " + " / ".join(STOP_REASONS))
    note = " ".join(str(note or "").split())[:500]
    if _state["mode"] == "sequence":
        with _LOCK:
            if _state["mode"] == "sequence" and not _seq_stop.is_set():
                _run_private["stop_reason"] = reason
                _run_private["stop_note"] = note
                _event("stop", detail=f"reason={reason}" + (f" note={note}" if note else ""))
            _seq_stop.set()
        t = _seq_thread
        if t is not None:
            t.join(timeout=3)
        with _LOCK:
            if _state["mode"] == "sequence" and (t is None or not t.is_alive()):
                # 线程已经没了但状态没收尾（不应发生）：兜底回到 done / stopped
                _state["mode"] = "idle"
                _state["paused"] = False
                _state["auto_pause_reason"] = ""
                _state["end_status"] = "stopped"
                _state["end_reason"] = _run_private.get("stop_reason", "")
                _enter_phase("done", None, None)
        return state()        # 线程还在收尾（等迟到 blendshape 算覆盖率）时由它自己切到 done
    with _LOCK:
        _state["mode"] = "idle"
        _state["paused"] = False
        _state["auto_pause_reason"] = ""
        _enter_phase("idle", None, None)
    return state()


def _library_scene_stims(line: str) -> list:
    """刺激库里每个场景（scenes.json 全部，含练习 / 结束专用的 S21、S22）选定那张全景在 line 上的刺激：
    有媒体（url）、该对没被剔除（qc=reject）的。不过 pair_gate（视频复核等门槛只管能不能开始实验，不管缓存）。"""
    out = []
    for sc in scenes.list_scenes():
        pid = (sc.get("selected") or {}).get("pair_id")
        if not pid or (library.read_meta(pid) or {}).get("qc") == "reject":
            continue
        st = catalog.get_stimulus(f"{pid}:{line}")
        if st and st.get("url"):
            out.append({**st, "scene_id": sc["id"]})
    return out


def _with_library(stims: list) -> list:
    """预缓存 'all' = 当前流程的刺激在前，再接上刺激库里其余场景（同一条线）选定的刺激（2026-12-04 用户要求
    「将全部的场景缓存到头显中」：每场随机抽场景、改流程换场景时都不用现下载）。头显按列表顺序下载，所以本场
    要用的先下完；开始前检查的 cache 项只核对本场的播放列表，库里其余场景没下完不挡开始。实验运行中预缓存列表
    换成本场剩下的试次（_prefetch_list），不会和播放抢带宽。"""
    stims = list(stims)
    try:
        line = protocol.get().get("line") or "image"
        have = {s["id"] for s in stims}
        stims += [s for s in _library_scene_stims(line) if s["id"] not in have]
    except Exception:                       # noqa: BLE001 —— 补不上库里的场景就只缓存本流程的
        logger.exception("预缓存：读取刺激库全部场景失败")
    return stims


def _prefetch_stims(all_: bool, ids: list, items: list | None = None) -> list:
    """预缓存列表的当前内容。all_：当前流程要用到的全部刺激（items 不给时现解析），后面接上刺激库里其余场景
    选定的刺激（_with_library）；流程一个都解析不出时退回库里全部未剔除的。否则按 ids 逐个重新查 catalog
    （拿当前的 url / sha）。"""
    if all_:
        stims = items if items is not None else protocol.resolve()["items"]
        if not stims:
            return [s for m in library.list_pairs() if m.get("qc") != "reject" for s in m["stimuli"]]
        return _with_library(stims)
    return [s for s in (catalog.get_stimulus(i) for i in ids) if s]


def set_prefetch(ids) -> dict:
    """手动模式的预缓存列表；'all' = 当前流程要用到的全部刺激 + 刺激库里其余场景选定的刺激（_with_library；
    流程有问题时退回库里全部未剔除的）。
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
            stims = _with_library(stims)    # 再接上刺激库里其余场景（2026-12-04）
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
    """受试者 ID 的归一键：小写 → 切成连续字母段 / 连续数字段（其它字符都是分隔符）→ 数字段去前导零（全零留 "0"）
    → 用 "_" 连接（p1 / P01 / p-01 → "p_1"；P1-2 → "p_1_2" ≠ P12 → "p_12"，审查 2026-11-26）。
    与 safe_io.norm_subject、compare._norm_subject、DataSet/MyDataSet/capture_io.py 的 _norm_subject、
    withdraw_subject.py 的 norm_subject 是同一规则（后端不能 import DataSet 下的脚本），改一处同步其余。"""
    toks = re.findall(r"[a-z]+|[0-9]+", str(sid or "").lower())
    return "_".join(t if t[0].isalpha() else (t.lstrip("0") or "0") for t in toks)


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
    main = [s for s in items if _cls(s) not in SIDE_CLASSES]
    n_scene = sum(1 for s in main if s.get("scene_id"))
    extra = len(main) - n_scene
    n_pr = sum(1 for s in items if _cls(s) == "practice")
    n_cl = sum(1 for s in items if _cls(s) == "closing")
    line = {"video": "视频线", "image": "图片线"}.get(p.get("line") or "", p.get("line") or "?")
    order = {"random": "每人随机", "balanced": "分块平衡"}.get(p.get("order") or "", "固定顺序")
    return (f"{line} · {n_scene} 个场景" + (f" + {extra} 个附加刺激" if extra else "")
            + (f" · 练习 {n_pr}" if n_pr else "") + (f" · 结束刺激 {n_cl}" if n_cl else "") + f" · {order}")


def _cls(s: dict) -> str:
    """刺激 / 试次的 trial_class（缺省 immersive）。s 可以是刺激对象或 _items 的一项。"""
    s = s.get("stimulus", s) if isinstance(s.get("stimulus"), dict) else s
    return s.get("trial_class") or "immersive"


def _prox_state() -> dict | None:
    """tools/quest.ps1 prox off|on 写的 PROX_STATE_PATH（<ROOT>/QuestProScene/Logs/prox_state.json）：
    {"state": "off"|"on", "serial": str, "ts_ms": int}。没有 / 读不出返回 None（PowerShell 5.1 可能带 BOM）。"""
    try:
        v = json.loads(PROX_STATE_PATH.read_text(encoding="utf-8-sig"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _fmt_local_ms(ms) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(int(ms) / 1000))
    except (TypeError, ValueError, OverflowError, OSError):
        return "时间未知"


def _lvl(formal: bool) -> str:
    """formal 会话 error、其余 warn 的检查项的级别（规格 D：pilot / norming 只警告不阻止）。"""
    return "error" if formal else "warn"


def _preflight_checks(subject_id: str, playlist: list, problems: list, sessions: list,
                      subject_hidden: bool = False, proto_desc: str = "", purpose: str = "formal",
                      subject_info: dict | None = None, est_upper_s=None, release: str = "",
                      kind: str = "protocol", resume: bool = False, exposures=None, q_required=None,
                      solo: bool = False) -> list:
    """约定 2.3 的检查，顺序与 key 固定：online, app, ft_perm, ft_src, fea_hz, clock, user_present, cache,
    protocol, trials, subject_reuse, battery, et_perm，之后追加 app_focus, generator, prox（C3），
    再追加规格 v3 D 的 disk, controllers, gaze, consent, screening, checklist, auth, backend_rev,
    stimulus_release, video_review, backup, q_pre，再追加单人模式的 solo（2026-12-03）。

    solo：单人模式。佩戴相关的项（SOLO_DEFERRED）不通过时推迟到读完指导语之后核对（_solo_defer：记为通过，
    带 deferred="headset"）；online 只在头显 30 min 内回报过时推迟。

    purpose：formal 时 battery / prox / subject_reuse（有曝光）/ controllers（两只都没连）/ consent / screening /
    checklist / video_review 是 error 级；pilot / norming 只是 warn（consent 不检查）。各项 level = 不通过时的级别
    （通过的项给本 purpose 下最严的级别）。
    subject_info：start body 里清洗过的 subject_info（clean_subject_info）；None = GET /preflight（看不到开始表单）：
    consent / screening / checklist 记为通过并带 deferred=true，开始时按 body 再查。
    subject_hidden：未登录调用方，subject_reuse / q_pre 不检查，backup 只给场数不列会话名。
    proto_desc：protocol 项说明线 / 场景数 / 顺序。
    est_upper_s：本场预计上限时长（battery 项）；release：本场的 stimulus_release；resume：续跑（subject_reuse 不按曝光拦）；
    exposures：该受试者以前的曝光（Counter）；q_required：流程的 questionnaires_required。
    """
    formal = purpose == "formal"
    with _LOCK:
        hs = dict(_hs)
        cached_ids = list(_hs["cached_ids"])
        cached_keys = None if _hs["cached_keys"] is None else list(_hs["cached_keys"])
        recv = _fea_hz()
        sens = _recent_sensor()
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

    # fea_hz：原规则（头显实测与后端实收取小）+ 有 sdk_ms 时面部追踪真正的更新率（sdk_ms 去重）≥ 20 Hz
    hz_hs = hs["fea_hz"]
    hz = recv if hz_hs is None else min(float(hz_hs), recv)
    shz, shz_src = sens["sensor_hz"], "后端按 sdk_ms 去重"
    if shz is None and hs.get("fea_sensor_hz") is not None and recv:
        shz, shz_src = round(float(hs["fea_sensor_hz"]), 1), "头显统计"
    fea_ok = hz >= MIN_FEA_HZ and (shz is None or shz >= MIN_SENSOR_HZ)
    out.append(_check("fea_hz", "error", fea_ok,
                      f"blendshape 采样率：头显 {'-' if hz_hs is None else round(hz_hs, 1)} Hz，后端实收 {recv} Hz"
                      f"（要求 ≥ {MIN_FEA_HZ:.0f} Hz）"
                      + (f"；面部追踪更新率 {shz} Hz（{shz_src}，要求 ≥ {MIN_SENSOR_HZ:.0f} Hz）" if shz is not None else "")
                      + ("：面部追踪在重复发旧帧（传感器冻结），检查头显是否戴好、重启 App"
                         if shz is not None and shz < MIN_SENSOR_HZ and hz >= MIN_FEA_HZ else "")))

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

    # 每场抽场景（sample_per_condition）时按抽到的个数报：GET 预检传的是全部场景，开始时传的是已抽好的列表
    # （sample_items 幂等，再抽一次不变）。以前这里报场景池大小（48），受试者实际只做 8 个（2026-12-04）
    n = protocol.n_rated_trials(protocol.sample_items(playlist, protocol.get()) if kind == "protocol" else playlist)
    out.append(_check("trials", "warn", n >= protocol.MIN_TRIALS,
                      f"计划 {n} 个需评分试次（建议 ≥ {protocol.MIN_TRIALS}）"))

    out.append(_reuse_check(subject_id, sessions, subject_hidden, formal, resume, exposures))
    out.append(_battery_check(hs, formal, est_upper_s))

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
        out.append(_check("prox", _lvl(formal), False,
                          f"距离传感器已被 quest.ps1 prox off 停用（{_fmt_local_ms(ps.get('ts_ms'))}）："
                          "摘下头显不会触发 user_absent；正式采集前运行 quest.ps1 prox on（头显重启过则已自动恢复）"))
    elif ps:
        out.append(_check("prox", _lvl(formal), True,
                          f"距离传感器正常（quest.ps1 prox on，{_fmt_local_ms(ps.get('ts_ms'))}）"))
    else:
        out.append(_check("prox", _lvl(formal), True, "距离传感器状态未记录（没用过 quest.ps1 prox off）"))

    # ── 规格 v3 D 追加 ──
    out.append(_disk_check())
    handed = str((subject_info or {}).get("handedness") or "right")
    out.append(_controllers_check(hs, formal, handed))
    out.append(_gaze_check(sens, recv))
    out += _consent_checks(subject_info, formal)
    out.append(_auth_check())
    out.append(_backend_rev_check(formal))
    out.append(_release_check(release, playlist, formal, kind))
    out.append(_video_review_check(playlist, formal))
    out.append(_backup_check(subject_hidden))
    out.append(_q_pre_check(subject_id, formal, subject_hidden, q_required))
    if solo:
        out = [_solo_defer(c, hs, age) for c in out]
    out.append(_solo_check(solo, playlist))
    return out


def _solo_defer(c: dict, hs: dict, age) -> dict:
    """单人模式：佩戴相关的项（SOLO_DEFERRED）不通过时推迟到读完指导语之后的佩戴核对（_run_solo_gate）——
    开始时受试者本人在电脑前，头显摘着、App 多半已休眠。记为通过并带 deferred="headset"。
    例外：online 只在头显 30 min 内回报过时推迟（从没回报过 = App 没装 / 没启动，照样不通过）；
    controllers 只推迟「两只都没连」（手柄休眠），电量低 / 惯用手没连照样提示。"""
    if c["ok"] or c["key"] not in SOLO_DEFERRED:
        return c
    if c["key"] == "online" and (age is None or age >= SOLO_ONLINE_GRACE_S):
        return c
    if c["key"] == "controllers" and (hs.get("ctrl_r") is True or hs.get("ctrl_l") is True):
        return c
    return {**c, "ok": True, "deferred": "headset", "msg": "单人模式：戴上头显、读完指导语后再核对——" + c["msg"]}


def _solo_check(solo: bool, playlist: list) -> dict:
    """solo（warn）：非单人模式恒通过；单人模式提醒没有实验员时做不到的事，流程含伦理等级 2 的刺激时不通过。"""
    if not solo:
        return _check("solo", "warn", True, "有实验员在场（非单人模式）")
    msg = ("单人模式：受试者自己在头显里读完指导语即开始，暂停后长按扳机继续；"
           "休息时没人问 FMS，结束后在网页补问卷")
    tier2 = sorted({x["id"] for x in playlist if int(x.get("ethics_tier") or 0) >= 2})
    if tier2:
        return _check("solo", "warn", False, msg + "；流程含伦理等级 2 的刺激（" + "、".join(tier2[:5])
                      + "），没有实验员在场时不宜使用")
    return _check("solo", "warn", True, msg)


def _reuse_check(subject_id: str, sessions: list, hidden: bool, formal: bool, resume: bool, exposures) -> dict:
    """subject_reuse：formal 的新会话且该受试者以前看过刺激（任何会话的曝光，A5）→ error（可强制，记 forced_checks）；
    已有会话 / 相近 ID（p1 / p01）→ warn；续跑不按曝光拦（曝光沿续跑链累计，attempt 照常递增）。"""
    if not subject_id:
        return _check("subject_reuse", "warn", True, "还没填受试者 ID")
    why = _withdrawn_block(subject_id)            # 撤回名单（审查 2026-11-26）：未登录时不说是谁撤回了
    if why:
        return _check("subject_reuse", "error", False, "该受试者 ID 不能使用（登录后查看原因）" if hidden else why)
    if hidden:
        return _check("subject_reuse", "warn", False, "未登录：没有检查该受试者 ID 是否已有会话（登录后可见）")
    near = _near_subjects(subject_id)
    n_exp = sum(1 for v in (exposures or {}).values() if v)
    if resume:
        return _check("subject_reuse", "warn", True,
                      f"续跑：受试者 {subject_id} 已有 {len(sessions)} 场会话、看过 {n_exp} 个刺激（attempt 按续跑链累计）")
    msg = (f"受试者 {subject_id} 还没有会话" if not sessions
           else f"受试者 {subject_id} 已有 {len(sessions)} 场会话（{sessions[-1]}…）：确认不是换了人还用旧 ID")
    if n_exp:
        msg += f"；已看过 {n_exp} 个刺激（新会话里这些刺激的 attempt 从已看次数 + 1 起，不算可用试次）"
    if near:
        msg += f"；已有相近 ID {' / '.join(near[:5])}：确认是不是同一人"
    if formal and n_exp:
        return _check("subject_reuse", "error", False,
                      msg + "：正式会话不能给看过刺激的受试者重做（中断的会话请用「续跑」；确需新开请强制开始）")
    ok = not sessions and not near
    return _check("subject_reuse", "warn" if not ok else _lvl(formal), ok, msg)


def _battery_check(hs: dict, formal: bool, est_upper_s) -> dict:
    """battery：电量 ≥ 15 + 1.2 × 本场预计上限分钟（%，最多 95），或正在充电 / 已充满。formal error，其余 warn。"""
    bat, bst = hs["battery"], hs["battery_state"] or ""
    charging = bst in ("Charging", "Full")
    up_min = max(0.0, float(est_upper_s or 0)) / 60
    need = min(BATT_CAP_PCT, BATT_BASE_PCT + BATT_PER_MIN * up_min)
    ok = charging or (bat is not None and bat >= 0 and bat * 100 >= need - 1e-9)
    if bat is None or bat < 0:
        msg = f"电量未知（{bst or '未回报'}）"
    else:
        msg = f"电量 {bat * 100:.0f}%" + ("（充电中）" if charging else "")
    msg += f"；本场预计最长约 {up_min:.0f} 分钟，需要 ≥ {need:.0f}%"
    if not ok:
        msg += "：请先充电或接上充电线"
    return _check("battery", _lvl(formal), ok, msg)


def _disk_check() -> dict:
    """disk：CAPTURE_DIR 所在盘剩余 < 2 GB → error，< 20 GB → warn。"""
    p = config.CAPTURE_DIR
    try:
        while not p.exists() and p.parent != p:
            p = p.parent
        free = shutil.disk_usage(str(p)).free / 1024 ** 3
    except OSError as e:
        return _check("disk", "warn", False, f"读不到数据盘剩余空间：{e}")
    if free < DISK_ERROR_GB:
        return _check("disk", "error", False,
                      f"数据盘只剩 {free:.1f} GB（< {DISK_ERROR_GB:g} GB）：先清理或换盘，否则采集中途会写不进")
    if free < DISK_WARN_GB:
        return _check("disk", "warn", False, f"数据盘剩余 {free:.1f} GB（< {DISK_WARN_GB:g} GB）：尽快清理")
    return _check("disk", "error", True, f"数据盘剩余 {free:.0f} GB")


def _controllers_check(hs: dict, formal: bool, handedness: str) -> dict:
    """controllers：新 App 回报了 ctrl_r / ctrl_l 时——两只都没连 → error（formal）/ warn；惯用手（left 看左手，
    right / ambi / 空看右手）没连 → warn；任一已连接手柄电量 < 20 % → warn。旧 App 不报 → 通过并注明。"""
    r, l = hs.get("ctrl_r"), hs.get("ctrl_l")
    if r is None and l is None:
        return _check("controllers", _lvl(formal), True, "旧版 App 不回报手柄状态（未检查）")
    names = {"right": "右手柄", "left": "左手柄"}
    conn = {"right": r is True, "left": l is True}
    bat = {"right": hs.get("ctrl_r_batt"), "left": hs.get("ctrl_l_batt")}
    desc = "，".join(f"{names[s]}" + (("已连接" + (f" {bat[s]}%" if bat[s] is not None else "")) if conn[s] else "未连接")
                    for s in ("right", "left"))
    if not conn["right"] and not conn["left"]:
        return _check("controllers", _lvl(formal), False,
                      f"两只手柄都没连接（{desc}）：受试者要用手柄自评、长按 B / Y 暂停")
    dom = "left" if handedness == "left" else "right"
    warns = []
    if not conn[dom]:
        warns.append(f"惯用手的{names[dom]}没连接")
    low = [f"{names[s]} {bat[s]}%" for s in ("right", "left")
           if conn[s] and bat[s] is not None and bat[s] < CTRL_BATT_MIN]
    if low:
        warns.append(f"手柄电量低（{'、'.join(low)}，< {CTRL_BATT_MIN}%）：换电池")
    if warns:
        return _check("controllers", "warn", False, "；".join(warns) + f"（{desc}）")
    return _check("controllers", _lvl(formal), True, desc)


def _gaze_check(sens: dict, recv: float) -> dict:
    """gaze（warn）：最近 5 s blendshape 行里 eye_valid=1 的比例 ≥ 0.8。没有 blendshape → 不判（由 fea_hz 报）；旧 App 没有该列 → 通过。"""
    frac = sens.get("eye_frac")
    if not recv:
        return _check("gaze", "warn", True, "没有 blendshape，不判眼动（见 fea_hz 项）")
    if frac is None:
        return _check("gaze", "warn", True, "blendshape 没有 eye_valid（旧版 App），未检查眼动")
    ok = frac >= GAZE_MIN_FRAC
    return _check("gaze", "warn", ok, f"最近 5 s 眼动有效 {frac * 100:.0f}%（要求 ≥ {GAZE_MIN_FRAC * 100:.0f}%）"
                  + ("" if ok else "：眼动无效——没做眼动校准或没戴好"))


def _consent_checks(si: dict | None, formal: bool) -> list:
    """consent / screening / checklist（规格 D / E）。si = clean_subject_info 的结果；None（GET /preflight 看不到开始表单）
    → 三项记为通过并带 deferred=true（网页按表单自己算，开始时按 body 再查）。
    consent：formal 时要 consent.general == true 且 consent.version 非空（error）；其余不检查。
    screening：7 项都为 true；checklist：必做 5 项都 done。formal error，其余 warn。"""
    keys = ("consent", "screening", "checklist")
    if si is None:
        note = "开始时按开始表单（subject_info）检查"
        return [{**_check(k, _lvl(formal), True, note), "deferred": True}
                for k in keys]
    c = si.get("consent") if isinstance(si.get("consent"), dict) else {}
    general = c.get("general") is True
    ver = str(c.get("version") or "").strip()
    out = []
    if formal:
        ok = general and bool(ver)
        out.append(_check("consent", "error", ok,
                          f"知情同意已签（同意书版本 {ver}）" if ok
                          else ("没有勾选「一般同意」（知情同意书签署后再开始）" if not general
                                else "没填同意书版本（consent.version）")))
    else:
        out.append(_check("consent", "warn", True,
                          "非正式会话不检查知情同意" + ("（已勾选一般同意）" if general else "")))
    scr = si.get("screening") if isinstance(si.get("screening"), dict) else {}
    miss = [k for k in SCREENING_KEYS if scr.get(k) is not True]
    out.append(_check("screening", _lvl(formal), not miss,
                      "筛查 7 项都已确认" if not miss else f"筛查有 {len(miss)} 项没确认：" + "、".join(miss)))
    ck = si.get("checklist") if isinstance(si.get("checklist"), dict) else {}
    miss = [k for k in CHECKLIST_REQUIRED if not (isinstance(ck.get(k), dict) and ck[k].get("done") is True)]
    out.append(_check("checklist", _lvl(formal), not miss,
                      "开始前清单的必做项都已完成" if not miss else "开始前清单未完成：" + "、".join(miss)))
    return out


def _auth_check() -> dict:
    """auth（warn）：网站登录没启用（conf.ini [auth] password 为空）。懒加载 use_web.auth（只读配置）。"""
    try:
        from ..use_web import auth
        enabled = bool(auth.is_enabled())
    except Exception:               # noqa: BLE001
        return _check("auth", "warn", True, "读不到登录设置（未检查）")
    return _check("auth", "warn", enabled, "网站已启用登录密码" if enabled
                  else "未设登录密码：能访问 9500 端口的人都能看到受试者信息")


def _git_dirty():
    """git status --porcelain 的改动路径（忽略 GIT_DIRTY_IGNORE 下的；缓存 10 s）；git 不可用为 None。"""
    now = time.monotonic()
    if _git_cache["t"] and now - _git_cache["t"] < 10:
        d = _git_cache["dirty"]
        return None if d is None else list(d)
    out = None
    try:
        r = subprocess.run(["git", "status", "--porcelain"], cwd=str(config.ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            out = []
            for ln in r.stdout.splitlines():
                path = ln[3:]
                if " -> " in path:
                    path = path.split(" -> ", 1)[1]
                path = path.strip().strip('"')
                if path and not path.startswith(GIT_DIRTY_IGNORE):
                    out.append(path)
    except (OSError, subprocess.SubprocessError, ValueError):
        out = None
    _git_cache.update(t=now, dirty=out)
    return None if out is None else list(out)


def _backend_rev_check(formal: bool) -> dict:
    """backend_rev：git 工作区有未提交改动（忽略 DataSet/ QuestProScene/Logs/ comfyui/）→ formal 时 warn。"""
    rev = _backend_rev() or "?"
    dirty = _git_dirty()
    if dirty is None:
        return _check("backend_rev", "warn", True, f"后端版本 {rev}（读不到 git 状态，未检查）")
    if not dirty:
        return _check("backend_rev", "warn", True, f"后端版本 {rev}，工作区没有未提交改动")
    msg = (f"后端版本 {rev}，工作区有 {len(dirty)} 处未提交改动（{'、'.join(dirty[:3])}"
           f"{'…' if len(dirty) > 3 else ''}）")
    if not formal:
        return _check("backend_rev", "warn", True, msg + "（非正式会话不要求）")
    return _check("backend_rev", "warn", False, msg + "：正式采集前先提交，meta 里的 backend_rev 才对得上代码")


def _release_rows(release: str):
    """冻结刺激集 manifest 的 (stimulus_id, sha) 集合；读不出为 None。"""
    try:
        man = library.release_manifest(release)
    except ValueError:
        return None
    if man is None:
        return None
    rows = []
    for k in ("items", "stimuli", "rows"):
        if isinstance(man.get(k), list):
            rows = [r for r in man[k] if isinstance(r, dict)]
            break
    return {(str(r.get("stimulus_id") or ""), str(r.get("sha") or "")) for r in rows}


def _release_check(release: str, playlist: list, formal: bool, kind: str = "protocol") -> dict:
    """stimulus_release：流程设了冻结版本 → 本场每个 (id, sha) 都要在 releases/<id>/manifest.json 里（error）；
    没设 → formal 时 warn「刺激集未冻结」。对比评定（compare）不检查。"""
    if kind == "compare":
        return _check("stimulus_release", "warn", True, "对比评定不检查刺激集冻结")
    if not release:
        return _check("stimulus_release", "warn", not formal,
                      "刺激集未冻结（流程的 stimulus_release 为空；用 DataSet/MyDataSet/freeze_stimuli.py 冻结）"
                      + ("" if formal else "（非正式会话不要求）"))
    keys = _release_rows(release)
    if keys is None:
        return _check("stimulus_release", "error", False, f"刺激集 {release} 的 manifest.json 不存在或读不出")
    ids = {k[0] for k in keys}
    bad, seen = [], set()
    for s in playlist:
        sid, sha = str(s.get("id") or ""), str(s.get("sha") or "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        if (sid, sha) in keys or (not sha and sid in ids):
            continue
        bad.append(f"{sid}（{'文件已变' if sid in ids else '不在该版本里'}）")
    if bad:
        return _check("stimulus_release", "error", False,
                      f"刺激集 {release}：{len(bad)} 个刺激与冻结版本不符：" + "、".join(bad[:5])
                      + ("…" if len(bad) > 5 else "") + "（重新冻结，或换回冻结时的刺激）")
    return _check("stimulus_release", "error", True, f"刺激集 {release}：本场 {len(seen)} 个刺激都与冻结版本一致")


def _video_review_check(playlist: list, formal: bool) -> dict:
    """video_review：本场任一视频刺激（"<pair>:video"）没有有效的「视频可用」人工复核（sha 与当前视频一致）→
    formal error；pilot / norming 只是 warn（与 ④ 的警告相同）。"""
    vids = {}
    for s in playlist:
        sid = str(s.get("id") or "")
        if s.get("line") == "video" and s.get("pair_id") and ":" in sid:
            vids.setdefault(sid, s["pair_id"])
    if not vids:
        return _check("video_review", _lvl(formal), True, "本场没有视频刺激")
    bad = []
    for sid, pid in vids.items():
        try:
            meta = library.read_meta(pid) or {}
        except ValueError:
            meta = {}
        rev = protocol.review_valid(meta)
        if not (rev and rev.get("verdict") == "ok"):
            bad.append(sid)
    if not bad:
        return _check("video_review", _lvl(formal), True, f"本场 {len(vids)} 个视频刺激都已人工复核「视频可用」")
    return _check("video_review", _lvl(formal), False,
                  f"{len(bad)}/{len(vids)} 个视频刺激没有有效的「视频可用」复核（{'、'.join(bad[:4])}"
                  f"{'…' if len(bad) > 4 else ''}）：在 ③ 逐个看过后点「视频可用」"
                  + ("" if formal else "（非正式会话只提示）"))


def _backup_check(hidden: bool = False) -> dict:
    """backup（warn）：有 done / stopped / aborted 的会话结束超过 2 h 仍没有备份记录（会话目录 backup.json）。
    要扫全部会话目录：扫描结果（没备份的会话列表 + 备份目标说明）缓存 60 s，消息每次按 hidden 现拼。
    hidden：未登录调用方（GET /preflight 的 redact_subject）——只给场数，不列「受试者/会话」名
    （否则任何能访问 9500 的人都能看到所有受试者 ID 与会话时刻）。"""
    now = time.monotonic()
    hit = _backup_cache["res"]
    if hit is None or now - _backup_cache["t"] >= 60:
        hit = _backup_scan()
        _backup_cache.update(t=now, res=hit)
    stale, tnote = hit
    if stale:
        names = "" if hidden else (f"（{'、'.join(stale[:3])}{'…' if len(stale) > 3 else ''}）")
        return _check("backup", "warn", False,
                      f"{len(stale)} 场结束超过 {BACKUP_STALE_S // 3600} 小时的会话还没有备份{names}"
                      + ("（登录后可见是哪些会话）" if hidden else "") + "：在 ⑥ 点「备份」" + tnote)
    return _check("backup", "warn", True, f"结束超过 {BACKUP_STALE_S // 3600} 小时的会话都有备份记录" + tnote)


def _backup_scan() -> tuple:
    """_backup_check 的扫描部分 → (没备份的「受试者/会话」列表（已排序）, 备份目标没配置时的说明)。"""
    try:
        from . import backup as _bk
        info = _bk.session_backup_info
        rv_fn = _bk._review_withdrawn
    except Exception:               # noqa: BLE001
        info = rv_fn = None
    rv_cache = {}

    def _review_withdrawn(subj_dir) -> bool:
        """审查 2026-11-26：该受试者某场会话 review.json 勾了 withdrawn——备份（backup._withdrawn_state）也跳过这样的
        受试者，这里不跳过的话开始前检查会永远列着它「没备份」。与 backup._review_withdrawn 同一判断（按受试者缓存）。"""
        k = subj_dir.name
        if k not in rv_cache:
            try:
                if rv_fn:
                    rv_cache[k] = bool(rv_fn(subj_dir))
                else:
                    rv_cache[k] = any(isinstance(rv, dict) and rv.get("withdrawn") is True
                                      for rv in (_read_json(rp) for rp in subj_dir.glob("*/review.json")))
            except Exception:       # noqa: BLE001
                rv_cache[k] = False
        return rv_cache[k]
    try:
        targets = list(config.backup_targets())
    except Exception:               # noqa: BLE001
        targets = list(getattr(config, "BACKUP_TARGETS", []) or [])
    now_ms = _now_ms()
    stale = []
    try:
        metas = list(config.CAPTURE_DIR.glob("*/*/meta.json"))
    except OSError:
        metas = []
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    for mp in metas:
        if mp.parent.parent.name.startswith("_"):
            continue
        if safe_io.withdrawn_match(reg, mp.parent.parent.name):
            continue                              # 备份本来就跳过撤回的受试者（backup._scan），这里不再报「没备份」
        m = _read_json(mp)
        if not m or m.get("source") != "stimlib" or m.get("status") not in ("done", "stopped", "aborted"):
            continue
        end = _num(m.get("ended_ms")) or _num(m.get("aborted_ms")) or _num(m.get("updated_ms"))
        if end is None or now_ms - end <= BACKUP_STALE_S * 1000:
            continue
        try:
            has = bool((info(mp.parent) or {}).get("ts_ms")) if info else (mp.parent / "backup.json").exists()
        except Exception:           # noqa: BLE001
            has = (mp.parent / "backup.json").exists()
        # 审查 2026-11-26：复核勾了 withdrawn 的受试者备份同样跳过，不算「没备份」（只在没备份时才读 review.json）
        if not has and not _review_withdrawn(mp.parent.parent):
            stale.append(f"{mp.parent.parent.name}/{mp.parent.name}")
    stale.sort()
    tnote = "" if targets else "；conf.ini [backup] targets 还没配置备份目标"
    return stale, tnote


def _q_pre_check(subject_id: str, formal: bool, hidden: bool, required) -> dict:
    """q_pre（formal 时 warn）：流程要求的前测问卷（questionnaires_required 里 pre: 开头的）在该受试者的
    Capture/<受试者>/questionnaires.json 里没有完整（complete）的条目。"""
    pre = [str(k) for k in (required or []) if str(k).startswith("pre:")]
    if not formal:
        return _check("q_pre", "warn", True, "非正式会话不要求前测问卷")
    if not pre:
        return _check("q_pre", "warn", True, "流程没有要求前测问卷")
    if not subject_id:
        return _check("q_pre", "warn", True, "还没填受试者 ID")
    if hidden:
        return _check("q_pre", "warn", False, "未登录：没有检查前测问卷（登录后可见）")
    try:
        from . import questionnaires
        miss = questionnaires.missing_required(subject_id, pre, phase="pre")
    except Exception as e:          # noqa: BLE001
        return _check("q_pre", "warn", False, f"读不到问卷记录：{e}")
    if miss:
        return _check("q_pre", "warn", False, "前测问卷还没录入完整：" + "、".join(miss) + "（⑥ 问卷录入）")
    return _check("q_pre", "warn", True, "前测问卷已录入：" + "、".join(pre))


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


_cb_cache: dict = {}


def _auto_cb_index_cached(subject_id: str, purpose: str = "formal") -> int:
    """_auto_cb_index 的 10 s 缓存（GET /preflight 每 2 秒一次，要读全部会话的 meta.json）。"""
    key = (subject_id.lower(), purpose)
    now = time.monotonic()
    hit = _cb_cache.get(key)
    if hit and now - hit[0] < 10:
        return hit[1]
    v = _auto_cb_index(subject_id, purpose)
    if len(_cb_cache) > 200:
        _cb_cache.clear()
    _cb_cache[key] = (now, v)
    return v


def preflight(subject_id: str = "", purpose: str = "formal", redact_subject: bool = False,
              subject_info: dict | None = None, resume_session: str = "", solo: bool = False) -> dict:
    """GET /api/stimlib/preflight：按当前 ④ 实验流程做开始前检查（网页每 2 秒调一次）。

    solo：网页勾了单人模式（佩戴相关的项推迟到头显里核对，见 _solo_defer）。

    purpose：formal（缺省）/ pilot / norming（规格 D：formal 时 consent / screening / checklist / battery / prox /
    subject_reuse / video_review 等是 error 级，其余只 warn）。
    redact_subject：开了登录、调用方没带会话 Cookie（tools/quest.ps1 status 没设 M1_PASSWORD 时）——
    不返回该受试者的已有会话（subject_sessions 为空），subject_reuse / q_pre 项记为「未检查」，cb_index 为 None。
    subject_info：可选，给了就按它判 consent / screening / checklist / controllers 的惯用手（GET 不带 → deferred）。
    resume_session：可选，续跑的会话 id（subject_reuse 不按曝光拦；GET 不带时按新会话判）。
    返回另带 purpose 与 cb_index（该受试者开始新会话时的自动值，_auto_cb_index）。
    """
    subject_id = str(subject_id or "").strip()
    if subject_id and not is_safe_id(subject_id):
        raise ValueError("受试者 ID 只能用字母、数字、_、-")
    purpose = str(purpose or "formal").strip().lower()
    if purpose not in PURPOSES:
        raise ValueError("purpose 只能是 formal / pilot / norming")
    si = clean_subject_info(subject_info) if subject_info is not None else None
    p = protocol.get()
    res = protocol.resolve(p)
    items = res["items"]
    refresh_prefetch(items)                 # 换了线 / 重新生成过：先把预缓存列表刷新成当前流程的 (id, sha)
    sessions = [] if redact_subject else _subject_sessions(subject_id)
    exposures = (collections.Counter() if redact_subject or not subject_id
                 else _subject_exposures(_subject_dir_name(subject_id)))
    est = res.get("estimate") or protocol.estimate_range(p, items)
    checks = _preflight_checks(subject_id, items, res["problems"], sessions, subject_hidden=redact_subject,
                               proto_desc=_protocol_desc(p, items), purpose=purpose, subject_info=si,
                               est_upper_s=est["upper_s"], release=str(p.get("stimulus_release") or ""),
                               resume=bool(str(resume_session or "").strip()), exposures=exposures,
                               q_required=p.get("questionnaires_required") or [], solo=bool(solo))
    return {"ok": not any(not c["ok"] and c["level"] == "error" for c in checks), "checks": checks,
            "subject_sessions": sessions, "planned_trials": protocol.n_rated_trials(protocol.sample_items(items, p)),
            "min_trials": protocol.MIN_TRIALS,
            "est_minutes": round(protocol.estimate_s(p, len(items), items) / 60, 1),
            "est_expected_minutes": round(est["expected_s"] / 60, 1),
            "est_upper_minutes": round(est["upper_s"] / 60, 1),
            "warnings": res.get("warnings", []), "purpose": purpose,
            "cb_index": None if redact_subject else _auto_cb_index_cached(subject_id, purpose)}


# ── subject_info（规格 E）────────────────────────────────────────────
def _si_int(name: str, v, lo: int, hi: int):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError(f"subject_info.{name} 必须是 {lo}–{hi} 的整数")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"subject_info.{name} 必须是 {lo}–{hi} 的整数")
    if not math.isfinite(f) or f != int(f) or not lo <= f <= hi:
        raise ValueError(f"subject_info.{name} 必须是 {lo}–{hi} 的整数（收到 {v}）")
    return int(f)


def _si_float(name: str, v, lo: float, hi: float):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError(f"subject_info.{name} 必须是 {lo:g}–{hi:g} 的数字")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"subject_info.{name} 必须是 {lo:g}–{hi:g} 的数字")
    if not math.isfinite(f) or not lo <= f <= hi:
        raise ValueError(f"subject_info.{name} 必须在 {lo:g}–{hi:g}（收到 {v}）")
    return round(f, 2)


def _si_bool(name: str, v, allow_none: bool = False):
    if v is None:
        return None if allow_none else False
    if not isinstance(v, bool):
        raise ValueError(f"subject_info.{name} 必须是 true / false" + (" / null" if allow_none else ""))
    return v


def _si_str(name: str, v, limit: int) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ValueError(f"subject_info.{name} 必须是字符串")
    v = v.strip()
    if len(v) > limit:
        raise ValueError(f"subject_info.{name} 不能超过 {limit} 字")
    return v


def clean_subject_info(raw) -> dict:
    """start body 的 subject_info → 白名单 + 类型 / 范围校验后的 dict（规格 E）。类型 / 范围不对 → ValueError
    （app.py 转 400，消息写明字段）；未知键丢弃。consent / screening / checklist 总是给出完整结构（缺的项为 false）；
    旧字段 consent_general：没给 consent 时当 consent.general 用；输出里总是写成 consent.general 的副本（旧读取方不变）。
    checklist 只收必做 5 项 + 可选 4 项，每项 {done: bool, ts_ms: int}（也接受 true / false 简写）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("subject_info 必须是对象")
    out: dict = {}
    for k, (lo, hi) in SI_INTS.items():
        out[k] = _si_int(k, raw.get(k), lo, hi)
    for k, (lo, hi) in SI_FLOATS.items():
        out[k] = _si_float(k, raw.get(k), lo, hi)
    for k, allowed in SI_ENUMS.items():
        v = raw.get(k)
        if v is None:
            v = ""
        if not isinstance(v, str):
            raise ValueError(f"subject_info.{k} 只能是 " + " / ".join(allowed) + " 或空")
        v = v.strip().lower()
        if v and v not in allowed:
            raise ValueError(f"subject_info.{k} 只能是 " + " / ".join(allowed) + f" 或空（收到 {v[:20]}）")
        out[k] = v
    for k in SI_TRIBOOLS:
        out[k] = _si_bool(k, None if raw.get(k) == "" else raw.get(k), allow_none=True)
    for k, limit in SI_STRS.items():
        out[k] = _si_str(k, raw.get(k), limit)

    c = raw.get("consent")
    if c is not None and not isinstance(c, dict):
        raise ValueError("subject_info.consent 必须是对象")
    c = c or {}
    consent = {k: _si_bool(f"consent.{k}", c.get(k)) for k in CONSENT_BOOLS}
    if "general" not in c and raw.get("consent_general") is not None:
        consent["general"] = _si_bool("consent_general", raw.get("consent_general"))
    consent["version"] = _si_str("consent.version", c.get("version"), 40)
    date = _si_str("consent.date", c.get("date"), 10)
    if date:
        try:
            time.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"subject_info.consent.date 必须是 YYYY-MM-DD 或空（收到 {date}）")
    consent["date"] = date
    out["consent"] = {k: consent[k] for k in ("general", "version", "date", "share_dataset", "secondary_use",
                                              "recontact")}

    s = raw.get("screening")
    if s is not None and not isinstance(s, dict):
        raise ValueError("subject_info.screening 必须是对象")
    out["screening"] = {k: _si_bool(f"screening.{k}", (s or {}).get(k)) for k in SCREENING_KEYS}

    ck = raw.get("checklist")
    if ck is not None and not isinstance(ck, dict):
        raise ValueError("subject_info.checklist 必须是对象")
    checklist = {}
    for k in CHECKLIST_REQUIRED + CHECKLIST_OPTIONAL:
        e = (ck or {}).get(k)
        if e is None:
            continue
        if isinstance(e, bool):
            checklist[k] = {"done": e, "ts_ms": 0}
            continue
        if not isinstance(e, dict):
            raise ValueError(f"subject_info.checklist.{k} 必须是 {{done, ts_ms}}")
        ts = e.get("ts_ms")
        if ts is None or ts == "":
            ts = 0
        if isinstance(ts, bool):
            raise ValueError(f"subject_info.checklist.{k}.ts_ms 必须是整数")
        try:
            ts = int(float(ts))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"subject_info.checklist.{k}.ts_ms 必须是整数")
        if ts < 0:
            raise ValueError(f"subject_info.checklist.{k}.ts_ms 不能是负数")
        checklist[k] = {"done": _si_bool(f"checklist.{k}.done", e.get("done")), "ts_ms": ts}
    out["checklist"] = checklist
    out["consent_general"] = out["consent"]["general"]
    return out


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


def _inherit_subject_info(cur: dict, subject_id: str, resume: str) -> dict:
    """续跑：网页刷新后表单是空的，本次没填的同意 / 筛查 / 其他字段沿用被续跑那场 meta.subject_info
    （否则正式续跑会因 consent 缺失被 capture_io 当 no_consent 跳过）。本次填了的优先；checklist 每场重做，不沿用。"""
    prev = (_read_meta(config.CAPTURE_DIR / subject_id / resume / "meta.json") or {}).get("subject_info")
    if not isinstance(prev, dict):
        return cur
    out = dict(cur)
    if not (cur.get("consent") or {}).get("general") and isinstance(prev.get("consent"), dict):
        out["consent"] = dict(prev["consent"])
        out["consent_general"] = bool(prev["consent"].get("general"))
    if not any((cur.get("screening") or {}).values()) and isinstance(prev.get("screening"), dict):
        out["screening"] = dict(prev["screening"])
    for k, v in prev.items():
        if k in ("consent", "consent_general", "screening", "checklist"):
            continue
        if out.get(k) in (None, "") and v not in (None, ""):
            out[k] = v
    return out


def _read_meta(path):
    """meta.json（读不出时退回 .bak：safe_io.read_json_with_bak，另一个模块还没提供时只读主文件）。"""
    fn = getattr(safe_io, "read_json_with_bak", None)
    if fn is not None:
        try:
            v = fn(path)
            return v if isinstance(v, dict) else None
        except Exception:               # noqa: BLE001
            return None
    return _read_json(path)


def _exposed_of(row: dict) -> bool:
    """stimulus.csv 一行算不算曝光：有 exposed 列看它；旧数据没有该列时 onset_src 不为 timeout 算曝光。"""
    v = row.get("exposed")
    if v not in (None, ""):
        return str(v).strip().lower() in ("1", "true")
    return (row.get("onset_src") or "") != "timeout"


def _session_exposures(d, stim_rows: list | None = None, events: list | None = None) -> collections.Counter:
    """一个会话目录里各刺激的曝光次数：stimulus.csv 的 exposed 行 + events.csv 里有 ack / ack_late 但没有对应
    (trial, stimulus_id) 行的（进程在试次中途死掉、还没写 stimulus.csv；A5）。"""
    stim_rows = _read_csv(d / "stimulus.csv") if stim_rows is None else stim_rows
    events = _read_csv(d / "events.csv") if events is None else events
    out = collections.Counter()
    have = set()
    for r in stim_rows:
        img = r.get("image_id") or ""
        if not img:
            continue
        have.add((str(r.get("trial") or ""), img))
        if _exposed_of(r):
            out[img] += 1
    seen = set()
    for e in events:
        if e.get("event") not in ("ack", "ack_late"):
            continue
        key = (str(e.get("trial") or ""), e.get("stimulus_id") or "")
        if key[1] and key not in have and key not in seen:
            seen.add(key)
            out[key[1]] += 1
    return out


def _subject_exposures(subject_id: str) -> collections.Counter:
    """该受试者以前全部会话（任何 purpose / kind，含 aborted）里各刺激的曝光次数（新会话的 attempt 从它 + 1 开始）。"""
    out = collections.Counter()
    if not subject_id or not is_safe_id(subject_id):
        return out
    d = config.CAPTURE_DIR / _subject_dir_name(subject_id)
    try:
        dirs = sorted(p.parent for p in d.glob("*/meta.json"))
    except OSError:
        return out
    for sd in dirs:
        out.update(_session_exposures(sd))
    return out


def _meta_purpose(m: dict) -> str:
    """会话用途：meta.purpose；v3 之前的会话按 pilot 标记（pilot → pilot，否则 formal）。"""
    p = str((m or {}).get("purpose") or "")
    if p in PURPOSES:
        return p
    return "pilot" if (m or {}).get("pilot") else "formal"


CB_PERIOD_DEFAULT = 4


def _cb_period() -> int:
    """cb_index 的轮换周期：当前流程各条件场景数的最小公倍数（protocol._assign_blocks 按 (j + cb + ci) mod k
    分块，k = 该条件场景数），取不到时用 4（5 个条件 × 4 个场景）。"""
    try:
        p = protocol.get()
        by_id = {x["id"]: x for x in scenes.list_scenes()}
        cnt = collections.Counter((by_id.get(sid) or {}).get("condition") for sid in (p.get("scene_ids") or []))
        cnt.pop(None, None)
        per = 1
        for k in cnt.values():
            per = per * k // math.gcd(per, k)
        return per if 1 <= per <= 60 else CB_PERIOD_DEFAULT
    except Exception:      # noqa: BLE001 —— 读不到流程时用缺省周期
        return CB_PERIOD_DEFAULT


def _auto_cb_index(subject_id: str, purpose: str = "formal") -> int:
    """cb_index 缺省值（审查 2026-11-26 改）：同一用途（formal / pilot / norming，按 _effective_purpose）的**其他**受试者
    （不含本人：同名不分大小写、或归一键相同的 p1 / p01 都算本人）第一场正式流程（kind=protocol）会话记录的 cb_index，
    对轮换周期 P（_cb_period）取余后，取被用得最少的余数（并列取最小）。复核排除 / 撤回的会话不算。

    以前是「已有 formal 会话的其他受试者数」：常模评定 / 试运行时没有 formal 会话，所有评定者都拿到 0，每个场景
    固定在休息前或休息后，常模与疲劳 / 习惯化混在一起；撤回的受试者移走后计数变小，下一个人重复用同一个值。"""
    low, key = subject_id.lower(), _norm_subject(subject_id)
    period = _cb_period()
    used = collections.Counter()
    try:
        subj_dirs = [d for d in config.CAPTURE_DIR.iterdir() if d.is_dir() and not d.name.startswith("_")]
    except OSError:
        return 0
    for d in subj_dirs:
        if d.name.lower() == low or (key and _norm_subject(d.name) == key):
            continue
        firsts = []
        for mp in d.glob("*/meta.json"):
            m = _read_json(mp)
            if not m or m.get("source") != "stimlib" or (m.get("kind") or "protocol") != "protocol":
                continue
            rv = _read_json(mp.parent / "review.json") or {}
            if not isinstance(rv, dict):
                rv = {}
            if rv.get("exclude") is True or rv.get("withdrawn") is True or _effective_purpose(m, rv) != purpose:
                continue
            cb = _num(m.get("cb_index"))
            if cb is not None:
                firsts.append((_num(m.get("created_ms"), 0) or 0, int(cb)))
        if firsts:
            used[min(firsts)[1] % period] += 1
    return min(range(period), key=lambda r: (used[r], r))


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


def _rest_end_completed(events: list) -> bool:
    """一个会话的 events.csv 里有没有做完的结束静息：phase=rest、detail=end 的 phase 事件之后（按 ts_ms 稳定排序），
    在 stop / stopped / error 之前又有 phase 事件（进了表演说明 / 表演 / 结束刺激）或 done 事件（正常结束）。
    「跳过」之后照样进下一阶段，算做完（操作员决定不做）；只开始了几秒就被停止、出错或崩溃（之后没有事件，
    或只有重启后补写的 reconstructed）的不算——续跑时要重做（A1）。"""
    rows = sorted(events, key=lambda e: _num(e.get("ts_ms"), 0.0) or 0.0)
    started = False
    for e in rows:
        ev = e.get("event") or ""
        if ev == "phase" and e.get("phase") == "rest" and (e.get("detail") or "") == "end":
            started = True
            continue
        if not started:
            continue
        if ev in ("phase", "done"):
            return True
        if ev in ("stop", "stopped", "error"):
            started = False
    return False


def _chain_history(subject_id: str, session_id: str) -> dict:
    """沿 resumed_from 链读取 session_id 及其全部前序会话。

    返回 {metas, dirs, missing, rated_ok, ok, rated_any, exposures, shown, posed, instructions_done,
    any_trial, rest_end_done, last_event_ms}：
      rated_ok   已评分且 quality 为 ok 的刺激（已完成）
      ok         quality 为 ok 的刺激（rating=none 的刺激据此算完成）
      rated_any  有过自评的刺激（练习试次据此算已做过）
      exposures  各刺激的曝光次数（stimulus.csv 的 exposed 列 + 有 ack / ack_late 但没有行的，_session_exposures）
      shown      曝光过的刺激（结束刺激据此算已做过）
      posed      {表演类别: 可用段数}（posed.csv，按 _posed_usable 判；被暂停打断 / 太短 / 太长的段不算）
      instructions_done  链上有 instructions_done（phase 事件或头显打点）
      any_trial  链上跑过任何试次（stimulus.csv 有行、ack 事件或 meta.playlist 有不是 pending 的项）
      rest_end_done      链上有做完的结束静息（_rest_end_completed：开始之后还进了下一阶段或正常结束；
                         只开始了几秒就被停止 / 崩溃的不算）
      last_event_ms      被续跑的那一场（链上最新一场）最后一条事件的时刻（没有为 None）
    """
    metas, dirs, missing = [], [], []
    sid, seen = session_id, set()
    while sid and sid not in seen and len(metas) < 50:
        seen.add(sid)
        d = config.CAPTURE_DIR / subject_id / sid
        m = _read_meta(d / "meta.json") if is_safe_id(sid) else None
        if m is None:
            if not metas:
                raise ValueError(f"找不到会话 {subject_id}/{sid}")
            missing.append(sid)
            logger.warning("续跑链中的会话 %s/%s 找不到，曝光次数可能少算", subject_id, sid)
            break
        metas.append(m)
        dirs.append(d)
        sid = str(m.get("resumed_from") or "")
    rated_ok, ok, rated_any, shown = set(), set(), set(), set()
    exposures, posed = collections.Counter(), collections.Counter()
    instr = any_trial = rest_end = False
    last_ev = None
    for n, (d, m) in enumerate(zip(dirs, metas)):
        reports = _read_csv(d / "selfreport.csv")
        rated = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in reports}
        rated_any |= {r.get("image_id") or "" for r in reports}
        stim_rows = _read_csv(d / "stimulus.csv")
        events = _read_csv(d / "events.csv")
        exp = _session_exposures(d, stim_rows, events)
        exposures.update(exp)
        shown |= set(exp)
        any_trial = any_trial or bool(stim_rows) or any(e.get("event") in ("ack", "ack_late") for e in events)
        for r in stim_rows:
            img = r.get("image_id") or ""
            if not img:
                continue
            if r.get("quality") == "ok":
                ok.add(img)
                if (str(r.get("trial") or ""), img) in rated:
                    rated_ok.add(img)
        for it in m.get("playlist") or []:
            if it.get("status") not in (None, "", "pending"):
                any_trial = True
            if it.get("status") == "rated" and it.get("quality") == "ok" and it.get("stimulus_id"):
                rated_ok.add(it["stimulus_id"])
                ok.add(it["stimulus_id"])
        for e in events:
            ev, det = e.get("event") or "", e.get("detail") or ""
            if ev == "evt:instructions_done" or (ev == "phase" and det.startswith("instructions_done")):
                instr = True
        rest_end = rest_end or _rest_end_completed(events)
        if n == 0:                          # 崩溃后重启时补写的 reconstructed 事件不算（那是重启的时刻）
            last_ev = next((_num(e.get("ts_ms")) for e in reversed(events) if e.get("event") != "reconstructed"), None)
        for r, usable, _why in _judge_posed(d, m, events):
            if usable:
                posed[r.get("emotion") or ""] += 1
    return {"metas": metas, "dirs": dirs, "missing": missing, "rated_ok": rated_ok, "ok": ok, "rated_any": rated_any,
            "exposures": exposures, "shown": shown, "posed": posed, "instructions_done": instr,
            "any_trial": any_trial, "rest_end_done": rest_end, "last_event_ms": last_ev}


def _resume_gate(subject_id: str, resume: str, first: dict, override: str) -> list:
    """续跑资格（审查 2026-11-26）。以前 RESUMABLE_STOP 只用于 ⑥ 的结论，开始续跑时什么都不拦：
    因不适 / 痛苦 / 受试者要求停止的会话、已撤回同意的受试者都能一键续跑。

    受试者已撤回同意（Capture/_withdrawn.json，或该受试者任何一场 review.json 的 withdrawn）→ ValueError，不能越过。
    下列情况要操作员填理由（start body.resume_override_reason，非空）才放行，返回需要理由的原因列表（调用方记 resume_override 事件）：
      - 原会话 stopped 且 stop_reason（旧会话没记 → operator）不在 RESUMABLE_STOP；
      - 原会话正常结束（done）；
      - 原会话已经被续跑过（另有会话的 resumed_from 指向它：再续跑会分叉，曝光次数会少算）。
    没有理由 → ValueError（400），消息写明原因。"""
    sid_low = subject_id.lower()
    withdrawn = sid_low in _withdrawn_subjects()
    sdir = config.CAPTURE_DIR / subject_id
    others = []
    try:
        dirs = [p for p in sdir.iterdir() if p.is_dir()]
    except OSError:
        dirs = []
    for d in dirs:
        if not withdrawn and _read_review(d).get("withdrawn") is True:
            withdrawn = True
        if d.name != resume:
            m = _read_json(d / "meta.json")
            if isinstance(m, dict) and str(m.get("resumed_from") or "") == resume:
                others.append(d.name)
    if withdrawn:
        raise ValueError(f"受试者 {subject_id} 已撤回同意（withdrawn）：不能续跑，也不应再采集")
    need = []
    st = str(first.get("status") or "")
    if st == "stopped":
        why = str(first.get("stop_reason") or "") or "operator"
        if why not in RESUMABLE_STOP:
            need.append(f"原会话因「{why}」停止（只有 technical / operator 停止的会话建议续跑）")
    elif st == "done":
        need.append("原会话已正常结束")
    if others:
        need.append("原会话已经被续跑过（" + "、".join(sorted(others)) + "）：再续跑会分叉，曝光次数会少算")
    if need and not override:
        raise ValueError(f"会话 {resume} 不建议续跑：" + "；".join(need)
                         + "。确需续跑请填写操作员理由（resume_override_reason），会记进 events.csv")
    return need


def _resume_plan(subject_id: str, resume: str, seed: int, override: str = "") -> dict:
    """续跑一场 protocol 会话：刺激集合取原会话 meta.protocol 的设置，按当前 catalog 重新解析。

    顺序沿用链首（最初那场）的 meta.playlist；已完成（已评分且 ok）的刺激去掉；
    attempt = 链上该刺激的曝光次数 + 1；前序会话没有全 7 类可用表演（_posed_usable）时保留 posed_reps。
    v3（A1）：练习 / 结束刺激按 meta.playlist 的 trial_class 恢复；指导语只在链上没有 instructions_done 也没跑过
    任何试次时再显示；练习已有自评的不再做；结束静息做过就不再做；结束刺激曝光过就不再放。
    旧快照（没有 v3 键）按 protocol.PRE_V3_FLOW 补，行为与旧流程相同。cb_index 沿用原会话的值。
    正式试次都已完成（end_only，例：结束静息 / 结尾表演校准 / 结束刺激中被停止或崩溃）：只补结尾部分——
    表演校准（链上 7 类没齐且不是 norming）、没曝光过的结束刺激、没做完的结束静息（_rest_end_completed）；
    练习与开头静息不做，播放列表可以为空（只做表演 / 结束静息）；这些都不缺才报「试次都已完成」。
    resume_gap_s = 现在 − 被续跑那场的 ended_ms（没有则 updated_ms / 最后一条事件，取较晚的）；
    > RESUME_GAP_MAX_S → problems（error 级，可强制）。
    续跑资格见 _resume_gate（撤回同意的受试者拒绝；不适 / 痛苦 / 受试者要求停止等要 override 理由；审查 2026-11-26），
    返回的 override_why 是需要理由的原因（空 = 不需要）。
    """
    if not is_safe_id(resume):
        raise ValueError(f"找不到会话 {subject_id}/{resume}")
    hist = _chain_history(subject_id, resume)
    first = hist["metas"][0]
    if (first.get("kind") or "protocol") != "protocol":
        raise ValueError("只能续跑正式实验（protocol）会话")
    override_why = _resume_gate(subject_id, resume, first, override)
    snap = first.get("protocol")
    if not isinstance(snap, dict):
        raise ValueError(f"会话 {resume} 没有流程快照，无法续跑")
    p = {**protocol.DEFAULTS, **({} if "instructions" in snap else protocol.PRE_V3_FLOW), **snap}
    if seed < 0:
        try:
            seed = int(first.get("seed") or 0)
        except (TypeError, ValueError):
            seed = 0
    cb_index = next((m.get("cb_index") for m in hist["metas"] if isinstance(m.get("cb_index"), int)), None)
    now = _now_ms()
    ended = _num(first.get("ended_ms"))
    if ended is None:
        cands = [x for x in (_num(first.get("updated_ms")), hist["last_event_ms"]) if x is not None]
        ended = max(cands) if cands else None
    gap = round(max(0.0, (now - ended) / 1000), 1) if ended is not None else None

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
        cls = e.get("trial_class") or ""
        if cls in SIDE_CLASSES:                           # 练习 / 结束刺激：按原会话的角色恢复
            s.update(trial_class=cls, role=cls, rating="full" if cls == "practice" else "none")
        elif e.get("role"):
            s["role"] = e["role"]
        stims.append(s)
    if missing:
        raise ValueError("续跑所需的刺激在当前刺激库里找不到：" + "、".join(missing))

    done = set(hist["rated_ok"]) | {s["id"] for s in stims
                                    if (s.get("rating") or "full") == "none" and s["id"] in hist["ok"]}
    done |= {s["id"] for s in stims if _cls(s) == "practice" and s["id"] in hist["rated_any"]}
    done |= {s["id"] for s in stims if _cls(s) == "closing" and s["id"] in hist["shown"]}
    playlist = [s for s in stims if s["id"] not in done]
    posed_left = (int(_num(p.get("posed_reps"), 0) or 0) > 0 and _meta_purpose(first) != "norming"
                  and not all(hist["posed"].get(e, 0) >= 1 for e in protocol.POSED_ORDER))
    rest_end_left = (_num(p.get("rest_end_s"), 0.0) or 0.0) > 0 and not hist["rest_end_done"]
    end_only = not any(_cls(s) not in SIDE_CLASSES for s in playlist)
    if end_only:
        # 正式试次都已完成（例：posed_position=end 时在结束静息 / 表演校准 / 结束刺激中被停止或崩溃）：
        # 只补原会话没做完的结尾部分——表演校准（7 类没齐）、没曝光过的结束刺激、没做完的结束静息；练习不再做
        playlist = [s for s in playlist if _cls(s) == "closing"]
        if not (playlist or posed_left or rest_end_left):
            raise ValueError(f"会话 {resume} 的试次都已完成")
    if gap is not None and gap > RESUME_GAP_MAX_S:
        problems.append(f"续跑：距原会话结束已 {gap / 3600:.1f} 小时（> {RESUME_GAP_MAX_S / 3600:.0f} 小时），"
                        "受试者状态与头显佩戴都已变化，建议新开会话（确需续跑请强制开始）")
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
    if hist["instructions_done"] or hist["any_trial"]:
        settings["instructions"] = False
    if hist["rest_end_done"]:
        settings["rest_end_s"] = 0.0
    if end_only:
        settings["rest_s"] = 0.0                           # 没有正式试次要补：不做开头静息，直接进结尾部分
        settings["instructions"] = False
    return {"protocol": snap, "settings": settings, "playlist": playlist, "seed": seed, "problems": problems,
            "exposures": hist["exposures"], "chain": [m.get("session_id", "") for m in hist["metas"]],
            "chain_missing": hist["missing"], "resume_gap_s": gap, "cb_index": cb_index,
            "order": p.get("order") or "", "purpose": _meta_purpose(first), "end_only": end_only,
            "override_why": override_why}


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


class PreflightFailed(ValueError):
    """开始前检查有 error 级不通过、又没被强制越过（app.py 转成 400，并附 failed_checks；审查 2026-11-26）。
    failed_checks = 本次全部 error 级不通过项 [{key, level, msg, confirmed}]（confirmed = 已在 force_keys 里），
    网页在强制确认框里逐项列出、确认后把这些 key 作为 force_keys 发回。
    消息只列没确认的项，仍以「开始前检查未通过：」开头（网页按这个前缀识别）。"""

    def __init__(self, msg: str, failed_err: list, confirmed=None):
        super().__init__(msg)
        ok = confirmed or set()
        self.checks = [{"key": c.get("key", ""), "level": c.get("level", ""), "msg": c.get("msg", ""),
                        "confirmed": c.get("key", "") in ok} for c in failed_err]


def _force_keys(body: dict):
    """start body.force_keys：操作员在确认框里看到并确认强制越过的检查项 key（list[str]）；没给为 None（旧调用方）。"""
    raw = body.get("force_keys")
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(k, str) for k in raw):
        raise ValueError("force_keys 必须是检查项 key 的字符串列表")
    return {k.strip() for k in raw if k.strip()}


def start_sequence(body: dict) -> dict:
    """开始一场实验。kind=protocol（默认，按 ④ 实验流程）或 compare（图片 vs 视频预评定）。

    body：subject_id, kind, seed, consent_tier2, resume_session, force, force_keys, resume_override_reason, pilot, subject_info,
    purpose（formal / pilot / norming；缺省 pilot=true → pilot，续跑 → 原会话的，否则 formal）、
    cb_index（int ≥ 0，覆盖自动值 _auto_cb_index；续跑沿用原会话的值），
    solo（单人模式，2026-12-03：佩戴相关的开始前检查推迟到读完指导语后核对；不论流程开没开都显示指导语；
    暂停可以由受试者在头显里长按继续；state.solo / run.solo / meta.solo），
    （compare：cb_group, conditions, qc_only 与各阶段时长）。
    开始前检查有 error 级不通过且 force 不为 true 时返回 400「开始前检查未通过：…」（PreflightFailed）。
    force + force_keys（审查 2026-11-26）：只越过 key 在 force_keys 里的不通过项，其余照样 400（列出剩下的项）；
    以前 force 越过全部 error 项，包括续跑 / 对比评定时网页从没给操作员看过的（PLAYLIST_KEYS、开始时才算出的续跑问题）。
    没带 force_keys 的 force（旧调用方）照旧越过全部，forced_start 事件记 legacy_force。
    续跑：resume_override_reason 见 _resume_gate（用到时写 resume_override 事件）。
    曝光：新会话把该受试者以前全部会话的曝光计入（_subject_exposures，attempt 从已曝光次数 + 1 开始）；
    续跑沿 resumed_from 链（_chain_history）。purpose=norming 不做表演校准（posed_reps 记 0）。
    续跑的正式试次都已完成时播放列表可以为空（只补表演校准 / 结束静息，_resume_plan end_only）。
    subject_info 先经 clean_subject_info（规格 E，不对 → 400）；开始前检查按 purpose / subject_info / 实际播放列表做
    （规格 D，formal 的 consent / screening / checklist 等是 error 级）。开始时绑定头显实例（规格 H）。
    """
    global _items, _seq_thread, _run_gen, _exposures, _requeues, _run_private, _run_t0, _run_paused_s
    global _pause_mono, _live_ref_ms, _cur_item, _cur_posed, _absent_since, _unfocus_since, _unfocus_iv
    global _instr_src, _rebaseline_pending, _pause_reasons_cur, _bound_inst, _bound_seen_ms, _time_up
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
    force_keys = _force_keys(body)
    override = " ".join(str(body.get("resume_override_reason") or "").split())[:300]
    pilot = bool(body.get("pilot"))
    solo = body.get("solo") is True
    start_src = "headset" if body.get("start_src") == "headset" else "web"   # 只由 headset_start 设为 headset
    purpose = str(body.get("purpose") or "").strip()
    if purpose and purpose not in PURPOSES:
        raise ValueError("purpose 只能是 formal / pilot / norming")
    cb_index = body.get("cb_index")
    if cb_index is not None and cb_index != "":
        if isinstance(cb_index, bool):
            raise ValueError("cb_index 必须是 ≥ 0 的整数")
        try:
            cb_index = int(cb_index)
        except (TypeError, ValueError):
            raise ValueError("cb_index 必须是 ≥ 0 的整数")
        if cb_index < 0:
            raise ValueError("cb_index 必须是 ≥ 0 的整数")
    else:
        cb_index = None
    subject_info = body.get("subject_info") or {}
    if not isinstance(subject_info, dict):
        raise ValueError("subject_info 必须是对象")
    if len(json.dumps(subject_info, ensure_ascii=False)) > 20000:
        raise ValueError("subject_info 太大")
    subject_info = clean_subject_info(subject_info)     # 规格 E：白名单 + 类型校验（不对 → 400）
    with _LOCK:
        if _busy():
            raise RuntimeError(_busy())

    exposures = collections.Counter()
    problems: list = []
    extra: dict = {}
    desc = ""
    order_scheme = ""
    resume = ""
    override_why: list = []
    if kind == "protocol":
        resume = str(body.get("resume_session") or "").strip()
        if resume:                      # 接着上一场没做完的试次跑（崩溃 / 中途停止后不必从头来）
            r = _resume_plan(subject_id, resume, seed, override=override)
            override_why = r.get("override_why") or []
            seed, settings, playlist = r["seed"], r["settings"], r["playlist"]
            problems, exposures = r["problems"], r["exposures"]
            extra.update(protocol=r["protocol"], resumed_from=resume, resume_chain=r["chain"],
                         resume_gap_s=r["resume_gap_s"])
            if r["chain_missing"]:
                extra["resume_chain_missing"] = r["chain_missing"]
            if r["cb_index"] is not None:
                cb_index = r["cb_index"]                  # 续跑沿用原值
            if not purpose and not pilot:
                purpose = r["purpose"]
            order_scheme = r["order"]
            desc = "续跑 " + _protocol_desc(r["protocol"], playlist)
            subject_info = _inherit_subject_info(subject_info, subject_id, resume)
            refresh_prefetch()
        else:
            if seed < 0:
                seed = random.randint(0, 2 ** 31 - 1)
            if cb_index is None:
                cb_index = _auto_cb_index(subject_id, purpose or ("pilot" if pilot else "formal"))
            p = protocol.get()
            res = protocol.resolve(p, seed)
            problems = res["problems"]
            exposures = _subject_exposures(subject_id)    # 本受试者以前所有会话的曝光（A5）
            # 每场随机抽场景（sample_per_condition，2026-12-04）：同一受试者优先抽没看过的；预缓存仍是整个场景池
            picked = protocol.sample_items(res["items"], p, seed, exposures)
            playlist = protocol.order_items(picked, p, seed, cb_index)
            settings = {k: p.get(k, v) for k, v in SEQ_DEFAULTS.items()}
            extra["protocol"] = p
            order_scheme = p.get("order") or ""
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
        order_scheme = "compare"
        exposures = _subject_exposures(subject_id)
        refresh_prefetch()
    else:
        raise ValueError("kind 只能是 protocol / compare")
    purpose = purpose or ("pilot" if pilot else "formal")
    pilot = purpose != "formal"
    if purpose == "norming":
        settings["posed_reps"] = 0          # 常模评定会话不做表演校准（不论 posed_reps）
    if not playlist:
        # 续跑且正式试次都已完成（_resume_plan end_only）：只补表演校准 / 结束静息时播放列表可以为空
        if not (resume and (int(_num(settings.get("posed_reps"), 0) or 0) > 0
                            or (_num(settings.get("rest_end_s"), 0.0) or 0.0) > 0)):
            raise ValueError(f"会话 {resume} 的试次都已完成" if resume else "没有可播放的刺激")

    why = _withdrawn_block(subject_id)            # 硬拒绝，force / force_keys 越不过（审查 2026-11-26）
    if why:
        raise ValueError(why)
    sessions = _subject_sessions(subject_id)
    snap = extra.get("protocol") if isinstance(extra.get("protocol"), dict) else {}
    # 本场头显语言：新流程取 protocol.headset_lang；续跑取原会话流程快照里的（旧快照没有则取当前流程的）。
    # 语音提示同理（旧快照没有 headset_voice：取当前流程的）。写进 settings：表演校准的说明 / 准备时间按语音延长
    # （voice.effective_posed）、估时都要用
    run_lang = protocol.norm_lang(snap.get("headset_lang") or protocol.headset_lang())
    run_voice = bool(snap.get("headset_voice", protocol.headset_voice()))
    settings["headset_lang"] = run_lang
    settings["headset_voice"] = run_voice
    est = protocol.estimate_s(settings, len(playlist), playlist)
    est_range = protocol.estimate_range(settings, playlist)
    # 规格 D：按本场的用途 / subject_info / 实际播放列表检查（续跑：subject_reuse 不按曝光拦；release 取快照里的）
    checks = _preflight_checks(subject_id, playlist, problems, sessions, proto_desc=desc, purpose=purpose,
                               subject_info=subject_info, est_upper_s=est_range["upper_s"],
                               release=str(snap.get("stimulus_release") or ""), kind=kind, resume=bool(resume),
                               exposures=exposures, q_required=snap.get("questionnaires_required") or [], solo=solo)
    failed = [c for c in checks if not c["ok"]]
    failed_err = [c for c in failed if c["level"] == "error"]
    # 审查 2026-11-26：force 只越过操作员确认过的项（force_keys）；没带 force_keys 的旧调用方照旧越过全部
    if not force:
        forced, left = [], failed_err
    elif force_keys is None:
        forced, left = failed_err, []
    else:
        forced = [c for c in failed_err if c["key"] in force_keys]
        left = [c for c in failed_err if c["key"] not in force_keys]
    if left:
        msg = "开始前检查未通过：" + "；".join(c["msg"] for c in left)
        if force:
            msg += "（这些项不在强制开始确认过的列表里：" + ", ".join(c["key"] for c in left) + "）"
        raise PreflightFailed(msg, failed_err, force_keys if force else None)
    rev = _backend_rev()
    dirty = _git_dirty()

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
        _state["end_status"] = ""
        _state["end_reason"] = ""
        _state["solo"] = solo
        _state["solo_gate"] = []
        _state["rating_opts"] = {"require_label7": bool(settings["require_label7"]),
                                 "ask_intensity": bool(settings["ask_intensity"]),
                                 "va_points": _points(settings.get("va_points"), "va_points"),
                                 "intensity_points": _points(settings.get("intensity_points"), "intensity_points"),
                                 "ask_arousal": bool(settings.get("ask_arousal", True)),
                                 "allow_neutral": bool(settings.get("allow_neutral", True)),
                                 "rating_after_s": float(settings.get("rating_after_s") or 0)}
        _state["run"] = {"run_id": session_id, "session_id": session_id, "subject_id": subject_id,
                         "kind": kind, "cb_group": cb_group, "seed": seed, "settings": settings,
                         "index": 0, "total": len(_items), "started_ms": _now_ms(), "pilot": pilot,
                         "purpose": purpose, "cb_index": cb_index, "order_scheme": order_scheme, "solo": solo,
                         "start_src": start_src,
                         "stimulus_release": str(snap.get("stimulus_release") or ""),
                         "est_total_s": round(est, 1), "est_expected_s": est_range["expected_s"],
                         "est_upper_s": est_range["upper_s"], "elapsed_s": 0.0, **extra}
        _count_classes()
        _run_private = {
            "subject_info": subject_info, "forced_checks": forced,
            "preflight_failed": failed, "backend_rev": rev, "lang": run_lang,
            "voice": run_voice, "voice_info": voice.info(run_lang, run_voice),
            "backend_dirty": None if dirty is None else bool(dirty),
            "stop_reason": "", "stop_note": "", "error": "", "write_warnings": [], "unmerged_files": [],
            "headset": {"app_version": _hs["app_version"], "instance_ids": [_hs["instance_id"]] if _hs["instance_id"] else [],
                        "display_hz": _hs["display_hz"], "ft_src": _hs["ft_src"], "transport": _hs["transport"],
                        "backend_url": _hs["backend_url"],
                        # 规格 C / H：系统 / 机型 / 打包版本、本场头显丢弃的 blendshape 行、收尾时的积压、头显统计的 sdk_ms 更新率
                        "os_version": _hs["os_version"], "device_model": _hs["device_model"],
                        "build_rev": _hs["build_rev"], "dropped_total": 0, "backlog_at_close": None,
                        "sensor_hz": _hs["fea_sensor_hz"]},
        }
        # 实例绑定（规格 H）：绑定开始时在线的头显实例（没报 instance_id 的旧 App：运行中第一个带实例的请求绑定）
        _bound_inst = _hs["instance_id"] or ""
        _bound_seen_ms = _hs["ts_ms"] or _now_ms()
        _foreign.clear()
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
        _instr_src = ""
        _rebaseline_pending = False
        _time_up = False
        _pause_reasons_cur = set()
        _seq_stop.clear()
        _seq_skip.clear()
        _write_meta(status="running")
        if forced:
            _event("forced_start", detail=",".join(c["key"] for c in forced)
                   + (" legacy_force" if force_keys is None else " confirmed=" + ",".join(sorted(force_keys))))
        if resume and (override_why or override):   # 续跑资格的 override（_resume_gate）：原因 + 操作员理由
            _event("resume_override", detail=f"{'；'.join(override_why) or 'not_required'} | reason={override}"[:500])
        if _hs_unfocused():
            if any(c.get("key") == "app_focus" for c in forced):
                # 操作员看到 app_focus 不通过仍强制开始 = 判断是误报 → 同强制继续，回到焦点前不记失焦区间
                _forced_skip.add("app_unfocused")
                _close_unfocus_forced("forced_start")
            else:                       # 按最后一次回报，从现在起算（回报停了也照样判）
                _unfocus_since = _now_ms()
                _event("focus", detail=f"{'paused' if _hs['app_paused'] is True else 'lost'} since_ms={_unfocus_since}")
        if start_src == "headset":
            _event("headset_start", detail=f"purpose={purpose} new_subject={1 if body.get('new_subject') else 0}")
        _seq_thread = threading.Thread(target=_seq_loop, args=(gen,), name="stimlib-seq", daemon=True)
        _seq_thread.start()
    return state()


# ── 头显里开始（2026-12-03）────────────────────────────────────────────
# 头显空闲卡片的「実験を開始」→ 选被试 → 开始：不用网页。接口要登录：头显带 X-Local-Token（quest.ps1 把本机令牌
# adb push 到 App 数据目录的 m1_local_token.txt；只有本机就是服务器、跑着 start.bat 时才有令牌，中继笔记本上没有 →
# 头显不显示开始按钮）。一律单人模式；已有被试沿用其上一场的用途，新被试为 pilot；开始前检查照常（error 级不通过就不开始，
# 原因显示在头显里）。不续跑、不强制、不带 subject_info（formal 的同意 / 筛查 / 核对表要在网页上先做好）。
HEADSET_START_MAX_SUBJECTS = 8     # 头显里列出的已有被试（按最近一场的时间倒序）


def _subject_summaries() -> list:
    """Capture 下的被试（有至少一场 meta.json 的目录；不含撤回名单里的）→ 按最近一场倒序：
    [{id, n_sessions, last_ms, purpose, status}]。purpose / status 取最近一场的 meta。"""
    out = []
    withdrawn = _withdrawn_subjects()
    try:
        dirs = [d for d in config.CAPTURE_DIR.iterdir() if d.is_dir() and is_safe_id(d.name)
                and not d.name.startswith(("_", "."))]
    except OSError:
        return []
    for d in dirs:
        if d.name.lower() in withdrawn:
            continue
        last, last_ms, n = None, -1, 0
        for mp in d.glob("*/meta.json"):
            m = _read_meta(mp)
            if not isinstance(m, dict) or m.get("source") not in (None, "stimlib"):
                continue
            n += 1
            ms = int(_num(m.get("created_ms"), 0) or 0)
            if ms > last_ms:
                last, last_ms = m, ms
        if not n:
            continue
        out.append({"id": d.name, "n_sessions": n, "last_ms": max(last_ms, 0),
                    "purpose": _meta_purpose(last), "status": str((last or {}).get("status") or "")})
    out.sort(key=lambda x: x["last_ms"], reverse=True)
    return out


def _next_subject_id(existing: list) -> str:
    """新被试的自动编号：沿用最近一个「字母前缀 + 数字」ID 的前缀与位数（pilot01 → pilot02），没有就 S01。
    跳过已有目录、撤回名单、归一后相同的 ID（p1 / P01）。"""
    prefix, width = "S", 2
    for s in existing:                                   # existing 已按最近一场倒序
        m = re.fullmatch(r"([A-Za-z][A-Za-z_-]*?)(\d+)", s["id"])
        if m:
            prefix, width = m.group(1), max(2, len(m.group(2)))
            break
    used = {_norm_subject(s["id"]) for s in existing}
    try:
        used |= {_norm_subject(d.name) for d in config.CAPTURE_DIR.iterdir() if d.is_dir()}
    except OSError:
        pass
    used |= {_norm_subject(x) for x in _withdrawn_subjects()}
    nums = [int(m.group(2)) for s in existing
            for m in [re.fullmatch(r"([A-Za-z][A-Za-z_-]*?)(\d+)", s["id"])] if m and m.group(1) == prefix]
    k = max(nums, default=0) + 1
    for _ in range(10000):      # 撤回名单的硬检查由 start_sequence 的 _withdrawn_block 做（名单读不出时它拒绝开始）
        sid = f"{prefix}{k:0{width}d}"
        if _norm_subject(sid) not in used:
            return sid
        k += 1
    return f"{prefix}{k:0{width}d}"


def _headset_prefetch(items: list) -> dict:
    """头显内开始的预缓存（2026-12-03）：网页 ④ 的「让头显预缓存」头显里点不到，而开始前检查的 cache 项
    没请求过预缓存就判失败（后端每次重启都要重新请求）。所以头显开始面板读选项时，把预缓存列表设成当前流程
    要用的全部刺激（= 网页上点「预缓存」的 'all'）；已经是 'all' 时只按当前流程刷新。实验运行中 / 收尾中不动。
    items：当前流程解析出的刺激（空 = 流程一个都解析不出：不请求，免得 set_prefetch 退回全库）。
    返回面板显示的进度：cache_total / cache_done（本场带媒体的刺激，头显磁盘上已有当前 sha 的个数）、
    dl_id / dl_progress（正在下载的刺激与进度 0–1，不知道为 -1）、cache_error（最近一次预缓存失败）。"""
    if items and not _busy():
        with _LOCK:
            have_all = _prefetch_requested and _prefetch_all
        if have_all:
            refresh_prefetch(items)
        else:
            set_prefetch("all")
            logger.info("头显开始面板：已让头显预缓存当前流程的全部刺激")
    with _LOCK:
        ck = None if _hs["cached_keys"] is None else list(_hs["cached_keys"])
        cids = list(_hs["cached_ids"])
        dl_id = str(_hs.get("dl_id") or "")
        prog = _hs.get("dl_progress")
        err = str(_hs.get("prefetch_error") or "")
    media = _media_keys(items or [])
    missing = _missing_media(media, ck, cids)
    return {"cache_total": len(media), "cache_done": len(media) - len(missing), "dl_id": dl_id,
            "dl_progress": float(prog) if prog is not None else -1.0, "cache_error": err[:160]}


def headset_start_options() -> dict:
    """GET /api/stimlib/headset/start_options：头显开始面板的内容。
    {ok, busy, subjects:[{id, n_sessions, last_ms, purpose, status}], more, new_id, protocol, est_minutes, trials,
     cache_total, cache_done, dl_id, dl_progress, cache_error}
    （est_minutes / trials / cache_* 流程读不出时为 0）。顺带让头显预缓存本场要用的刺激（_headset_prefetch），
    面板在 cache_done < cache_total 时每几秒重读一次显示进度、下完才让点「開始」。"""
    subs = _subject_summaries()
    out = {"ok": True, "busy": _busy(), "subjects": subs[:HEADSET_START_MAX_SUBJECTS],
           "more": max(0, len(subs) - HEADSET_START_MAX_SUBJECTS), "new_id": _next_subject_id(subs),
           "protocol": "", "est_minutes": 0, "trials": 0,      # 读不出时给 0（头显的 JsonUtility 不认 null 数字）
           "cache_total": 0, "cache_done": 0, "dl_id": "", "dl_progress": -1.0, "cache_error": ""}
    items = []
    try:
        p = protocol.get()
        items = protocol.resolve(p)["items"]
        out["protocol"] = _protocol_desc(p, items)
        out["est_minutes"] = round(protocol.estimate_s(p, len(items), items) / 60, 1)
        out["trials"] = protocol.n_rated_trials(protocol.sample_items(items, p))
    except Exception as e:      # noqa: BLE001  流程读不出：照样给被试列表，开始时 start_sequence 会报原因
        out["protocol"] = f"流程读不出：{e}"
    try:
        out.update(_headset_prefetch(items))
    except Exception:           # noqa: BLE001  预缓存请求失败不挡面板；开始前检查的 cache 项会报
        logger.exception("头显开始面板：请求预缓存失败")
    return out


def headset_start(body: dict) -> dict:
    """POST /api/stimlib/headset/start：{subject_id} 或 {new: true}，可带 instance_id（必须是正在回报的头显实例）。
    开始一场单人模式的新会话；返回 start_sequence 的 state()。开始前检查不通过 → PreflightFailed（app.py 转 400 + failed_checks）。"""
    body = body or {}
    inst = str(body.get("instance_id") or "").strip()
    if not headset_online():
        raise RuntimeError("头显不在线：刷新后再试")
    if inst and _hs["instance_id"] and inst != _hs["instance_id"]:
        raise RuntimeError("这个请求不是来自正在连接的头显（instance_id 不符）")
    subs = _subject_summaries()
    new = body.get("new") is True
    if new:
        sid = _next_subject_id(subs)
        purpose = "pilot"
    else:
        sid = str(body.get("subject_id") or "").strip()
        hit = next((s for s in subs if s["id"].lower() == sid.lower()), None)
        if not sid or hit is None:
            raise ValueError(f"没有这个被试：{sid or '（空）'}")
        sid, purpose = hit["id"], hit["purpose"]
    # 面板一般已经请求过预缓存（读选项时）；后端在那之后重启过就补一次（这次多半会被 cache 项挡下，面板显示进度）
    with _LOCK:
        need = not (_prefetch_requested and _prefetch_all)
    if need and not _busy():
        try:
            items = protocol.resolve()["items"]
            if items:
                set_prefetch("all")
        except Exception:       # noqa: BLE001  流程读不出：start_sequence 会报原因
            pass
    return start_sequence({"subject_id": sid, "purpose": purpose, "solo": True, "start_src": "headset",
                           "new_subject": new})


def _new_item(trial: int, stim: dict, attempt: int) -> dict:
    return {"trial": trial, "stimulus": stim, "status": "pending", "rating": None, "rating_src": "",
            "attempt": attempt, "fea_cov": None, "quality": "", "onset_ms": 0, "offset_ms": 0, "acked": False,
            "onset_src": "", "exposed": False, "ack_timed_out": False, "ack_late": False, "interrupted": False,
            "paused_ms": 0, "_pause_from": 0.0, "_wait_pauses": [], "stim_outcome": "", "stall_n": 0,
            "_pause_reasons": []}


def _count_classes() -> None:
    """state.run 的 n_main / n_practice / n_closing（练习 / 结束刺激不算正式试次；调用方持锁）。"""
    run = _state.get("run")
    if run is None:
        return
    c = collections.Counter(_cls(it) for it in _items)
    run["n_practice"] = c.get("practice", 0)
    run["n_closing"] = c.get("closing", 0)
    run["n_main"] = len(_items) - run["n_practice"] - run["n_closing"]


def seq_skip(phase=None, index=None, phase_started_ms=None) -> dict:
    """跳过当前阶段剩下的部分（记 skip 事件 detail=phase=<阶段>）；在试次里 = 跳过这个试次剩下的阶段。

    审查 2026-11-26：网页带上它显示（并让操作员确认）的 phase / run.index / phase_started_ms，任何一项与当前状态
    不一致 → RuntimeError（409），什么都不做。以前没有任何校验：确认框弹着时阶段已经从静息走到刺激，
    「跳过」就落在刺激上，试次记 skipped、永不重排。三项都可省略（旧调用方，不校验）。"""
    with _LOCK:
        if _state["mode"] != "sequence":
            raise RuntimeError("没有在运行的实验")
        cur = _state["phase"]
        idx = _state["run"]["index"]
        stale = []
        if phase is not None and str(phase) != cur:
            stale.append(f"阶段 {phase} → {cur}")
        if index is not None:
            try:
                want = int(index)
            except (TypeError, ValueError):
                raise ValueError("index 必须是整数")
            if want != idx:
                stale.append(f"试次 {want} → {idx}")
        if phase_started_ms is not None:
            try:
                want_ms = int(phase_started_ms)
            except (TypeError, ValueError):
                raise ValueError("phase_started_ms 必须是整数")
            if want_ms != int(_state["phase_started_ms"] or 0) and not stale:
                # 同名阶段重新开始，或刺激阶段头显刚确认呈现（onset 改写 phase_started_ms：跳过的后果从「未呈现、会重排」
                # 变成「已曝光、不重排」）
                stale.append(f"阶段 {cur} 已重新开始或头显刚确认呈现")
        if stale:
            raise RuntimeError("界面上的状态已经变了（" + "；".join(stale) + "），没有跳过：请看清当前阶段后再操作")
        if 0 < idx <= len(_items) and _items[idx - 1]["status"] == "running":
            _items[idx - 1]["status"] = "skipped"
        _event("skip", detail=f"phase={cur}")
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
                 "role": it["stimulus"].get("role", ""),
                 "onset_src": it["onset_src"], "exposed": int(bool(it["exposed"])),
                 "interrupted": int(bool(it["interrupted"])), "paused_ms": it["paused_ms"]}
                for it in _items]


def _is_current(gen: int) -> bool:
    return gen == _run_gen and _state.get("run") is not None


def _seq_loop(gen: int) -> None:
    """一场实验的主循环（v3 流程，见模块说明与 protocol.py）。

    指导语（instructions）→ 静息 → [表演校准，posed_position=start] → 试次（练习 / 正式 / 结束刺激按 _items 顺序；
    休息只按正式试次数插）→ 第一个结束刺激之前（没有结束刺激就在最后）做结束静息与 [表演校准，end] → 结束刺激。
    暂停之后需要重新取基线时（_rebaseline_pending）在下一个注视之前补一段静息。
    「停止」立刻结束：不做结束静息 / 表演 / 结束刺激。异常：error 事件 detail 与 meta.error 记 "<类型>: <消息>"。
    结束后阶段为 done，state.end_status = done / stopped / error。
    """
    global _cur_item, _cur_posed, _pause_mono, _bound_inst, _rebaseline_pending
    status = "error"
    err = ""
    try:
        st = _state["run"]["settings"]
        posed_on = int(st.get("posed_reps", 0) or 0) > 0
        posed_end = (st.get("posed_position") or "start") == "end"
        solo = bool(_state.get("solo"))
        # 单人模式：不论流程开没开都显示指导语（受试者读完按「開始」= 已经戴好、准备好了），之后核对佩戴相关的检查
        if (st.get("instructions") or solo) and not _seq_stop.is_set():
            _run_instructions()
        if solo and not _seq_stop.is_set():
            _run_solo_gate()
        if st.get("rest_s", 0) > 0 and not _seq_stop.is_set():
            with _LOCK:
                _rebaseline_pending = False             # 指导语期间的暂停：接下来这段静息本身就是新基线（不再补 after_pause）
            _phase("rest", None, st["rest_s"])          # 整场一次的静息基线
            if _wait_phase() == "stop":
                _seq_stop.set()
        _seq_skip.clear()
        if posed_on and not posed_end and not _seq_stop.is_set():
            _run_posed_block(st)
        i = 0
        since_break = 0
        end_done = False
        while i < len(_items) and not _seq_stop.is_set() and _is_current(gen):
            it = _items[i]
            cls = _cls(it)
            if cls == "closing" and not end_done:
                end_done = True
                if _run_end_block(st, posed_on and posed_end) == "stop":
                    break
                continue
            i += 1
            if cls not in SIDE_CLASSES:                 # 休息只按正式试次数插（练习 / 结束刺激不算）
                # 重排的试次都在队尾（结束刺激之前）：不为它们单独插一次休息 + 休息后静息（审查 2026-11-26）
                if st.get("break_every") and since_break >= int(st["break_every"]) and not it.get("requeued"):
                    since_break = 0
                    if _run_break(st) == "stop":
                        break
                since_break += 1
            if _rebaseline_pending and cls != "closing" and _run_rebaseline(st) == "stop":
                break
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
        if not end_done and not _seq_stop.is_set() and _is_current(gen):
            _run_end_block(st, posed_on and posed_end)
        if (not _seq_stop.is_set() or _time_up) and _is_current(gen):
            _drain_tail(gen)
        # 到了 max_session_s（_time_up）：停止标记已置位，但这是计划内的结束 → done（头显显示正常的结束语）
        status = "stopped" if _seq_stop.is_set() and not _time_up else "done"
    except Exception as e:     # noqa: BLE001 —— 线程里的异常必须收尾，否则状态卡在 sequence
        logger.exception("stimlib sequence crashed")
        status = "error"
        err = f"{type(e).__name__}: {e}"[:300]
    finally:
        with _LOCK:
            _cur_item = None
            if _is_current(gen):
                _cur_posed = None
                end_status = {"done": "done", "stopped": "stopped"}.get(status, "error")
                if end_status == "error":
                    _run_private["error"] = err or "unknown"
                try:
                    _event(end_status, detail=err if end_status == "error" else "")
                except Exception:      # noqa: BLE001
                    logger.exception("写结束事件失败")
                run = _state["run"]
                run["elapsed_s"] = round(_run_elapsed(), 1)
                run["ended_ms"] = _now_ms()
                _pause_mono = 0.0
                _state["paused"] = False
                _state["auto_pause_reason"] = ""
                _state["end_status"] = end_status
                _state["end_reason"] = _run_private.get("stop_reason", "") if end_status == "stopped" else ""
                _enter_phase("done", None, None)      # stopped / error 也停在 done（头显按 end_status 显示文本）
                hm = _run_private.get("headset")
                if isinstance(hm, dict):              # 收尾时头显还没上传的 blendshape 行数（最后一次回报的 backlog）
                    hm["backlog_at_close"] = _hs.get("backlog")
                try:
                    _write_meta(status=status)
                except Exception:      # noqa: BLE001
                    logger.exception("写 meta 失败")
                try:
                    _close_session(status)
                except Exception:      # noqa: BLE001
                    logger.exception("收尾会话失败")
                _state["mode"] = "idle"
                _bound_inst = ""                      # 实例绑定只在运行中有效
                _foreign.clear()
                _seq_skip.clear()
                _bump()


TAIL_DRAIN_S = 3.0          # 正常结束前最多等这么久，让头显把最后 1–2 s 的 blendshape 传上来


def _drain_tail(gen: int) -> None:
    """正常结束（done）前：等收到一批「结束时刻之后」到达的 blendshape 且头显回报的积压 ≤ 100 行，最多 TAIL_DRAIN_S 秒。
    头显每秒才上传一次；以前进入 done 就关 fea.csv，之后到的批次回 200 但 written=0，每场最后 1–2 s
    （结束静息 / 结尾刺激的尾巴）都丢了，掉线时整个积压都丢（审查 2026-11-26）。等待期间阶段不变。"""
    t_end = _now_ms()
    deadline = time.monotonic() + TAIL_DRAIN_S
    while time.monotonic() < deadline and (not _seq_stop.is_set() or _time_up):
        with _LOCK:
            if not _is_current(gen):
                return
            if _fea_batch_ms > t_end and (_hs.get("backlog") or 0) <= 100:
                return
        time.sleep(0.1)


def _run_instructions() -> None:
    """指导语卡片（开放时长）：等头显打点 instructions_done（record_events 设 _instr_src）或操作员「跳过」，
    写 phase 事件 detail="instructions_done src=headset|operator"。停止 → 置 _seq_stop。"""
    global _instr_src
    _seq_skip.clear()
    with _LOCK:
        _instr_src = ""
        _enter_phase("instructions", None, None)
        _event("phase", detail="open")
    outcome = _wait_phase()
    with _LOCK:
        src = _instr_src or ("operator" if outcome == "skip" else "")
        _instr_src = ""
        if outcome == "stop":
            _seq_stop.set()
        elif _state["mode"] == "sequence":
            _event("phase", detail=f"instructions_done src={src}")
    _seq_skip.clear()


def _solo_problems(now_ms: int) -> list:
    """单人模式的佩戴核对（调用方持锁）：开始时推迟的那几项现在不通过的 key，按给受试者看的先后排。
    判据与开始前检查相同（online / app_focus / user_present / ft_src / fea_hz / clock / controllers）；
    绑定实例掉线而新实例在回报（App 重启过）时先改绑（_adopt_waiting_instance）。"""
    age = _hs_age_s(now_ms)
    if (age is None or age >= HEADSET_ONLINE_S) and not _adopt_waiting_instance(now_ms):
        return ["online"]
    out = []
    if _hs_unfocused():
        out.append("app_focus")
    if _hs["user_present"] is False:
        out.append("user_present")
    if _hs["ft_src"] != "visual":
        out.append("ft_src")
    recv = _fea_hz()
    hz = recv if _hs["fea_hz"] is None else min(float(_hs["fea_hz"]), recv)
    shz = _recent_sensor()["sensor_hz"]
    if shz is None and _hs.get("fea_sensor_hz") is not None and recv:
        shz = float(_hs["fea_sensor_hz"])
    if hz < MIN_FEA_HZ or (shz is not None and shz < MIN_SENSOR_HZ):
        out.append("fea_hz")
    if _hs["clock_offset_ms"] is None:
        out.append("clock")
    r, l = _hs.get("ctrl_r"), _hs.get("ctrl_l")
    if (r is not None or l is not None) and r is not True and l is not True:
        out.append("controllers")
    return out


def _run_solo_gate() -> None:
    """单人模式：读完指导语之后、开头静息之前核对开始时推迟的佩戴相关检查（_solo_problems），连续 SOLO_GATE_OK_S
    都通过才往下走。阶段仍是 instructions；没通过时 state.solo_gate = 不通过的 key（头显在指导语卡片上告诉受试者
    该怎么办），不通过的组合变了写 solo_gate 事件 detail="wait <keys>"，通过写 "ok"，操作员「跳过」写 "skip"。
    核对期间不判掉线（受试者在调头显，_wait_phase 也不在这里跑）；暂停中不计通过时间。通过后重置掉线判断的起算点。
    停止 → 置 _seq_stop。"""
    global _live_ref_ms
    _seq_skip.clear()
    ok_since = 0.0
    logged: list = []
    result = "ok"
    while True:
        if _seq_stop.is_set():
            result = "stop"
            break
        if _seq_skip.is_set():
            result = "skip"
            break
        with _LOCK:
            if _state["mode"] != "sequence":
                result = "stop"
                break
            if _state["paused"]:
                ok_since = 0.0
            else:
                probs = _solo_problems(_now_ms())
                if probs != _state["solo_gate"]:
                    _state["solo_gate"] = probs
                    _bump()
                if probs and probs != logged:
                    _event("solo_gate", detail="wait " + ",".join(probs))
                    logged = probs
                if probs:
                    ok_since = 0.0
                elif not ok_since:
                    ok_since = time.monotonic()
                elif time.monotonic() - ok_since >= SOLO_GATE_OK_S:
                    break
        time.sleep(0.1)
    with _LOCK:
        _state["solo_gate"] = []
        if result != "stop" and _state["mode"] == "sequence":
            _event("solo_gate", detail=result)
            _live_ref_ms = _now_ms()
        _bump()
    _seq_skip.clear()
    if result == "stop":
        _seq_stop.set()


def _run_posed_block(st: dict) -> str:
    """表演校准：说明卡片 posed_intro（posed_intro_s，0 = 不显示；「跳过」= 提前结束）→ _run_posed。
    返回 stop / done。"""
    _seq_skip.clear()
    intro, _lead = voice.effective_posed(st)        # 开启语音时至少念得完说明（voice.py）
    if intro > 0:
        _phase("posed_intro", None, intro)
        if _wait_phase() == "stop":
            return "stop"
        _seq_skip.clear()
    if _seq_stop.is_set():
        return "stop"
    _run_posed(st)
    _seq_skip.clear()
    return "stop" if _seq_stop.is_set() else "done"


def _run_end_block(st: dict, posed: bool) -> str:
    """最后一个正式试次之后：结束静息 rest_end_s（phase=rest，事件 detail=end；「跳过」= 提前结束）→
    [表演校准（posed_position=end）]。返回 stop / done。"""
    global _rebaseline_pending
    rest_end = float(st.get("rest_end_s") or 0)
    if rest_end > 0 and not _seq_stop.is_set():
        _seq_skip.clear()
        with _LOCK:
            _rebaseline_pending = False         # 结束静息本身就是一段新基线
            _enter_phase("rest", None, rest_end)
            _event("phase", detail="end")
        if _wait_phase() == "stop":
            return "stop"
        _seq_skip.clear()
    if posed and not _seq_stop.is_set():
        if _run_posed_block(st) == "stop":
            return "stop"
    return "stop" if _seq_stop.is_set() else "done"


def _run_rebaseline(st: dict) -> str:
    """暂停之后重新取基线（A6）：下一个注视之前补一段静息（phase=rest，detail=after_pause，
    时长 rest_after_break_s，为 0 时 REBASELINE_DEFAULT_S）。返回 done / skip / stop。"""
    global _rebaseline_pending
    dur = float(st.get("rest_after_break_s") or 0) or REBASELINE_DEFAULT_S
    _seq_skip.clear()
    with _LOCK:
        _rebaseline_pending = False
        _enter_phase("rest", None, dur)
        _event("phase", detail="after_pause")
    outcome = _wait_phase()
    _seq_skip.clear()
    return outcome


def _run_break(st: dict) -> str:
    """中途休息 break_s（「跳过」= 提前结束）→ 返回 done / skip / stop。

    休息期间不判掉线（_wait_phase）：受试者可以摘下头显，App 被系统挂起也不会把休息计时冻住。
    休息结束时检查一次（_liveness_problem）：不通过就自动暂停，阶段仍是 break（开放时长，头显继续显示休息画面），
    等操作员「继续」之后才进下一个注视；通过则重置掉线判断的起算点（给头显留出完整阈值）。
    rest_after_break_s > 0 时再做一段静息（phase=rest，事件 detail=after_break）：重新戴上后面部追踪的基线会变。
    """
    global _live_ref_ms, _rebaseline_pending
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
            _rebaseline_pending = False         # 休息后的静息就是新基线，不用再补 after_pause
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
    练习 / 结束刺激不重排。interrupted 且打断它的暂停原因里有 user_absent / subject_request（受试者摘了头显、
    主动要求暂停）→ 不重排，写 requeue_skip 事件（A6）。
    重排的试次插在结束刺激之前（结束刺激顺延编号，trial 仍从 1 连续）。
    """
    q = it["quality"]
    if (outcome == "stop" or not st.get("requeue_bad") or q not in ("not_shown", "bad", "interrupted")
            or _cls(it) in SIDE_CLASSES):
        return
    if q == "interrupted":
        why = [r for r in NO_REQUEUE_REASONS if r in (it.get("_pause_reasons") or [])]
        if why:
            _event("requeue_skip", detail=f"trial {it['trial']} reason={','.join(why)}", stim=it["stimulus"])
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
    pos = next((k for k, x in enumerate(_items) if _cls(x) == "closing" and x["status"] == "pending"), len(_items))
    _items.insert(pos, _new_item(pos + 1, stim, attempt))
    _items[pos]["requeued"] = True
    for k in range(pos + 1, len(_items)):              # 结束刺激顺延（都还没开始）
        _items[k]["trial"] = k + 1
    _state["run"]["total"] = len(_items)
    _count_classes()
    _event("requeue", detail=f"trial {it['trial']} -> {pos + 1} ({q}, attempt {attempt})")


def _run_trial(it: dict, st: dict) -> str:
    """一个试次：注视 → 刺激（等头显确认）→ 自评 → 恢复。返回 done / skip / stop。

    各阶段时长按刺激 trial_class 的模板（trialtypes.plan，注视随机时长按 运行种子+试次 确定）；
    rating=none 时跳过自评阶段。
    """
    plan = trialtypes.plan(it["stimulus"], st, _state["run"]["seed"], it["trial"])
    # 边看边评（rating_after_s > 0，2026-12-04）：刺激呈现 rating_after_s 秒后头显把评分面板叠在画面上，
    # 受试者评完（submit_rating 在 stimulus 阶段收下）刺激段立即结束、不再进评分阶段；到 stimulus_s 还没评 →
    # 照常进评分阶段（头显不撤画面）。刺激段 = [onset, 评分提交]，评分面板出现的时刻记 rating_open 事件。
    during = float(st.get("rating_after_s") or 0) if plan["rating"] != "none" else 0.0
    for name in ("fixation", "stimulus", "rating", "recovery"):
        if name == "rating" and plan["rating"] == "none":
            continue
        if name == "rating" and during > 0 and it.get("rating"):
            continue                            # 看的时候已经评了
        if name == "rating" and not it.get("acked"):
            # 头显没确认呈现（确认超时）：试次记 not_shown、会重排；不让受试者给没看到 / 只看到一部分的刺激打分
            # （以前照样进评分，这条评分还会进 Stimulus/lib/ratings.csv；审查 2026-11-26）
            with _LOCK:
                _event("rating_skipped", detail="not_acked", stim=it["stimulus"])
            continue
        stim = it["stimulus"] if name in ("stimulus", "rating") else None
        dur = {"fixation": plan["fixation_s"], "stimulus": plan["stimulus_s"],
               "rating": plan["rating_timeout_s"], "recovery": plan["recovery_s"]}[name]
        if name == "recovery":
            with _LOCK:
                if it["status"] == "running":
                    it["status"] = "rated" if it["rating"] else "no_rating"
            if plan["trial_class"] == "closing":
                continue                        # 结束（情绪恢复）刺激：不评分、无恢复期
            thr = int(st.get("long_recovery_arousal") or 0)
            if thr and it["rating"] and (it["rating"].get("arousal") or 0) >= thr:   # 不问唤醒度时 arousal 为 None
                dur = max(dur, float(st["recovery_long_s"]))
        _phase(name, stim, dur, wait_ack=(name == "stimulus"))
        if name == "fixation":
            with _LOCK:
                _state["upcoming"] = it["stimulus"]
                _bump()
        # 暂停中进入刺激阶段：此时还在等确认（受试者没看到），由 _set_paused / _note_ack_pauses 按是否与曝光重叠判打断
        outcome = _wait_phase(rating=(name == "rating"), early_rating=during if name == "stimulus" else 0.0)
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
            if name == "rating" and outcome == "done" and not it["rating"]:
                _event("rating_timeout", stim=it["stimulus"])     # 以前只在 meta.playlist 里记 no_rating
            if outcome != "done" and name in ("stimulus", "rating") and _state["mode"] == "sequence":
                # 跳过 / 停止：马上撤下刺激 / 评分面板（头显下一次轮询就停掉画面和声音），
                # 不能让 _judge_trial 等迟到 blendshape 的那 2 秒里受试者还看着被跳过的刺激。
                # 进入不计时的恢复阶段（灰屏 + 注视点），phase 事件标出刺激段在此结束；
                # 这之后头显才回报的 playing / shown 由 _check_late_ack 记为 ack_late + exposed=1。
                _enter_phase("recovery", None, None)
                _event("phase", detail=f"after_{outcome}")
        if outcome != "done":
            return outcome
    return "done"


def _judge_trial(it: dict, st: dict) -> None:
    """刺激期间的 blendshape 覆盖率 + 曝光 / 跳过 / 暂停 → quality，写 stimulus.csv。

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
    """表演校准：（posed_lead_s > 0 时先进 posed_ready 显示提示词准备）提示「请做出 X 的表情」保持 posed_hold_s，
    再放松 posed_relax_s。posed.csv 的 onset 是 hold 开始（进入 posed 阶段），准备时间不算进段内。

    标签就是提示的类别，和 blendshape 不同源；用于个人归一化，以及「表演 → 自发」迁移分析。
    每段的覆盖率等到 off + 2 s（头显每秒才上传一批）再算、再写 posed.csv。

    hold 里发生过暂停（手动或自动，含暂停中被跳过进来的 hold）→ 该段 interrupted=1，paused_ms = 段内暂停时长
    （与刺激试次同一套记账：_set_paused 记 _cur_posed）；被跳过 / 停止截断的 hold 也记 interrupted=1。
    补做（每轮每类最多补一次，补到本轮末尾，写 posed_retry 事件，detail = 类别；补做的那段是正常的 hold）：
      - 被暂停打断的 hold（停止除外；暂停后又被跳过也算）：hold 一结束就补排；
      - 正常做完、没暂停但覆盖率 < min_fea_coverage 的 hold：写 posed.csv 时（off + 2 s 之后）补排。
        受试者 hold 中途按 Meta 键时，blendshape 停传要 4 s 才判 fea_stalled，自动暂停常落在 hold 结束之后
        （relax 也判 fea_stalled，见 FEA_STALL_PHASES），这一段只有覆盖率能看出来。
    单纯被跳过（没暂停）的不补；停止照旧立刻结束表演校准。
    """
    global _cur_posed
    cues = protocol.posed_cues(st, _state["run"]["seed"])
    pending: list = []                              # [(on, off, cue, interrupted, paused_ms, outcome)] 还没写的段
    retried: set = set()                            # 已补排过的 (rep, emotion)
    min_cov = float(st.get("min_fea_coverage", 0) or 0)
    # 每段 hold 前的准备时间（阶段 posed_ready）；开启语音时至少念得完「次は X の表情です。準備してください」，
    # 免得提示压到 hold 上（voice.effective_posed，posed_lead_s = 0 时不延长）
    _intro, lead = voice.effective_posed(st)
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
            cue = {"emotion": c["emotion"], "rep": c["rep"], "i": k, "n": len(cues), "retry": bool(c.get("retry"))}
            if lead > 0:                            # 准备：显示提示词 +「準備」，之后才进 hold（onset 仍是 hold 开始）
                with _LOCK:
                    _enter_phase("posed_ready", None, lead)
                    _state["cue"] = dict(cue)
                    _event("phase", detail=f"posed_ready:{c['emotion']}")
                if _wait_phase() == "stop":
                    return
                _seq_skip.clear()                   # 跳过准备 = 直接进 hold
            with _LOCK:
                _enter_phase("posed", None, st["posed_hold_s"])
                on = _state["phase_started_ms"]     # 计时起点（写事件可能因文件占用重试而慢几百毫秒）
                paused = bool(_state["paused"])     # 暂停中被跳过进来的 hold：一开始就算被打断
                hold = {"interrupted": paused, "paused_ms": 0, "_pause_from": time.monotonic() if paused else 0.0}
                _cur_posed = hold
                _state["cue"] = cue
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
        if _adopt_waiting_instance(now_ms):     # App 重启后的新实例一直在回报：改绑（实例绑定，规格 H），不算掉线
            return ""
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
        _note_pause_reason(new)
        _event("auto_pause_reason", detail=f"{old}->{new}")
        _bump()


def _note_absent_in_pause() -> None:
    """暂停中（调用方持锁）：头显报告没戴（user_present=false）已超过 USER_ABSENT_S → 把 user_absent 记进这次暂停的原因
    （_note_pause_reason，刺激阶段里的也记进当前试次），写 pause_reason 事件（每次暂停最多一次）。
    不论暂停原因：手动暂停 / subject_request 暂停期间摘了头显，自动暂停的原因不会升级成 user_absent
    （手动暂停没有自动原因；subject_request 优先级更高），但 A1 / A6 的规则看的是「暂停期间出现过 user_absent」：
    继续后要补静息（_rebaseline_pending），打断的试次不重排。auto_pause_reason 不变（手动暂停照样能直接继续）。
    强制越过过 user_absent（_forced_skip，传感器误报）时不记，与 _liveness_problem 一致。"""
    if ("user_absent" in _pause_reasons_cur or _hs["user_present"] is not False or not _absent_since
            or "user_absent" in _forced_skip):
        return
    if _now_ms() - max(_absent_since, _live_ref_ms) > USER_ABSENT_S * 1000:
        _note_pause_reason("user_absent")
        _event("pause_reason", detail="user_absent")
        _bump()


def _subject_pause() -> None:
    """头显打点 subject_pause（受试者长按 B/Y ≥ 1.5 s，调用方持锁）：运行中且未暂停 → 自动暂停（subject_request）；
    已暂停 → 原因升级为 subject_request（写 auto_pause_reason 事件，不算第二次暂停）。继续不拒绝，由操作员判断。"""
    if _state["mode"] != "sequence":
        return
    if not _state["paused"]:
        _set_paused(True, auto_reason="subject_request")
        return
    old = _state["auto_pause_reason"]
    if old != "subject_request":
        _state["auto_pause_reason"] = "subject_request"
        _note_pause_reason("subject_request")
        _event("auto_pause_reason", detail=f"{old or 'manual'}->subject_request")
        _bump()


def _subject_resume(ts_ms: int) -> None:
    """头显打点 subject_resume（单人模式下受试者长按扳机 / A ≥ 1.5 s，调用方持锁）→ 继续，与网页「继续」同一守卫
    （_resume_blocker，不强制）；resume 事件 detail 末尾记 src=headset。只在单人模式、暂停中、且打点晚于这次暂停的
    开始时生效（批量上传晚到的上一次暂停的打点不算）。守卫拒绝 → 写 resume_refused 事件，暂停不变（头显照样显示
    暂停提示，受试者可以再按）。非单人模式的会话里这个打点只记进 events.csv，不起作用（继续由操作员判断）。"""
    if _state["mode"] != "sequence" or not _state["solo"] or not _state["paused"]:
        return
    if _pause_mono and ts_ms < _now_ms() - int((time.monotonic() - _pause_mono) * 1000) - 200:
        return
    why = _resume_blocker()
    if why:
        _event("resume_refused", detail=f"src=headset reason={_state['auto_pause_reason']}")
        return
    _set_paused(False, src="headset")


def _subject_quit(detail: str) -> None:
    """头显打点 subject_quit（受试者在头显里按「実験をやめる」并在确认框里选「やめる」，2026-12-04；调用方持锁）：
    按受试者要求停止，与网页「停止」选 participant_request 相同：写 stop 事件（detail
    "reason=participant_request note=src=headset …"）、meta.stop_reason / stop_note，置停止标志；收尾由 _seq_loop
    做（end_status = stopped、end_reason = participant_request，头显显示「実験を終了しました」）。已经采到的数据都保留；
    participant_request 不在 RESUMABLE_STOP 里（不建议续做）。已在停止 / 不在运行中时不起作用。
    不调 cmd_stop：它要等线程收尾（最多 3 s），而 /events 在事件循环里直接调用。"""
    if _state["mode"] != "sequence" or _seq_stop.is_set():
        return
    note = " ".join(("src=headset " + detail).split())[:500]
    _run_private["stop_reason"] = "participant_request"
    _run_private["stop_note"] = note
    _event("stop", detail=f"reason=participant_request note={note}")
    _seq_stop.set()
    _bump()


def _wait_phase(rating: bool = False, until_resumed: bool = False, early_rating: float = 0.0) -> str:
    """等当前阶段结束：返回 "done" / "skip" / "stop"。每 50 ms 检查一次掉线（未暂停、且不在 break 阶段时）；
    自动暂停中检查原因是否该升级；任何暂停中都检查受试者是否摘了头显（_note_absent_in_pause）。
    until_resumed：不看时长，等到不再暂停就返回 "done"（休息结束时的掉线暂停）。
    early_rating > 0（刺激阶段、边看边评）：计时到这么多秒时写 rating_open 事件；当前试次收到评分就返回 "done"。
    max_session_s（2026-12-04）：从开始算到时间 → 写 time_limit 事件、置停止标记（_time_up，按正常结束收尾）。"""
    global _counting, _resume_t, _stim_onset_ms, _ack_timed_out, _onset_src, _time_up
    opened = False
    while not _seq_stop.is_set():
        if _seq_skip.is_set():
            return "skip"
        with _LOCK:
            run = _state.get("run")
            cap = float((run or {}).get("settings", {}).get("max_session_s") or 0) if run else 0.0
            if (cap > 0 and not _time_up and _state["mode"] == "sequence"
                    and _now_ms() - int(run.get("started_ms") or 0) >= cap * 1000):
                _time_up = True
                _event("time_limit", detail=f"{cap:g}s")
                _seq_stop.set()
                _bump()
                break
            if early_rating > 0:
                if _cur_item is not None and _cur_item.get("rating"):
                    return "done"                    # 看的时候评完了：结束刺激段
                if not opened and not _state["waiting_headset"] and _elapsed() >= early_rating:
                    opened = True
                    _event("rating_open", detail=f"{early_rating:g}s")
            if rating and _state["phase"] != "rating":
                return "done"                        # 评分已提交，submit_rating 切走了阶段
            if _instr_src and _state["phase"] == "instructions":
                return "done"                        # 头显打点 instructions_done（record_events）
            if until_resumed and not _state["paused"]:
                return "done"
            if _state["mode"] == "sequence":
                if not _state["paused"]:
                    # 单人模式的指导语不判掉线：开始时受试者还在电脑前，头显摘着（读完之后由 _run_solo_gate 核对）
                    if _state["phase"] != "break" and not (_state["solo"] and _state["phase"] == "instructions"):
                        reason = _liveness_problem(_now_ms())
                        if reason:
                            _set_paused(True, auto_reason=reason)
                else:
                    if _state["auto_pause_reason"]:
                        _maybe_upgrade_reason()
                    _note_absent_in_pause()          # 手动 / subject_request 暂停期间摘了头显也记 user_absent（A1 / A6）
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
LEGACY_POINTS = {"va_points": 9, "intensity_points": 5}     # 2026-12-03 之前的面板（旧 APK 不带档数）
CANON_TOP = {"va_points": 9, "intensity_points": 5}         # 记盘用的等价量程：愉快度 / 激动程度 1–9，强度 1–5


def _points(v, key: str) -> int:
    """档数规范化：不在 protocol.SCALE_POINTS 里的值（含缺省）按旧面板的档数。"""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return LEGACY_POINTS[key]
    return v if v in protocol.SCALE_POINTS[key] else LEGACY_POINTS[key]


def _canon(raw: int, points: int, key: str) -> int:
    """把 1..points 的选择换成 1..CANON_TOP 的等价值（5 → 1,3,5,7,9；3 → 1,3,5）；同档数时原样。"""
    top = CANON_TOP[key]
    return 1 + (raw - 1) * (top - 1) // (points - 1)


def submit_rating(body: dict) -> dict:
    """自评：{stimulus_id, valence, arousal, label7?, intensity?, rating_ms?, mode?(full/quick), src?(headset/operator),
    va_points?, intensity_points?}。

    va_points / intensity_points：这次面板实际显示的档数（5|9、3|5）；不带 = 旧 APK 的 9 / 5 档。
    arousal：本场不问唤醒度（rating_opts.ask_arousal = false）时可以不带 / 带 0 → 记空（selfreport / ratings.csv 为空串）。
    边看边评（rating_opts.rating_after_s > 0，2026-12-04）：刺激阶段计时 ≥ rating_after_s − 1 s 后也收当前试次的评分
    （不切阶段，_wait_phase 看到后结束刺激段）；rating 事件 detail 末尾记 during=stimulus t=<刺激段已呈现秒数>。
    valence / arousal / intensity 是受试者按的第几档（1..档数），写盘时 valence / arousal 换成 1–9、intensity 换成 1–5
    的等价值，原值与档数另记（selfreport.csv 的 *_raw / *_points 列）。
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
    vp = _points(body.get("va_points"), "va_points")
    ip = _points(body.get("intensity_points"), "intensity_points")
    ask_ar = _state["mode"] != "sequence" or bool(_state["rating_opts"].get("ask_arousal", True))
    a_raw = body.get("arousal")
    no_ar = not ask_ar and a_raw in (None, "", 0, "0")       # 本场不问唤醒度
    try:
        rv = int(body.get("valence"))
        ra = None if no_ar else int(a_raw)
    except (TypeError, ValueError):
        raise ValueError(f"valence / arousal 必须是 1–{vp} 的整数")
    if not (1 <= rv <= vp and (ra is None or 1 <= ra <= vp)):
        raise ValueError(f"valence / arousal 必须在 1–{vp}")
    v = _canon(rv, vp, "va_points")
    a = None if ra is None else _canon(ra, vp, "va_points")
    label7 = str(body.get("label7") or "")
    if label7 and label7 not in config.TRAIN_CLASSES:
        label7 = ""
    try:
        ri = int(body.get("intensity") or 0)
    except (TypeError, ValueError):
        ri = 0
    ri = ri if 1 <= ri <= ip and mode == "full" else 0
    intensity = _canon(ri, ip, "intensity_points") if ri else 0
    if (_state["mode"] == "sequence" and label7 == "neutral"
            and not _state["rating_opts"].get("allow_neutral", True)):
        raise ValueError("本场不收「特になし」（allow_neutral = false）：请选一种情绪")
    if _state["mode"] == "sequence" and _state["rating_opts"].get("require_label7") and not label7:
        raise ValueError("请选择最接近的情绪")
    # 实例绑定（规格 H）：头显带 instance_id 时，别的实例的评分拒收（409）；操作员代评不查
    if src == "headset" and body.get("instance_id"):
        with _LOCK:
            if not _accept_instance(_conv("str", body.get("instance_id")), "rating", _now_ms()):
                raise RuntimeError(f"foreign_instance：本场绑定的是头显实例 {_bound_inst}，拒收别的实例的评分")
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
            during = float(_state["rating_opts"].get("rating_after_s") or 0)
            early = (during > 0 and _state["phase"] == "stimulus" and it is not None and it is _cur_item
                     and not _state["waiting_headset"] and _elapsed() >= during - RATING_EARLY_SLACK_S)
            if not it or it["stimulus"]["id"] != stim_id or (_state["phase"] != "rating" and not early):
                raise RuntimeError("当前不在该刺激的评分阶段")
            if early and it.get("rating"):
                raise RuntimeError("这个试次已经评过了")
            # 操作员代评带上网页显示的试次号（审查 2026-11-26）：确认框弹着时同一刺激可能已重排到后面的试次
            if src == "operator" and body.get("trial") not in (None, ""):
                try:
                    want = int(body.get("trial"))
                except (TypeError, ValueError):
                    raise ValueError("trial 必须是整数")
                if want != it["trial"]:
                    raise RuntimeError(f"界面上的试次（{want}）已不是当前试次（{it['trial']}），没有提交代评")
            trial = it["trial"]
            attempt = it["attempt"]
            stim = it["stimulus"]
        now = _now_ms()
        row = {
            "ts_ms": now, "run_id": run["run_id"] if run else "manual",
            "subject_id": run["subject_id"] if run else _state["manual_subject"],
            "cb_group": run["cb_group"] if run else "", "trial": trial, "stimulus_id": stim_id,
            "pair_id": stim["pair_id"], "line": stim["line"], "condition": stim["condition"],
            "valence": v, "arousal": "" if a is None else a, "label7": label7, "rating_ms": rating_ms,
            "scene_id": stim.get("scene_id", ""), "intensity": intensity, "attempt": attempt, "rating_mode": mode,
            "rating_src": src,
        }
        if run:
            ok = _append("selfreport.csv", SELFREPORT_HEADER,
                         [now, stim_id, label7, v, "" if a is None else a, stim.get("scene_id", ""), trial, rating_ms,
                          intensity, attempt, mode, src, vp, ip, rv, "" if ra is None else ra, ri])
            if not ok:
                raise RuntimeError("评分写盘失败（selfreport.csv 与暂存文件都写不进），请重试")
        if not (run and _cls(stim) in SIDE_CLASSES):    # 练习的自评不进跨会话汇总（方案对比用）
            res = library.append_rating(row)
            _note_write(res, "lib/ratings.csv")
        if run:
            it["rating"] = {"valence": v, "arousal": a, "label7": label7, "intensity": intensity, "mode": mode,
                            "va_points": vp, "intensity_points": ip, "valence_raw": rv, "arousal_raw": ra,
                            "intensity_raw": ri}
            it["rating_src"] = src
            it["status"] = "rated"
            _event("rating", detail=f"v={v} a={'-' if a is None else a} {label7} i={intensity} {mode} src={src} "
                                    f"raw={rv},{'-' if ra is None else ra},{ri} points={vp}/{ip}"
                                    + (f" during=stimulus t={_elapsed():.1f}" if early else ""))
            if not early:
                _state["phase"] = "rating_done"  # _wait_phase(rating=True) 看到后进入恢复期
            _bump()                              # 边看边评：_wait_phase(early_rating) 看到 it["rating"] 后结束刺激段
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
    _sdk_sess.clear()
    _rate_hist.clear()
    _last_hms = None
    _fea_last_flush = time.monotonic()
    _event_seen.clear()


def _fsync_fea() -> None:
    """把 fea.csv 刷到磁盘（_write_meta 每次写 meta 时、_close_session 关闭前；断电 / 蓝屏时少丢数据）。"""
    if _fea_file is None:
        return
    try:
        _fea_file.flush()
        os.fsync(_fea_file.fileno())
    except (OSError, ValueError):
        pass


def _remember_warning(msg: str) -> None:
    """本场出现过的写盘警告（meta.write_warnings，最多 50 条，去重；调用方持锁）。"""
    if not msg or _state["mode"] != "sequence":
        return
    w = _run_private.setdefault("write_warnings", [])
    if msg not in w and len(w) < 50:
        w.append(msg)


def _close_session(status: str = "") -> None:
    """收尾（调用方持锁）：fea.csv fsync 后关闭；再试一次把暂存的行并回主文件（并不回的记进 unmerged_files）；
    status 非空时合并之后**再写一次 meta**（unmerged_files / write_warnings / ended_ms / schema_version），
    然后 safe_io.write_manifest(会话目录)（各文件 sha256 / 字节数 / 行数，备份校验用；safe_io 还没有该函数时跳过）。"""
    global _fea_file, _fea_writer
    if _fea_file:
        _fsync_fea()
        try:
            _fea_file.close()
        except OSError:
            pass
    _fea_file = None
    _fea_writer = None
    if _session_dir is None:
        return
    unmerged = []
    for name in _CSV_HEADERS:                        # 结束时再试一次把暂存的行并回主文件
        p = _session_dir / name
        pend = safe_io.pending_path(p)
        if pend.exists():
            if not safe_io.merge_pending(p):
                unmerged.append(pend.name)
                _state["write_warning"] = (f"{name} 仍有暂存行在 {pend.name}，关闭占用后手工合并"
                                           f"（若有 {pend.stem}.merged.json，跳过其中记的前 N 行）")
                _remember_warning(_state["write_warning"])
            elif pend.exists():
                _state["write_warning"] = (f"{name} 的暂存行已全部并回，但 {pend.name} 被占用删不掉："
                                           "关闭占用后直接删除它，不要再合并")
                _remember_warning(_state["write_warning"])
        # 本会话之后不会再写这些文件：不再跟踪它们的降级状态（否则以后每场的 write_warning 都清不掉）
        safe_io.forget(p)
    if not status:
        return
    _run_private["unmerged_files"] = unmerged
    try:
        _write_meta(status)
    except Exception:                                # noqa: BLE001
        logger.exception("收尾时写 meta 失败")
    fn = getattr(safe_io, "write_manifest", None)
    if fn is not None:
        try:
            fn(_session_dir)
        except Exception:                            # noqa: BLE001 —— manifest 只是校验用，不能挡住收尾
            logger.exception("写 manifest.json 失败")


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
    _remember_warning(msg)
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


def _event(kind: str, detail: str = "", stim: dict | None = None, src: str = "server", ts_ms: int | None = None) -> bool:
    """写一行 events.csv。stim 不给时取当前阶段的刺激（迟到确认等已离开刺激阶段的事件要显式给出）。
    src：server（缺省）/ operator / watch（操作员标注、watch 日志，见 add_note）。返回是否写进（含暂存）。"""
    run = _state.get("run")
    if _state["mode"] != "sequence" or not run:
        return False
    stim = stim or _state["stimulus"] or {}
    return _append("events.csv", EVENTS_HEADER,
                   [_now_ms() if ts_ms is None else ts_ms, run["index"], _state["phase"], kind, stim.get("id", ""),
                    stim.get("scene_id", ""), stim.get("line", ""), stim.get("condition", ""), detail, src, ""])


def add_note(kind: str, text: str = "", value=None, src: str = "operator") -> dict:
    """运行中的操作员标注（B2）/ watch 日志（B3）→ events.csv 一行 event=op_note，
    detail = "kind=<k>[ value=<v>][ <text>]"，src = operator / watch，trial / phase / stimulus_id 取当前。

    kind ∈ NOTE_KINDS（watch 只允许 src=watch）；kind=fms 时 value 必须是 0–20 的整数（Fast Motion Sickness）；
    text 去掉换行、截到 300 字。参数不对 → ValueError（400）；没有在运行的实验 → RuntimeError（409）。
    返回 {ok: true, ts_ms}。"""
    kind = str(kind or "").strip()
    src = str(src or "operator").strip()
    if src not in NOTE_SRCS:
        raise ValueError("src 只能是 operator / watch")
    if kind not in NOTE_KINDS:
        raise ValueError("kind 只能是 " + " / ".join(k for k in NOTE_KINDS if k != "watch"))
    if (kind == "watch") != (src == "watch"):
        raise ValueError("kind=watch 只用于 watch 日志（src=watch）")
    v = None
    if kind == "fms":
        if isinstance(value, bool) or value is None or value == "":
            raise ValueError("FMS 需要 0–20 的整数")
        try:
            f = float(value)
        except (TypeError, ValueError):
            raise ValueError("FMS 需要 0–20 的整数")
        if not math.isfinite(f) or f != int(f) or not 0 <= f <= 20:
            raise ValueError("FMS 需要 0–20 的整数")
        v = int(f)
    text = " ".join(str(text or "").split())[:300]
    detail = f"kind={kind}" + (f" value={v}" if v is not None else "") + (f" {text}" if text else "")
    with _LOCK:
        if _state["mode"] != "sequence" or not _state.get("run") or _session_dir is None:
            raise RuntimeError("没有在运行的实验")
        ts = _now_ms()
        if not _event("op_note", detail=detail, src=src, ts_ms=ts):
            raise RuntimeError("events.csv 写不进（暂存文件也写不进），请检查磁盘与文件占用")
    return {"ok": True, "ts_ms": ts}


def record_events(body: dict) -> dict:
    """头显打点：{offset_ms, events: [{headset_ms, key, stimulus_id, detail}]} → events.csv（event = "evt:"+key）。

    ts_ms = headset_ms + offset_ms（服务器时钟，与 fea.csv 同一换算）；trial 按 stimulus_id 回找最近的试次
    （批量上传会晚到 0.5–1 s，那时可能已进入下一阶段）。只在实验运行中落盘，返回写入条数。
    同一会话里 (headset_ms, key, stimulus_id) 相同的打点只写一次（上传超时重试不会重复）。
    控制类打点（v3）：instructions_done（指导语阶段 → 结束指导语，src=headset）；
    subject_pause（受试者长按 B/Y → 自动暂停 subject_request / 已暂停则升级原因，见 _subject_pause）；
    subject_resume（单人模式：受试者长按扳机 / A → 继续，见 _subject_resume）；
    subject_quit（受试者按「実験をやめる」并确认 → 按 participant_request 停止，见 _subject_quit；打点早于本场开始的不算）。
    """
    global _instr_src
    try:
        offset = int(body.get("offset_ms") or 0)
    except (TypeError, ValueError):
        offset = 0
    written = 0
    with _LOCK:
        run = _state.get("run")
        if _state["mode"] != "sequence" or not run or _session_dir is None:
            return {"ok": True, "written": 0}
        # 实例绑定（规格 H）：头显带 instance_id 时，别的实例的打点不写（instructions_done / subject_pause 也不生效）
        if not _accept_instance(_conv("str", body.get("instance_id")), "event", _now_ms()):
            return {"ok": False, "written": 0, "error": "foreign_instance"}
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
            if key == "instructions_done" and _state["phase"] == "instructions":
                _instr_src = "headset"
            elif key == "subject_pause":
                _subject_pause()
            elif key == "subject_resume":
                _subject_resume(hms + offset)
            elif key == "subject_quit" and hms + offset >= int(run.get("started_ms") or 0) - 1000:
                _subject_quit(str(e.get("detail") or ""))
    return {"ok": True, "written": written}


def _log_stimulus(it: dict) -> None:
    """试次结束时写一行 stimulus.csv（onset 取头显确认开始呈现的时刻）。"""
    s = it["stimulus"]
    on, off = it["onset_ms"], it["offset_ms"]
    _append("stimulus.csv", STIMULUS_HEADER,
            [on, s["id"], s["condition"], off, off - on, s.get("scene_id", ""), it["trial"], s["line"],
             it["attempt"], it["fea_cov"], it["quality"], it["onset_src"], s.get("kind", ""),
             s.get("trial_class", "immersive"), int(bool(it["exposed"])), int(bool(it["interrupted"])),
             int(it["paused_ms"]), s.get("sha", ""), s["condition"]])


def _fea_rate_measured():
    """本会话实测 blendshape 帧率：相邻 headset_ms 差的中位数换算成 Hz（样本太少时为 None）。"""
    total = sum(_rate_hist.values())
    if total < 10:
        return None
    half, acc = total / 2, 0
    for d in sorted(_rate_hist):
        acc += _rate_hist[d]
        if acc >= half:
            return round(1000.0 / d, 1)
    return None


def _write_meta_file(path, meta: dict) -> bool:
    """meta.json 原子写；safe_io 支持 keep_bak 时替换前把旧文件留成 meta.json.bak（H）。"""
    try:
        return safe_io.write_json_atomic(path, meta, keep_bak=True)
    except TypeError:                   # safe_io 还没有 keep_bak 参数
        return safe_io.write_json_atomic(path, meta)


def _headset_meta(priv: dict) -> dict:
    """meta.headset（调用方持锁）：运行中汇总的头显信息 + 本会话 sdk_ms 冻结最长时长 sdk_max_freeze_ms（有 sdk_ms 时）。"""
    h = dict(priv.get("headset") or {})
    if _sdk_sess.get("n"):
        h["sdk_max_freeze_ms"] = int(_sdk_sess.get("max_freeze_ms", 0))
    return h


def _write_meta(status: str) -> None:
    """写 meta.json（调用方持锁）。每次写之前先 fsync fea.csv（H）。"""
    run = _state.get("run")
    if not run or _session_dir is None:
        return
    _fsync_fea()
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
        "headset": _headset_meta(priv), "fea_rate_measured": rate, "backend_rev": priv.get("backend_rev", ""),
        "forced_checks": priv.get("forced_checks") or [], "est_total_s": run.get("est_total_s"),
        "est_expected_s": run.get("est_expected_s"), "est_upper_s": run.get("est_upper_s"),
        # 附加信息（只增不改）
        "elapsed_s": run.get("elapsed_s") if status != "running" else round(_run_elapsed(), 1),
        "lang": priv.get("lang", ""), "preflight_failed": priv.get("preflight_failed") or [],
        # 头显语音提示（2026-12-03）：{enabled, lang, available, rev, speaker, credit, n, total_s, min_s}
        "voice": priv.get("voice_info") or {"enabled": False},
        # 单人模式（2026-12-03）：没有实验员在场；受试者自己继续的暂停在 events.csv 的 resume 里记 src=headset
        "solo": bool(run.get("solo")),
        # 谁点的开始（2026-12-03）：web = 网页 ⑤；headset = 头显空闲卡片「実験を開始」（headset_start）
        "start_src": run.get("start_src") or "web",
        "resume_chain": run.get("resume_chain", []), "quality_counts": dict(collections.Counter(
            it["quality"] for it in _items if it["quality"])),
        # v3（规格 H）
        "schema_version": SCHEMA_VERSION, "ended_ms": run.get("ended_ms"),
        "purpose": run.get("purpose") or ("pilot" if run.get("pilot") else "formal"),
        "cb_index": run.get("cb_index"), "order_scheme": run.get("order_scheme", ""),
        "stop_reason": priv.get("stop_reason", ""), "stop_note": priv.get("stop_note", ""),
        "error": priv.get("error", ""), "resume_gap_s": run.get("resume_gap_s"),
        "stimulus_release": run.get("stimulus_release", ""),
        "unmerged_files": list(priv.get("unmerged_files") or []),
        "write_warnings": list(priv.get("write_warnings") or []),
        "n_main": run.get("n_main"), "n_practice": run.get("n_practice"), "n_closing": run.get("n_closing"),
        "fea_sensor_hz": _sensor_hz_session(), "backend_dirty": priv.get("backend_dirty"),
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
                      "stall_n": it.get("stall_n", 0), "line": it["stimulus"].get("line", ""),
                      "pair_id": it["stimulus"].get("pair_id", ""), "role": it["stimulus"].get("role", "")}
                     for it in _items],
    }
    if run.get("resume_chain_missing"):
        meta["resume_chain_missing"] = run["resume_chain_missing"]
    if not _write_meta_file(_session_dir / "meta.json", meta):
        msg = "meta.json 写不进（可能被其他程序占用），下一个试次结束时会再写"
        _remember_warning(msg)
        if _state["write_warning"] != msg:
            _state["write_warning"] = msg
            _bump()


# ── blendshape ─────────────────────────────────────────────────────────────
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
    """一行 blendshape → (headset_ms, 70 维, conf(2), 附加列(11), ft_src)；格式不对返回 None。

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


def _sdk_flags(parsed: list) -> list:
    """每行 sdk_ms 是否前进（与上一行不同；跨批次接着比，调用方持锁）。没有 sdk_ms 的行（旧 App / 空格子）算前进。
    头显照常每帧发行、但面部追踪没出新帧时 sdk_ms 不变（重复帧）：这种行不算覆盖率、不算传感器更新率（规格 H）。"""
    global _sdk_prev
    out = []
    for _hms, _ws, _conf, extra, _src in parsed:
        sdk = extra[-1]
        if sdk == "":
            out.append(True)
            continue
        out.append(sdk != _sdk_prev)
        _sdk_prev = sdk
    return out


def _note_sensor(parsed: list, adv: list, now: int) -> None:
    """最近 5 s 的传感器统计（sdk_ms 去重后的更新率、eye_valid 比例；开始前检查 fea_hz / gaze 用，调用方持锁）。"""
    n_sdk = n_adv = n_eye = n_valid = 0
    for (_hms, _ws, _conf, extra, _src), a in zip(parsed, adv):
        if extra[-1] != "":
            n_sdk += 1
            n_adv += int(a)
        if extra[1] != "":
            n_eye += 1
            n_valid += int(extra[1] == "1")
    _sensor_recent.append((now, n_sdk, n_adv, parsed[0][0], parsed[-1][0], n_eye, n_valid))
    while _sensor_recent and now - _sensor_recent[0][0] > 5000:
        _sensor_recent.popleft()


def _recent_sensor() -> dict:
    """{sensor_hz, eye_frac, n_eye}：最近 5 s 收到的 blendshape 行（调用方持锁）。sensor_hz = 行速率 × sdk_ms 前进的比例
    （没有 sdk_ms 的旧 App 为 None）；eye_frac = eye_valid=1 的行 / 有 eye_valid 的行（没有为 None）。"""
    now = _now_ms()
    while _sensor_recent and now - _sensor_recent[0][0] > 5000:
        _sensor_recent.popleft()
    rows = list(_sensor_recent)
    n_sdk = sum(r[1] for r in rows)
    n_adv = sum(r[2] for r in rows)
    n_eye = sum(r[5] for r in rows)
    n_valid = sum(r[6] for r in rows)
    hz = None
    sdk_rows = [r for r in rows if r[1]]
    if n_sdk >= 10:
        span = (max(r[4] for r in sdk_rows) - min(r[3] for r in sdk_rows)) / 1000
        if span > 0:
            hz = round((n_sdk - 1) / span * n_adv / n_sdk, 1)
    return {"sensor_hz": hz, "eye_frac": round(n_valid / n_eye, 3) if n_eye else None, "n_eye": n_eye}


def _note_sdk_session(parsed: list, adv: list) -> None:
    """本会话的 sdk_ms 统计（meta.fea_sensor_hz / headset.sdk_max_freeze_ms，调用方持锁）：
    相邻行间隔 < 1 s 的累计时长 span_ms、前进行数 n_adv；sdk_ms 连续不变而行还在来的最长时长 max_freeze_ms。"""
    s = _sdk_sess
    for (hms, _ws, _conf, extra, _src), a in zip(parsed, adv):
        if extra[-1] == "":
            continue
        last = s.get("last_hms")
        if last is not None and 0 < hms - last < 1000:
            s["span_ms"] = s.get("span_ms", 0) + (hms - last)
        s["last_hms"] = hms
        s["n"] = s.get("n", 0) + 1
        if a or s.get("freeze_from") is None:
            s["n_adv"] = s.get("n_adv", 0) + int(a)
            s["freeze_from"] = hms
        else:
            s["max_freeze_ms"] = max(s.get("max_freeze_ms", 0), hms - s["freeze_from"])


def _sensor_hz_session():
    """本会话按 sdk_ms 去重的面部追踪更新率（Hz）；没有 sdk_ms 或样本不足 5 s 为 None（调用方持锁）。"""
    s = _sdk_sess
    if not s.get("n") or s.get("span_ms", 0) < 5000:
        return None
    return round(s.get("n_adv", 0) / (s["span_ms"] / 1000), 1)


def _write_fea_batch(parsed: list, offset: int, adv: list | None = None) -> int:
    """一批 blendshape 行整批写进 fea.csv（调用方持锁），返回写入行数。

    先在内存里格式化好、一次 write + flush；失败时把文件截回本批之前的位置再抛 OSError，
    这样头显用同一 batch_id 重试时不会出现「前半批写了两遍」。计数 / 覆盖率 / 帧率统计只在整批写成后更新。
    adv：每行 sdk_ms 是否前进（_sdk_flags）；不前进的重复帧照常落盘，但不计覆盖率（规格 H）。
    """
    global _fea_rows, _fea_last_flush, _last_hms
    adv = adv if adv is not None else [True] * len(parsed)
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
    _note_sdk_session(parsed, adv)
    for (hms, _ws, _conf, _extra, ft_src), a in zip(parsed, adv):
        ts = hms + offset
        if ft_src != FT_SRC_AUDIO and a:             # 音频驱动的帧 / sdk_ms 没前进的重复帧照常落盘，但不计覆盖率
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
    """头显批量 blendshape：{batch_id, offset_ms, rate_hz, display_hz, rows: [[下标见约定 1.4], ...]}。

    offset_ms = 服务器时钟 − 头显时钟（头显用轮询往返时间估计，取最小往返那次），
    据此把每帧换算到服务器时钟，和 events.csv 对齐。不在实验中时只计帧率不落盘
    （网页上要能在开始前就看到「blendshape 正常」）。
    batch_id 在最近 500 个里出现过的批次直接返回 ok、不写入（头显上传失败会原样重试）。
    行长度不是 84（新）或 73（旧）、权重不是数字的行丢弃并计入 rejected；offset_ms 缺失的批次不落盘。
    实例绑定（规格 H）：实例 = body.instance_id，没有就取 batch_id 冒号前的部分（"<instance_id>:<seq>"）；
    运行中别的实例的批次（绑定实例 3 s 内回报过）→ RuntimeError（app.py 转 409，头显下一秒原样重试；改绑后就收了）。
    sdk_ms 没前进的重复帧照常落盘，但不计覆盖率与传感器更新率（_sdk_flags）。
    """
    global _fea_batch_ms, _rejected_rows
    rows = body.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    bid = str(body.get("batch_id") or "")[:120]
    inst = _conv("str", body.get("instance_id")) or (bid.split(":", 1)[0] if ":" in bid else "")
    now = _now_ms()
    with _LOCK:
        if bid and bid in _batch_seen:
            return {"ok": True, "written": 0, "duplicate": True}
        if not _accept_instance(inst, "fea", now):
            raise RuntimeError(f"foreign_instance：本场绑定的是头显实例 {_bound_inst}，拒收实例 {inst} 的 blendshape")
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
        adv = _sdk_flags(parsed) if parsed else []
        if parsed:
            _fea_recent.append((now, len(parsed)))
            _fea_batch_ms = now
            _note_sensor(parsed, adv, now)
        written = 0
        if parsed and _fea_writer is not None and _state["mode"] == "sequence":
            try:
                written = _write_fea_batch(parsed, offset, adv)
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
    """status 为 running 的 meta：在锁里重新确认它不是当前在跑的会话、并重读一遍文件后才标 aborted，
    然后（锁外）按 events.csv 补写没来得及写的 stimulus.csv 行（_reconstruct_orphan，A5）。

    列表在线程池里跑，可能和 start_sequence 并发：start_sequence 在同一把锁里建目录、设 _state["run"]、
    写 running 的 meta，所以锁里看到的「不是当前会话」才可靠（不能用锁外先取的 session_id 比较）。
    同一会话只有把它从 running 改成 aborted 的那一次调用会去重建，不会重复补行。
    """
    with _LOCK:
        if _is_live_dir(path.parent):
            return m
        cur = _read_meta(path)
        if cur is None or cur.get("status") != "running":
            return cur or m
        cur["status"] = "aborted"
        cur["aborted_ms"] = _now_ms()
        _write_meta_file(path, cur)
    try:
        cur = _reconstruct_orphan(path.parent, cur)
    except Exception:                       # noqa: BLE001 —— 重建失败不能挡住启动 / 会话列表
        logger.exception("重建中断会话 %s 的 stimulus.csv 失败", path.parent)
    try:                                    # 中断的会话也要有 manifest，备份才能按它校验（审查 2026-11-26）
        if hasattr(safe_io, "write_manifest"):
            safe_io.write_manifest(path.parent)
    except Exception:                       # noqa: BLE001
        logger.exception("中断会话 %s 写 manifest 失败", path.parent)
    return cur


_ONSET_MS_RE = re.compile(r"onset_ms=(-?\d+)")
_ONSET_SRC_RE = re.compile(r"onset=(\w+)")


def _csv_header(path) -> list:
    """CSV 第一行（表头）；文件不存在 / 空 / 读不出为 []。"""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return next(csv.reader(f), [])
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def _fea_cov_spans(d, spans: list) -> list:
    """按会话目录的 fea.csv（非音频帧的 timestamp_ms）算每个 [on, off] 的覆盖率（同 _coverage）；读不出为 0。"""
    if not spans:
        return []
    lo, hi = min(a for a, _b in spans), max(b for _a, b in spans)
    ts = []
    try:
        with open(d / "fea.csv", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            hdr = next(rd, [])
            i_ft = hdr.index("ft_src") if "ft_src" in hdr else -1
            i_sdk = hdr.index("sdk_ms") if "sdk_ms" in hdr else -1
            prev_sdk = None
            for r in rd:
                try:
                    t = int(float(r[0]))
                except (ValueError, IndexError):
                    continue
                sdk = r[i_sdk] if 0 <= i_sdk < len(r) else ""
                adv = sdk == "" or sdk != prev_sdk          # sdk_ms 没前进的重复帧不计覆盖率（同 _sdk_flags）
                if sdk != "":
                    prev_sdk = sdk
                if adv and lo <= t <= hi and not (0 <= i_ft < len(r) and r[i_ft] == str(FT_SRC_AUDIO)):
                    ts.append(t)
    except (OSError, csv.Error, UnicodeDecodeError):
        return [0.0] * len(spans)
    ts.sort()
    out = []
    for on, off in spans:
        if off <= on:
            out.append(0.0)
            continue
        n_bins = max(1, math.ceil((off - on) / COVERAGE_BIN_MS))
        a, b = bisect.bisect_left(ts, on), bisect.bisect_right(ts, off)
        out.append(round(len({min(n_bins - 1, (t - on) // COVERAGE_BIN_MS) for t in ts[a:b]}) / n_bins, 3))
    return out


def _merge_orphan_pending(d) -> list:
    """崩溃遗留会话：把各 CSV 的 <name>.pending.csv（文件被 Excel 等占用时暂存的行）并回主文件——进程死掉的会话
    走不到 _close_session，没人再并。返回 (仍没并回的主文件名列表, 是否有暂存文件已并回)。"""
    left, merged = [], False
    for name in _CSV_HEADERS:
        p = d / name
        if safe_io.pending_path(p).exists():
            if safe_io.merge_pending(p):
                merged = True
            else:
                left.append(name)
        safe_io.forget(p)
    return left, merged


def _reconstruct_orphan(d, meta: dict) -> dict:
    """被标 aborted 的会话（后端在试次中途死掉）：events.csv 里有 ack / ack_late 但 stimulus.csv 没有对应
    (trial, stimulus_id) 行的，补写一行（A5）：quality=aborted、exposed=1、onset_ms = 事件 detail 的 onset_ms
    （没有用事件时刻）、offset_ms = 之后第一条 phase 事件的时刻（没有用最后一条事件的时刻）、
    attempt / sha / line / kind / trial_class / scene_id / condition 取 meta.playlist 中该 trial，
    fea_cov 按 fea.csv 现算；并写 events 行 event=reconstructed detail="trial <n> <id>"。
    按已有表头的列名写（旧会话的 stimulus.csv 可能没有后追加的列）。meta.playlist 该项改成 quality=aborted、
    exposed=1，meta.reconstructed = 补写行数。返回（更新后的）meta。
    先把遗留的 *.pending.csv 并回主文件（_merge_orphan_pending）：否则只在暂存文件里的 stimulus 行会被当成缺行
    重复补一行 aborted、只在暂存文件里的 ack 会被漏掉（该曝光哪里都不记）。仍并不回（还被占用）的，
    把暂存文件里的行也读进来一起判（之后补写的行由 safe_io 照常写主文件或暂存文件）。
    并回过行或补写过行时重写 manifest.json。"""
    stim_path = d / "stimulus.csv"
    left, merged = _merge_orphan_pending(d)
    events = _read_csv(d / "events.csv")
    stim_rows = _read_csv(stim_path)
    if "events.csv" in left:
        events = sorted(events + _read_csv(safe_io.pending_path(d / "events.csv")),
                        key=lambda e: _num(e.get("ts_ms"), 0.0) or 0.0)
    if "stimulus.csv" in left:
        stim_rows += _read_csv(safe_io.pending_path(stim_path))
    have = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in stim_rows}
    todo, seen = [], set()
    for i, e in enumerate(events):
        ev = e.get("event") or ""
        if ev not in ("ack", "ack_late"):
            continue
        trial, sid = str(e.get("trial") or ""), e.get("stimulus_id") or ""
        if not sid or (trial, sid) in have or (trial, sid) in seen:
            continue
        seen.add((trial, sid))
        det = e.get("detail") or ""
        ts = _num(e.get("ts_ms"))
        mo = _ONSET_MS_RE.search(det)
        on = int(mo.group(1)) if mo else int(ts or 0)
        off = next((_num(f.get("ts_ms")) for f in events[i + 1:] if f.get("event") == "phase"), None)
        if off is None:
            off = _num(events[-1].get("ts_ms"))
        off = max(on, int(off if off is not None else on))
        if ev == "ack":
            ms = _ONSET_SRC_RE.search(det)
            src = ms.group(1) if ms else "server"
        else:
            src = "timeout" if "after_timeout" in det else "none"
        todo.append((trial, sid, on, off, src, e))
    if not todo:
        if merged:
            _write_orphan_manifest(d)
        return meta
    covs = _fea_cov_spans(d, [(on, off) for _t, _s, on, off, _src, _e in todo])
    pl = {str(x.get("trial")): x for x in (meta.get("playlist") or []) if isinstance(x, dict)}
    s_hdr = _csv_header(stim_path) or STIMULUS_HEADER
    e_hdr = _csv_header(d / "events.csv") or EVENTS_HEADER
    for (trial, sid, on, off, src, e), cov in zip(todo, covs):
        pe = pl.get(trial) or {}
        if pe.get("stimulus_id") not in (None, "", sid):
            pe = {}
        line = pe.get("line") or (sid.rsplit(":", 1)[1] if ":" in sid else "catalog")
        cond = pe.get("condition") or e.get("condition") or ""
        vals = {"onset_ms": on, "image_id": sid, "target_emotion": cond, "offset_ms": off, "dwell_ms": off - on,
                "scene_id": pe.get("scene_id") or e.get("scene_id") or "", "trial": trial, "line": line,
                "attempt": pe.get("attempt") or 1, "fea_cov": cov, "quality": "aborted", "onset_src": src,
                "kind": pe.get("kind") or "", "trial_class": pe.get("trial_class") or "immersive",
                "exposed": 1, "interrupted": 0, "paused_ms": 0, "sha": pe.get("sha") or "", "condition": cond}
        safe_io.append_row(stim_path, s_hdr, [vals.get(h, "") for h in s_hdr])
        ev = {"ts_ms": _now_ms(), "trial": trial, "phase": "", "event": "reconstructed", "stimulus_id": sid,
              "scene_id": vals["scene_id"], "line": line, "condition": cond, "detail": f"trial {trial} {sid}",
              "src": "server", "headset_ms": ""}
        safe_io.append_row(d / "events.csv", e_hdr, [ev.get(h, "") for h in e_hdr])
        if pe:
            pe.update(quality="aborted", exposed=1)
    for name in ("stimulus.csv", "events.csv"):
        safe_io.forget(d / name)
    with _LOCK:
        cur = _read_meta(d / "meta.json") or meta
        cur_pl = {str(x.get("trial")): x for x in (cur.get("playlist") or []) if isinstance(x, dict)}
        for trial, sid, *_rest in todo:
            x = cur_pl.get(trial)
            if x is not None and x.get("stimulus_id") in (None, "", sid):
                x.update(quality="aborted", exposed=1)
        qc = dict(cur.get("quality_counts") or {})
        qc["aborted"] = qc.get("aborted", 0) + len(todo)
        cur["quality_counts"] = qc
        cur["reconstructed"] = int(cur.get("reconstructed") or 0) + len(todo)
        _write_meta_file(d / "meta.json", cur)
    logger.info("会话 %s：按 ack 事件补写 %d 行 aborted 试次", d, len(todo))
    _write_orphan_manifest(d)
    return cur


def _write_orphan_manifest(d) -> None:
    """中断会话重建 / 并回暂存行之后重写 manifest.json（safe_io 还没有 write_manifest 时跳过；失败只记日志）。"""
    fn = getattr(safe_io, "write_manifest", None)
    if fn is not None:
        try:
            fn(d)
        except Exception:                   # noqa: BLE001
            logger.exception("写 manifest.json 失败")


def mark_orphaned_sessions() -> int:
    """后端启动时：status 仍为 running、但不是当前在跑的会话 → 标成 aborted，并补写崩溃时没来得及写的
    stimulus.csv 行（_reconstruct_orphan）。返回标记数。"""
    if not config.CAPTURE_DIR.exists():
        return 0
    n = 0
    for p in config.CAPTURE_DIR.glob("*/*/meta.json"):
        m = _read_meta(p)
        if m and m.get("source") == "stimlib" and m.get("status") == "running":
            if _mark_if_orphan(p, m).get("status") == "aborted":
                n += 1
    if n:
        logger.info("把 %d 个中断遗留的 running 会话标为 aborted", n)
    return n


def _read_review(d) -> dict:
    return _read_json(d / "review.json") or {}


# ── 会话 QC 与结论（规格 H2）────────────────────────────────────────
# 与 DataSet/MyDataSet/capture_io.py / qc_sessions.py 是同一套规则（后端不能 import DataSet 下的脚本）：改一处同步另一处
CONSENT_REQUIRED_FROM_MS = 1795532400000     # 2026-11-25 00:00 JST：之后开始的正式会话没勾一般同意 → 不计入（no_consent）
WITHDRAWN_FILE = "_withdrawn.json"           # Capture/_withdrawn.json（withdraw_subject.py 追加）
_QC_FILES = ("meta.json", "stimulus.csv", "selfreport.csv", "events.csv", "posed.csv", "fea.csv", "manifest.json")


def _qc_sig(d) -> tuple:
    """会话目录里 QC 用到的文件的 (名字, mtime_ns, 大小) + 残留暂存文件名：变了才重算 _session_qc。"""
    sig = []
    for name in _QC_FILES:
        try:
            st = os.stat(d / name)
            sig.append((name, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((name, 0, -1))
    sig.append(tuple(_leftovers(d)))
    return tuple(sig)


def _leftovers(d) -> list:
    """会话目录残留的 *.pending.csv / *.tmp / *.merged.json（暂存行没并回 / 写到一半）。"""
    try:
        return sorted(p.name for p in d.iterdir()
                      if p.name.endswith((".pending.csv", ".tmp", ".merged.json")))
    except OSError:
        return []


def _focus_intervals(events: list) -> list:
    """focus 事件 → App 失焦区间 [(开始, 结束)]："lost|paused since_ms=<n>" 开始（取 since_ms），到其后第一个
    "acquired" 结束；没有的延续到 +inf（同 capture_io.focus_intervals）。"""
    rows = []
    for e in events:
        if (e.get("event") or "") != "focus":
            continue
        t = _num(e.get("ts_ms"))
        if t is None:
            continue
        det = (e.get("detail") or "").strip()
        if det.startswith(("lost", "paused")):
            m = re.search(r"since_ms=(-?\d+)", det)
            rows.append((t, "start", float(m.group(1)) if m else t))
        elif det.startswith(("acquired", "ignored")):       # ignored：强制越过失焦误报（_close_unfocus_forced）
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
        out.append((start, math.inf))
    return out


def _phase_spans(events: list, phase: str) -> list:
    """某阶段每次的 [开始, 结束)：结束 = 下一条 phase 事件；停在该阶段时取其后最后一条事件（同 capture_io.phase_spans）。"""
    prows = sorted(((t, e.get("phase") or "") for e in events
                    if e.get("event") == "phase" and (t := _num(e.get("ts_ms"))) is not None), key=lambda x: x[0])
    all_ts = sorted(t for t in (_num(e.get("ts_ms")) for e in events) if t is not None)
    spans = []
    for i, (t, ph) in enumerate(prows):
        if ph != phase:
            continue
        if i + 1 < len(prows):
            end = prows[i + 1][0]
        else:
            later = [x for x in all_ts if x > t]
            end = later[-1] if later else t
        spans.append((t, end))
    return spans


def _subtract(a: float, b: float, excluded: list) -> list:
    """[a, b) 减去 excluded 区间后的子段。"""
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
    return cur


def _max_fea_gap_s(ts: list, events: list):
    """暂停 / 休息 / App 失焦以外最长的 blendshape 空档（秒；同 qc_sessions._max_gap_outside_pauses）。
    会话范围 = 第一条 phase 事件 → 最后一条事件（崩溃重启时补写的 reconstructed 事件不算）；首帧之前、末帧之后也算；
    自动暂停的区间往前多算 AUTO_PAUSE_LEAD_MS（停传到判出自动暂停之间是同一次掉线）。没有 phase 事件为 None。"""
    pts_ev = [t for e in events if e.get("event") == "phase" and (t := _num(e.get("ts_ms"))) is not None]
    all_ts = [t for e in events if e.get("event") != "reconstructed" and (t := _num(e.get("ts_ms"))) is not None]
    if not pts_ev or not all_ts:
        return None
    lo, hi = min(pts_ev), max(all_ts)
    if hi <= lo:
        return 0.0
    lead = [(t0 - AUTO_PAUSE_LEAD_MS, t0) for e in events
            if e.get("event") == "auto_pause" and (t0 := _num(e.get("ts_ms"))) is not None]
    excl = sorted(_pause_intervals(events) + _focus_intervals(events) + _phase_spans(events, "break")
                  + _phase_spans(events, "done") + lead)
    a, b = bisect.bisect_left(ts, lo), bisect.bisect_right(ts, hi)
    pts = [lo] + ts[a:b] + [hi]
    best = 0.0
    for x, y in zip(pts, pts[1:]):
        d = y - x
        if d <= best:
            continue
        if d > 1000:                        # 只细看 > 1 s 的空档
            for s, e in _subtract(x, y, excl):
                best = max(best, e - s)
        else:
            best = d
    return round(best / 1000.0, 3)


def _fea_scan(d) -> dict:
    """fea.csv → {ts: 非音频帧的服务器时间（升序）, offset_span_ms: timestamp_ms − headset_ms 的范围}（读不出为空）。"""
    ts, lo, hi = [], None, None
    try:
        with open(d / "fea.csv", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            hdr = next(rd, [])
            i_ft = hdr.index("ft_src") if "ft_src" in hdr else -1
            i_hms = hdr.index("headset_ms") if "headset_ms" in hdr else -1
            audio = str(FT_SRC_AUDIO)
            for r in rd:
                try:
                    t = int(float(r[0]))
                except (ValueError, IndexError):
                    continue
                if 0 <= i_hms < len(r) and r[i_hms]:
                    try:
                        off = t - int(float(r[i_hms]))
                        lo = off if lo is None or off < lo else lo
                        hi = off if hi is None or off > hi else hi
                    except ValueError:
                        pass
                if not (0 <= i_ft < len(r) and r[i_ft] == audio):
                    ts.append(t)
    except (OSError, csv.Error, UnicodeDecodeError):
        return {"ts": [], "offset_span_ms": None}
    ts.sort()
    return {"ts": ts, "offset_span_ms": (hi - lo) if lo is not None else None}


def _manifest_state(d) -> dict:
    """manifest.json 校验（safe_io.verify_manifest）→ {has, changed, missing, error}。没有 manifest（旧会话 / 进行中）→ has=False。"""
    p = d / "manifest.json"
    if not p.exists():
        return {"has": False, "changed": [], "missing": [], "error": ""}
    man = _read_json(p)
    fn = getattr(safe_io, "verify_manifest", None)
    if man is None or fn is None:
        return {"has": True, "changed": [], "missing": [], "error": "" if fn is None else "manifest.json 读不出"}
    try:
        v = fn(man, d)
    except Exception as e:                  # noqa: BLE001
        return {"has": True, "changed": [], "missing": [], "error": f"校验失败：{e}"}
    return {"has": True, "changed": list(v.get("mismatched") or []), "missing": list(v.get("missing") or []),
            "error": str(v.get("error") or "")}


def _row_cond(r: dict) -> str:
    return r.get("condition") or r.get("target_emotion") or ""


def _session_qc_base(d, meta: dict) -> dict:
    """_session_qc 里只取决于会话文件的部分（按 _qc_sig 缓存）。下划线开头的键给 _add_verdicts 用，之后去掉。"""
    stim = _read_csv(d / "stimulus.csv")
    reports = _read_csv(d / "selfreport.csv")
    rated = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in reports}
    counts = collections.Counter(r.get("quality") or "" for r in stim)

    def attempt_of(r):
        try:
            return int(float(r.get("attempt") or 1))
        except ValueError:
            return 1
    main_rows = [r for r in stim if (r.get("trial_class") or "immersive") not in SIDE_CLASSES]
    usable_rows = [r for r in main_rows if r.get("quality") == "ok" and attempt_of(r) == 1
                   and (str(r.get("trial") or ""), r.get("image_id") or "") in rated]
    playlist = [p for p in (meta.get("playlist") or []) if isinstance(p, dict)]
    pl_main = [p for p in playlist if (p.get("trial_class") or "immersive") not in SIDE_CLASSES]
    planned: dict = {}                       # 正式刺激 id → 条件（按 playlist 首次出现）
    for p in pl_main:
        sid = str(p.get("stimulus_id") or "")
        if sid:
            planned.setdefault(sid, str(p.get("condition") or ""))
    if not playlist:                         # 很旧的 meta 没有 playlist：按 stimulus.csv
        for r in main_rows:
            if r.get("image_id"):
                planned.setdefault(r["image_id"], _row_cond(r))
    done = {str(p.get("stimulus_id") or "") for p in pl_main if p.get("status") == "rated" and p.get("quality") == "ok"}
    done |= {r.get("image_id") or "" for r in main_rows
             if r.get("quality") == "ok" and (str(r.get("trial") or ""), r.get("image_id") or "") in rated}
    events = _read_csv(d / "events.csv")
    n_auto = sum(1 for r in events if r.get("event") == "auto_pause")
    n_focus = sum(1 for r in events if r.get("event") == "focus"
                  and (r.get("detail") or "").startswith(("lost", "paused")))
    posed = _judge_posed(d, meta, events)
    by_class = collections.Counter(r.get("emotion") or "" for r, ok, _w in posed if ok)
    posed_by_class = {e: by_class.get(e, 0) for e in protocol.POSED_ORDER}
    fs = _fea_scan(d)
    settings = meta.get("settings") or {}
    purpose = _meta_purpose(meta)
    st = str(meta.get("status") or "")
    return {
        "usable_trials": len(usable_rows), "n_trials": len(stim), "n_rated": len(rated),
        "n_ok": counts["ok"], "n_bad": counts["bad"], "n_not_shown": counts["not_shown"],
        "n_skipped": counts["skipped"], "n_interrupted": counts["interrupted"], "n_aborted": counts["aborted"],
        "n_practice": sum(1 for r in stim if r.get("trial_class") == "practice"),
        "n_closing": sum(1 for r in stim if r.get("trial_class") == "closing"),
        "fea_rate_measured": meta.get("fea_rate_measured"), "fea_sensor_hz": meta.get("fea_sensor_hz"),
        "n_auto_pause": n_auto, "n_focus_lost": n_focus,
        "n_posed": len(posed), "n_posed_usable": sum(1 for _r, ok, _w in posed if ok),
        "n_posed_interrupted": sum(1 for _r, _ok, why in posed if why == "posed_interrupted"),
        # 规格 H2
        "planned_main": len(planned),
        "usable_by_condition": dict(collections.Counter(_row_cond(r) for r in usable_rows)),
        "planned_by_condition": dict(collections.Counter(planned.values())),
        "posed_by_class": posed_by_class,
        "posed_classes_ok": sum(1 for n in posed_by_class.values() if n),
        "missing_stimuli": sorted(s for s in planned if s not in done),
        "max_fea_gap_s": _max_fea_gap_s(fs["ts"], events),
        "offset_span_ms": fs["offset_span_ms"],
        "end_status": st, "stop_reason": str(meta.get("stop_reason") or ""),
        "n_foreign_instance": sum(1 for r in events if r.get("event") == "foreign_instance"),
        "verdict": "", "verdict_reasons": [], "subject_usable_total": None,
        # 给 _add_verdicts 用（之后去掉）
        "_posed_planned": int(_num(settings.get("posed_reps"), 0) or 0) > 0 and purpose != "norming",
        "_ended_ms": _num(meta.get("ended_ms")) or _num(meta.get("aborted_ms")) or _num(meta.get("updated_ms")),
        # 结尾部分（_add_verdicts 判 end_only 续跑用，同 _resume_plan）：有流程快照才能续跑；结束刺激 id（playlist 的
        # trial_class=closing）、本场曝光过的刺激、计划了结束静息（settings.rest_end_s：续跑那场在链上做过时已记 0）与做完没有
        "_has_snapshot": isinstance(meta.get("protocol"), dict),
        "_closing_planned": sorted({str(p.get("stimulus_id") or "") for p in playlist
                                    if p.get("trial_class") == "closing" and p.get("stimulus_id")}),
        "_shown": sorted(_session_exposures(d, stim, events)),
        "_rest_end_planned": (_num(settings.get("rest_end_s"), 0.0) or 0.0) > 0,
        "_rest_end_done": _rest_end_completed(events),
        "_leftovers": _leftovers(d), "_manifest": _manifest_state(d),
        "_unmerged": list(meta.get("unmerged_files") or []), "_write_warnings": list(meta.get("write_warnings") or []),
    }


def _session_qc(d, meta: dict) -> dict:
    """qc 摘要（会话列表 / 详情 / 结束横幅共用）。可用试次 = 正式试次（不是 practice / closing）里 quality 为 ok、
    attempt 为 1 且已评分（约定 2.5，网页与 prepare_trial_dataset 同一规则）。
    表演段：n_posed 总段数、n_posed_usable 可用段数、n_posed_interrupted 因暂停 / 截断不可用的段数（_posed_usable）。
    规格 H2：planned_main（playlist 里正式刺激的不同 id 数）、usable_by_condition / planned_by_condition、
    posed_by_class（{类别: 可用段数}）/ posed_classes_ok、missing_stimuli（从没完成过的正式刺激：没有 ok 且已评分的试次）、
    max_fea_gap_s（暂停 / 休息 / 失焦以外最长 blendshape 空档）、offset_span_ms（fea.csv timestamp_ms − headset_ms 的范围）、
    end_status（= meta.status）、stop_reason；verdict / verdict_reasons / subject_usable_total 由 _add_verdicts 填
    （单独调用时 verdict 为空）。只取决于会话文件的部分按文件签名缓存。"""
    key = os.path.normcase(os.path.abspath(d))
    sig = _qc_sig(d)
    hit = _qc_cache.get(key)
    if hit and hit[0] == sig:
        base = hit[1]
    else:
        base = _session_qc_base(d, meta)
        if len(_qc_cache) > 2000:
            _qc_cache.clear()
        _qc_cache[key] = (sig, base)
    return json.loads(json.dumps(base, default=str))


def _withdrawn_subjects() -> set:
    """Capture/_withdrawn.json 列出的受试者（小写）。读取用 safe_io.read_withdrawn（utf-8-sig；读不出只记日志，
    这里的调用方是 QC / 续跑判断；开始实验另有 _withdrawn_block 硬拒绝）。审查 2026-11-26。"""
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    if reg["error"]:
        logger.warning("撤回名单读不出：%s", reg["error"])
    return set(reg["ids"])


def _withdrawn_block(subject_id: str) -> str:
    """开始 / 续跑前的硬检查（force / force_keys 都不能越过）：撤回名单读不出，或该 ID 在名单里（含归一后相同的
    p7 / P07 / P-007）→ 返回拒绝说明；否则空串。防止已撤回的受试者被继续采集、Capture/<id> 被重新建出来。"""
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    if reg["error"]:
        return f"撤回名单读不出（{reg['error']}）：修好 Capture/_withdrawn.json 再开始"
    if safe_io.withdrawn_match(reg, subject_id):
        return f"受试者 {subject_id} 已撤回同意（在撤回名单里，或与名单里的 ID 归一后相同）：不能再采集，换新的受试者 ID"
    return ""


def _read_json_any(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _consent_ok(meta: dict) -> bool:
    si = meta.get("subject_info") if isinstance(meta.get("subject_info"), dict) else {}
    c = si.get("consent")
    if isinstance(c, dict):
        return c.get("general") is True
    return si.get("consent_general") is True


def _effective_purpose(meta: dict, review: dict) -> str:
    """会话用途：meta（_meta_purpose），review.json 的 pilot 覆盖它（norming 不变；同 capture_io.session_purpose）。"""
    p = _meta_purpose(meta)
    if isinstance(review, dict) and isinstance(review.get("pilot"), bool) and p != "norming":
        p = "pilot" if review["pilot"] else "formal"
    return p


def _add_verdicts(entries: list, now_ms: int | None = None) -> None:
    """entries = [(meta, qc, review)]（同一批会话，至少包含该受试者的全部会话）：填 qc 的 subject_usable_total、
    verdict、verdict_reasons（规格 H2；与 qc_sessions.add_verdicts 同一规则），并去掉 qc 里下划线开头的键。

    verdict 按此顺序取第一个成立的，verdict_reasons 列出全部成立的（中文）：
      resume_recommended  status 为 error / aborted，或 stopped 且 stop_reason ∈ {technical, operator}（旧会话没记原因按
                          operator），kind=protocol，结束 ≤ 2 h，还没被续跑过，且还有没完成的正式刺激——或正式试次
                          都已完成、结尾部分没做完（_resume_plan end_only 有事可做：计划了表演校准、不是 norming 且
                          续跑链上 7 类没齐；有没曝光过的结束刺激；计划了结束静息且链上没做完；要有流程快照）
      below_min_trials    （只对正式会话）该受试者所有计入的正式会话（purpose=formal、不是 compare / 被排除 / 撤回 /
                          没同意）的可用试次之和 < MIN_TRIALS
      posed_incomplete    计划了表演校准（posed_reps > 0、不是 norming）但续跑链合计可用的类别 < 7
      check_data          有 unmerged_files / write_warnings / 残留暂存文件 / manifest 校验不过 / 暂停以外 blendshape 空档 > 2 s
      ok                  以上都不成立
    进行中的会话、撤回的受试者：verdict 为空串（reasons 写明）。
    """
    now_ms = now_ms or _now_ms()
    withdrawn = _withdrawn_subjects()

    def subj(m):
        return str(m.get("subject_id") or "").lower()
    for m, _q, rv in entries:
        if isinstance(rv, dict) and rv.get("withdrawn") is True:
            withdrawn.add(subj(m))           # 撤回是受试者级的
    by_key = {(subj(m), str(m.get("session_id") or "")): m for m, _q, _rv in entries}
    resumed = {(subj(m), str(m.get("resumed_from"))) for m, _q, _rv in entries if m.get("resumed_from")}

    def root(m):
        k, seen = (subj(m), str(m.get("session_id") or "")), set()
        while True:
            rf = str(by_key.get(k, {}).get("resumed_from") or "")
            if not rf or (k[0], rf) not in by_key or rf in seen:
                return k
            seen.add(rf)
            k = (k[0], rf)
    chain_posed: dict = {}
    for m, q, _rv in entries:
        acc = chain_posed.setdefault(root(m), collections.Counter())
        acc.update({c: n for c, n in (q.get("posed_by_class") or {}).items() if n})
    q_of = {(subj(m), str(m.get("session_id") or "")): q for m, q, _rv in entries}

    def end_left(m, q) -> list:
        """正式试次都已完成时续跑还要补的结尾部分（同 _resume_plan end_only，按本场及其前序会话 = _chain_history）。"""
        if not q.get("_has_snapshot"):
            return []
        anc, k, seen = [], (subj(m), str(m.get("session_id") or "")), set()
        while k in q_of and k[1] not in seen:
            seen.add(k[1])
            anc.append(q_of[k])
            k = (k[0], str(by_key[k].get("resumed_from") or ""))
        left = []
        if q.get("_posed_planned"):
            posed = collections.Counter()
            for a in anc:
                posed.update({c: n for c, n in (a.get("posed_by_class") or {}).items() if n})
            n_ok = sum(1 for c in protocol.POSED_ORDER if posed.get(c))
            if n_ok < len(protocol.POSED_ORDER):
                left.append(f"表演校准 {n_ok}/{len(protocol.POSED_ORDER)} 类")
        shown = {x for a in anc for x in a.get("_shown") or []}
        closing = {x for a in anc for x in a.get("_closing_planned") or []} - shown
        if closing:
            left.append(f"结束刺激 {len(closing)} 个没放")
        if q.get("_rest_end_planned") and not any(a.get("_rest_end_done") for a in anc):
            left.append("结束静息没做完")
        return left
    subj_total = collections.Counter()
    for m, q, rv in entries:
        s = subj(m)
        purpose = _effective_purpose(m, rv)
        counted = (purpose == "formal" and (m.get("kind") or "protocol") != "compare" and s not in withdrawn
                   and not (isinstance(rv, dict) and rv.get("exclude") is True)
                   and not ((_num(m.get("created_ms")) or 0) >= CONSENT_REQUIRED_FROM_MS and not _consent_ok(m)))
        if counted:
            subj_total[s] += int(q.get("usable_trials") or 0)
    for m, q, rv in entries:
        s = subj(m)
        q["subject_usable_total"] = subj_total.get(s, 0)
        chain_ok = sum(1 for c in protocol.POSED_ORDER if chain_posed[root(m)].get(c))
        st = str(m.get("status") or "")
        reasons = {}
        if st == "running":
            q["verdict"], q["verdict_reasons"] = "", ["会话进行中"]
        elif s in withdrawn:
            q["verdict"], q["verdict_reasons"] = "", ["受试者已撤回同意（withdrawn），不判结论"]
        else:
            why = str(m.get("stop_reason") or "") or "operator"
            missing = q.get("missing_stimuli") or []
            ended = q.get("_ended_ms")
            if ((st in ("error", "aborted") or (st == "stopped" and why in RESUMABLE_STOP))
                    and (m.get("kind") or "protocol") == "protocol" and ended
                    and now_ms - ended <= RESUME_WINDOW_MS and (s, str(m.get("session_id") or "")) not in resumed):
                label = {"error": "后端出错中断", "aborted": "后端进程中断", "stopped": f"停止（{why}）"}.get(st, st)
                left = [] if missing else end_left(m, q)
                if missing:
                    reasons["resume_recommended"] = (f"{label}，还有 {len(missing)} 个正式刺激没完成，结束不到 "
                                                     f"{RESUME_WINDOW_MS // 3600000} 小时：建议续跑")
                elif left:
                    reasons["resume_recommended"] = (f"{label}，正式试次都已完成、结尾部分没做完（{'、'.join(left)}），"
                                                     f"结束不到 {RESUME_WINDOW_MS // 3600000} 小时：建议续跑（只补结尾）")
            if _effective_purpose(m, rv) == "formal" and q["subject_usable_total"] < protocol.MIN_TRIALS:
                reasons["below_min_trials"] = (f"该受试者正式会话可用试次合计 {q['subject_usable_total']} < "
                                               f"{protocol.MIN_TRIALS}")
            if q.get("_posed_planned") and chain_ok < len(protocol.POSED_ORDER):
                lack = [c for c in protocol.POSED_ORDER if not (q.get("posed_by_class") or {}).get(c)]
                reasons["posed_incomplete"] = (f"表演校准只有 {chain_ok}/7 类可用"
                                               + ("（含续跑链）" if chain_ok != q.get("posed_classes_ok") else "")
                                               + f"（本场缺 {', '.join(lack) or '无'}）")
            cd = []
            if q.get("_unmerged"):
                cd.append(f"未并回的暂存文件 {q['_unmerged']}")
            if q.get("_write_warnings"):
                cd.append(f"写盘警告 {len(q['_write_warnings'])} 条")
            pend = [x for x in q.get("_leftovers") or [] if x.endswith(".pending.csv")]
            if pend:
                cd.append(f"残留 {pend}")
            man = q.get("_manifest") or {}
            if man.get("changed") or man.get("missing") or man.get("error"):
                cd.append("manifest 校验不过（" + ", ".join(
                    [f"改过 {x}" for x in man.get("changed", [])] + [f"缺 {x}" for x in man.get("missing", [])]
                    + ([man["error"]] if man.get("error") else [])) + "）")
            gap = q.get("max_fea_gap_s")
            if gap is not None and gap > GAP_CHECK_S:
                cd.append(f"暂停以外 blendshape 空档 {gap:.1f} s > {GAP_CHECK_S:g} s")
            if cd:
                reasons["check_data"] = "；".join(cd)
            q["verdict"] = next((v for v in VERDICTS if v in reasons), "ok")
            q["verdict_reasons"] = [reasons[v] for v in VERDICTS if v in reasons]
        q["posed_classes_ok_chain"] = chain_ok
        q["leftovers"] = q.get("_leftovers") or []
        q["manifest_ok"] = (None if not (q.get("_manifest") or {}).get("has")
                            else not any((q["_manifest"].get(k)) for k in ("changed", "missing", "error")))
        for k in [k for k in q if k.startswith("_")]:
            q.pop(k, None)


def _backup_info(d) -> dict:
    """会话目录的备份记录 {ok, ts_ms, ...}（backup.session_backup_info；读不出为 {ok: false, ts_ms: null}）。"""
    try:
        from . import backup as _bk
        return _bk.session_backup_info(d)
    except Exception:                       # noqa: BLE001
        return {"ok": False, "ts_ms": None}


def list_sessions() -> list:
    """⑥ 数据：全部刺激库会话，每项附 review（review.json，没有为 {}）、qc 摘要（含规格 H2 的 verdict）与
    backup（{ok, ts_ms, …}，会话目录的 backup.json）。

    status 仍为 running 但不是当前在跑的会话（进程崩溃遗留）就地标成 aborted。
    """
    out = []
    if not config.CAPTURE_DIR.exists():
        return out
    entries = []
    for p in config.CAPTURE_DIR.glob("*/*/meta.json"):
        m = _read_json(p)
        if m is None or m.get("source") != "stimlib":
            continue
        if m.get("status") == "running":
            m = _mark_if_orphan(p, m)
        qc = _session_qc(p.parent, m)
        m.pop("fea_names", None)
        m.pop("fea_columns", None)
        m.pop("playlist", None)
        m["dir"] = str(p.parent.relative_to(config.ROOT)) if p.parent.is_relative_to(config.ROOT) else str(p.parent)
        m["review"] = _read_review(p.parent)
        m["qc"] = qc
        m["backup"] = _backup_info(p.parent)
        entries.append((m, qc, m["review"]))
        out.append(m)
    _add_verdicts(entries)
    out.sort(key=lambda m: m.get("created_ms", 0), reverse=True)
    return out


def session_detail(subject_id: str, session_id: str) -> dict:
    """会话详情：meta、评分、逐试次表（stimulus.csv）、表演段（posed.csv 每行附 usable 0/1 与 drop_reason）、review、
    qc（含 verdict：按该受试者全部会话算 subject_usable_total / 续跑链）、backup。"""
    d = _session_dir_of(subject_id, session_id)
    meta = _read_meta(d / "meta.json")
    if meta is None:
        raise ValueError("会话的 meta.json 读不出来")
    posed = [{**r, "usable": int(ok), "drop_reason": why or ""} for r, ok, why in _judge_posed(d, meta)]
    review = _read_review(d)
    qc = _session_qc(d, meta)
    entries = [(meta, qc, review)]
    try:
        siblings = sorted(p for p in d.parent.glob("*/meta.json") if p.parent != d)
    except OSError:
        siblings = []
    for p in siblings:
        m = _read_json(p)
        if m and m.get("source") == "stimlib":
            entries.append((m, _session_qc(p.parent, m), _read_review(p.parent)))
    _add_verdicts(entries)
    meta.pop("fea_names", None)
    return {"meta": meta, "ratings": _read_csv(d / "selfreport.csv"), "trials": _read_csv(d / "stimulus.csv"),
            "posed": posed, "review": review, "qc": qc, "backup": _backup_info(d)}


# ── 复核（规格 I）────────────────────────────────────────────────────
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
    lo, hi = REVIEW_Q_RANGES.get(k, (-math.inf, math.inf))
    if not lo <= f <= hi:
        raise ValueError(f"questionnaires.{k} 必须在 {lo:g}–{hi:g}（收到 {v}）")
    return int(f) if f == int(f) else f


REVIEW_FIELDS = {"exclude": "bool", "exclude_reason": 500, "pilot": "bool", "notes": 4000,
                 "withdrawn": "bool", "withdrawn_reason": 500}


def save_review(subject_id: str, session_id: str, body: dict, by: str = "") -> dict:
    """POST .../review：{exclude?, exclude_reason?, pilot?, notes?, withdrawn?, withdrawn_reason?,
    questionnaires?: {ssq_total?, panas_pre_pos?, panas_pre_neg?, panas_post_pos?, panas_post_neg?, ipq?}, by?}
    合并写入会话目录下的 review.json，返回合并后的结果（规格 I）。

    持 _LOCK（读-改-写不丢并发的修改）；先全部校验再写：问卷总分越界（ssq_total 0–235.62、panas_* 10–50、
    ipq 0–84）或不是数字 → ValueError（400），什么都不写。withdrawn：受试者撤回同意（数据脚本按 exclude 处理，
    跳过原因 withdrawn）。每个改变了的字段追加一行 review_log.jsonl（会话目录）{ts_ms, field, old, new, by}
    （问卷字段名为 questionnaires.<键>；by = body.by 或参数 by（登录用户），可空）。"""
    d = _session_dir_of(subject_id, session_id)
    body = body or {}
    if not isinstance(body, dict):
        raise ValueError("请求体必须是对象")
    who = " ".join(str(body.get("by") or by or "").split())[:40]
    q_new = None
    if "questionnaires" in body:
        q = body["questionnaires"] or {}
        if not isinstance(q, dict):
            raise ValueError("questionnaires 必须是对象")
        q_new = {k: _num_or_none(k, q[k]) for k in REVIEW_Q_KEYS if k in q}
    with _LOCK:
        cur = _read_review(d)
        new = dict(cur)
        changes = []
        for k, kind in REVIEW_FIELDS.items():
            if k not in body:
                continue
            v = bool(body[k]) if kind == "bool" else str(body[k] or "")[:kind]
            if cur.get(k) != v:
                changes.append((k, cur.get(k), v))
            new[k] = v
        if q_new is not None:
            old_q = dict(cur.get("questionnaires") or {})
            merged = dict(old_q)
            for k, v in q_new.items():
                if old_q.get(k) != v:
                    changes.append((f"questionnaires.{k}", old_q.get(k), v))
                merged[k] = v
            new["questionnaires"] = merged
        ts = _now_ms()
        new["updated_ms"] = ts
        if changes and who:
            new["updated_by"] = who
        if not safe_io.write_json_atomic(d / "review.json", new):
            raise RuntimeError("review.json 写不进，请重试")
        if changes:
            lines = "".join(json.dumps({"ts_ms": ts, "field": f, "old": o, "new": n, "by": who}, ensure_ascii=False)
                            + "\n" for f, o, n in changes)
            try:
                with open(d / "review_log.jsonl", "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(lines)
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError:
                logger.exception("review_log.jsonl 写不进（review.json 已保存）：%s", d)
                # 规格 §I 要求每次修改都有日志：不再静默成功，告诉网页（审查 2026-11-26）
                return {**new, "log_ok": False,
                        "log_warning": "review.json 已保存，但 review_log.jsonl 写不进（修改记录缺一条）：检查文件占用后重新保存一次"}
    return new
