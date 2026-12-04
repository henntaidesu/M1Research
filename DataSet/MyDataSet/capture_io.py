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
    受试者按 Meta 键进了系统菜单，这段 blendshape 不是静息）。
  - 刺激版本：stimulus.csv 的 sha 列（2026-11-23 追加）；旧会话按 meta.playlist 的同一 trial 补（stim_sha）。
    同一 stimulus_id 在不同会话里 sha 不同 = 重新生成过，是不同的刺激内容（sha_warnings）。

v3 规格（2026-11-25，spec §M）追加的规则：
  - 跳过原因（skip_reason，按此顺序取第一条）：
        withdrawn        受试者撤回同意：Capture/_withdrawn.json 里列出的受试者，或该受试者任一会话的
                         review.json withdrawn == true（撤回是受试者级的，整人跳过）。
                         审查 2026-11-26：与名单里的 ID 归一后相同（p7 / P07 / P-007，_norm_subject）也算；
                         名单文件存在却读不出（含手工编辑的 BOM 以外的损坏）→ 脚本以非 0 退出（fail closed）
        meta_unreadable  meta.json 读不出、meta.json.bak 也读不出
        exclude / compare（同上）
        norming          purpose == "norming"（--include-norming 才读）
        pilot            purpose == "pilot"（--include-pilot 才读）
        no_consent       正式会话（purpose == "formal"）且 meta.created_ms ≥ 2026-11-25 00:00 JST，
                         subject_info.consent.general 不为 true（没有 consent 对象的会话看旧字段 consent_general）
    purpose：meta.purpose（formal / pilot / norming）；没有时按旧字段 meta.pilot（true → pilot，否则 formal）。
    review.json 的 pilot 覆盖它：pilot=true 把 formal 改成 pilot（norming 保持 norming），pilot=false 改成 formal。
  - 可用试次另要求：trial_class 不是 practice / closing（练习 / 情绪恢复试次不进数据集）、quality 不是 aborted
    （后端崩溃后由 ack 事件重建的行）、该受试者更早的会话里没看过该刺激（prior_exposures == 0，
    --allow-prior-exposure 放开）。
  - 曝光：stimulus.csv 的 exposed 之外，events.csv 里有 ack / ack_late 事件但没有 stimulus 行的
    (trial, stimulus_id) 也算曝光（session_exposures / prior_exposure_index）。
    会话先后按 meta.created_ms；meta 读不出的会话按目录名 stim_YYYYMMDD_HHMMSS 估开始时刻（assign_sort_ms），
    不当成该受试者最早的一场。
  - 新格式 fea.csv（表头含 ft_src … sdk_ms 11 个附加列）的行长度必须等于表头列数，否则整行丢弃（n_bad_len）。
  - stimulus.csv 列尾追加的 condition 列优先，没有时用 target_emotion（row_condition）。
"""
import csv
import datetime as _dt
import glob
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

import numpy as np

CLASS_NAMES = ["angry", "disgust", "fear", "happy", "neutral", "sad", "surprise"]
CONDITION_KEYS = ["HVHA", "HVLA", "LVHA", "LVLA", "NEU"]
FEA_DIM = 70
LEGACY_FEA_DIM = 63
# 与后端 use_model/fea_emotion.OVR_FACE_EXPRESSIONS 同序（OVRPlugin.FaceExpression2）
OVR_FACE_EXPRESSIONS = [
    "Brow_Lowerer_L", "Brow_Lowerer_R", "Cheek_Puff_L", "Cheek_Puff_R", "Cheek_Raiser_L",
    "Cheek_Raiser_R", "Cheek_Suck_L", "Cheek_Suck_R", "Chin_Raiser_B", "Chin_Raiser_T", "Dimpler_L",
    "Dimpler_R", "Eyes_Closed_L", "Eyes_Closed_R", "Eyes_Look_Down_L", "Eyes_Look_Down_R",
    "Eyes_Look_Left_L", "Eyes_Look_Left_R", "Eyes_Look_Right_L", "Eyes_Look_Right_R",
    "Eyes_Look_Up_L", "Eyes_Look_Up_R", "Inner_Brow_Raiser_L", "Inner_Brow_Raiser_R", "Jaw_Drop",
    "Jaw_Sideways_Left", "Jaw_Sideways_Right", "Jaw_Thrust", "Lid_Tightener_L", "Lid_Tightener_R",
    "Lip_Corner_Depressor_L", "Lip_Corner_Depressor_R", "Lip_Corner_Puller_L",
    "Lip_Corner_Puller_R", "Lip_Funneler_LB", "Lip_Funneler_LT", "Lip_Funneler_RB",
    "Lip_Funneler_RT", "Lip_Pressor_L", "Lip_Pressor_R", "Lip_Pucker_L", "Lip_Pucker_R",
    "Lip_Stretcher_L", "Lip_Stretcher_R", "Lip_Suck_LB", "Lip_Suck_LT", "Lip_Suck_RB",
    "Lip_Suck_RT", "Lip_Tightener_L", "Lip_Tightener_R", "Lips_Toward", "Lower_Lip_Depressor_L",
    "Lower_Lip_Depressor_R", "Mouth_Left", "Mouth_Right", "Nose_Wrinkler_L", "Nose_Wrinkler_R",
    "Outer_Brow_Raiser_L", "Outer_Brow_Raiser_R", "Upper_Lid_Raiser_L", "Upper_Lid_Raiser_R",
    "Upper_Lip_Raiser_L", "Upper_Lip_Raiser_R", "Tongue_Tip_Interdental", "Tongue_Tip_Alveolar",
    "Tongue_Front_Dorsal_Palate", "Tongue_Mid_Dorsal_Palate", "Tongue_Back_Dorsal_Velar",
    "Tongue_Out", "Tongue_Retreat",
]
assert len(OVR_FACE_EXPRESSIONS) == FEA_DIM
EYES_CLOSED_IDX = (OVR_FACE_EXPRESSIONS.index("Eyes_Closed_L"), OVR_FACE_EXPRESSIONS.index("Eyes_Closed_R"))

PURPOSES = ("formal", "pilot", "norming")
NON_MAIN_CLASSES = ("practice", "closing")      # 练习 / 情绪恢复试次：不评（closing）或不算（practice），不进数据集
# 2026-11-25 00:00 JST 起开始的正式会话必须有 subject_info.consent.general == true（spec §M）
CONSENT_REQUIRED_FROM_MS = int(_dt.datetime(2026, 11, 25, tzinfo=_dt.timezone(_dt.timedelta(hours=9))).timestamp()
                               * 1000)
WITHDRAWN_FILE = "_withdrawn.json"              # <Capture>/_withdrawn.json：withdraw_subject.py 追加
EXPOSURE_ACK_EVENTS = ("ack", "ack_late")

# 约定 §2.1：现有 75 列之后追加的 11 列（顺序固定）
FEA_EXTRA_COLS = ["ft_src", "eye_valid", "gaze_l_yaw", "gaze_l_pitch", "gaze_r_yaw", "gaze_r_pitch", "gaze_conf",
                  "head_yaw", "head_pitch", "head_roll", "sdk_ms"]
GAZE_COLS = ["gaze_l_yaw", "gaze_l_pitch", "gaze_r_yaw", "gaze_r_pitch", "gaze_conf"]
HEAD_COLS = ["head_yaw", "head_pitch", "head_roll"]
_NUM_COLS = ["headset_ms", "conf_lower", "conf_upper"] + FEA_EXTRA_COLS
FT_SRC_AUDIO = 2
QUALITY_VALUES = ["ok", "bad", "not_shown", "skipped", "interrupted", "aborted"]   # 约定 §2.5 + spec A4
SESSION_FILES = ["meta.json", "fea.csv", "events.csv", "stimulus.csv", "selfreport.csv", "posed.csv"]

USABLE_RULE = ('quality == "ok" 且 attempt == 1 且已评分 且 trial_class 不是 practice/closing 且该受试者更早的会话里'
               '没看过该刺激（prior_exposures == 0）（旧数据无 quality/exposed 列时：quality 不是 bad/aborted，其余同）')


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


def _bak_paths(path):
    """meta.json 的备份：<name>.bak（后端 safe_io.write_json_atomic(keep_bak=True)），兼容 <stem>.bak。"""
    stem = os.path.splitext(path)[0]
    return [path + ".bak", stem + ".bak"]


def read_json_with_bak(path):
    """→ (dict, 来源, 错误说明列表, 读不出?)。主文件读不出（损坏 / 不存在但有 .bak）时读 .bak（spec §H）。

    来源："main" / "bak" / ""（都没有）；读不出? = 主文件或 .bak 至少有一个存在，但都读不出来。
    主文件、.bak 都不存在 → ({}, "", [], False)（旧时间轴数据没有 meta.json，不算读不出）。
    """
    d, err = read_json(path)
    if d and not err:
        return d, "main", [], False
    errs = [err] if err else []
    exists = os.path.exists(path)
    for bp in _bak_paths(path):
        if not os.path.exists(bp):
            continue
        exists = True
        b, berr = read_json(bp)
        if b and not berr:
            why = errs[0] if errs else f"{os.path.basename(path)} 不存在"
            return b, "bak", [f"{why}，改用 {os.path.basename(bp)}"], False
        if berr:
            errs.append(berr)
    if not exists:
        return {}, "", [], False
    if not err and not d:                         # 存在但是空对象 {}：按读不出处理（后端从不写空 meta）
        errs.append(f"{os.path.basename(path)} 是空对象")
    return {}, "", errs, True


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
def session_purpose(meta, review=None):
    """会话用途 formal / pilot / norming（spec §E）：meta.purpose；没有时按旧字段 meta.pilot。

    review.json 的 pilot（只认布尔值）覆盖：true → pilot，false → formal；norming 始终保持 norming
    （与后端 playback._effective_purpose 一致）。2026-11-26 修正：旧版 review.pilot=false 会把 norming 会话
    改成 formal——复核表总会带上 pilot 字段，操作员取消勾选就让常模评定会话混进正式数据集。
    """
    p = str((meta or {}).get("purpose") or "").strip().lower()
    if p not in PURPOSES:
        p = "pilot" if truthy((meta or {}).get("pilot")) else "formal"
    review = review or {}
    if isinstance(review.get("pilot"), bool) and p != "norming":
        p = "pilot" if review["pilot"] else "formal"
    return p


def consent_ok(meta):
    """subject_info.consent.general 为 true；没有 consent 对象的会话看旧字段 subject_info.consent_general。"""
    si = (meta or {}).get("subject_info") or {}
    if not isinstance(si, dict):
        return False
    c = si.get("consent")
    if isinstance(c, dict):
        return c.get("general") is True or (isinstance(c.get("general"), str) and truthy(c["general"]))
    return truthy(si.get("consent_general"))


class WithdrawnRegistryError(SystemExit):
    """撤回名单存在却读不出（审查 2026-11-26）。是 SystemExit：没人接住时脚本带说明以非 0 退出，
    不会被 except Exception 吞掉——读不出时分不清谁撤回了，数据脚本绝不能当成「没人撤回」继续跑。"""


def load_withdrawn(root, strict=True):
    """<root>/_withdrawn.json → {受试者 ID 小写: 条目}。

    格式（withdraw_subject.py 写）：{"subjects": [{"subject_id", "reason", "ts_ms", ...}, ...]}；
    也认字符串列表与顶层列表。
    审查 2026-11-26（以前读不出时返回 {}，数据脚本照常跑 = 撤回失效）：按 utf-8-sig 读（手工编辑存出的 BOM 不算坏）；
    文件存在但读不出 / 不是这两种格式 / 某条没有 subject_id → strict（默认）抛 WithdrawnRegistryError（SystemExit，
    脚本以非 0 退出并打印说明）；strict=False 返回 {"_error": {"error": 说明}}（只给要自己处理的调用方）。
    """
    p = os.path.join(root or "", WITHDRAWN_FILE)
    out = {}
    if not os.path.exists(p):
        return out
    err = ""
    try:
        with open(p, encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raw, err = None, f"读取失败：{e}"
    items = raw.get("subjects") if isinstance(raw, dict) else raw
    if not err and not isinstance(items, list):
        err = '格式不对：应为 {"subjects": [...]} 或列表'
    for i, it in enumerate(items if not err else []):
        if isinstance(it, str):
            sid, ent = it, {"subject_id": it}
        elif isinstance(it, dict):
            sid, ent = str(it.get("subject_id") or it.get("subject") or ""), it
        else:
            sid, ent = "", None
        if not sid.strip():
            err = f"第 {i + 1} 条没有 subject_id"
            break
        out[sid.strip().lower()] = ent
    if err:
        msg = (f"[错误] 撤回名单 {p} {err}\n"
               f"       读不出时分不清哪些受试者撤回了同意，数据脚本不能继续（否则撤回的数据会被读进数据集）。\n"
               f"       修好该文件后重跑（withdraw_subject.py 每次写名单前会留 {WITHDRAWN_FILE}.bak 作上一版参考）。")
        if strict:
            raise WithdrawnRegistryError(msg)
        return {"_error": {"error": f"{WITHDRAWN_FILE} {err}"}}
    return out


def withdrawn_entry(withdrawn, subject):
    """受试者在撤回名单里的条目：先不分大小写精确匹配，再按归一键（_norm_subject：p7 / P07 / P-007 当同一人）匹配
    → (条目, 名单里的写法) 或 (None, "")。审查 2026-11-26：以前只比 .lower()，P007 能绕过 P07 的撤回。"""
    if not withdrawn or not subject:
        return None, ""
    ent = withdrawn.get(subject.lower())
    if isinstance(ent, dict):
        return ent, str(ent.get("subject_id") or subject)
    key = _norm_subject(subject)
    if not key:
        return None, ""
    for k, e in withdrawn.items():
        if k != "_error" and isinstance(e, dict) and _norm_subject(k) == key:
            return e, str(e.get("subject_id") or k)
    return None, ""


def _subject_review_withdrawn(sdir):
    """同一受试者其他会话的 review.json 里有 withdrawn == true → (True, 原因)；否则 (False, "")。

    撤回是受试者级的（spec §M）：复核页只在一场会话上勾 withdrawn，直接调 session_info 的脚本
    （calibrate_classify_fea、label_microevents）也要把该受试者的其余会话当撤回。
    """
    for p in sorted(glob.glob(os.path.join(os.path.dirname(sdir), "*", "review.json"))):
        if os.path.normcase(os.path.dirname(p)) == os.path.normcase(sdir):
            continue
        rv, _err = read_json(p)
        if truthy(rv.get("withdrawn")):
            return True, str(rv.get("withdrawn_reason") or "")
    return False, ""


_SESSION_NAME_TIME = re.compile(r"^(?:stim_|s)(\d{8}_\d{6})(?:_\d+)?$")    # 后端 stim_%Y%m%d_%H%M%S[_n] / 路径 B s…


def session_name_ms(session):
    """会话目录名里的开始时刻（后端按服务器本地时间命名）→ 把它当 UTC 读出的毫秒数（「名义毫秒」）；不匹配为 None。

    名义毫秒与真实 epoch 差一个服务器时区偏移，由 assign_sort_ms 用同一批里 meta 可读的会话校准。
    """
    m = _SESSION_NAME_TIME.match(session or "")
    if not m:
        return None
    try:
        t = _dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    return int(t.timestamp() * 1000)


def _earliest_file_ms(sdir):
    """会话目录里会话文件最早的修改时间（ms）；一个都没有为 0。"""
    ts = []
    for n in SESSION_FILES + ["meta.json.bak"]:
        try:
            ts.append(os.path.getmtime(os.path.join(sdir, n)))
        except OSError:
            pass
    return int(min(ts) * 1000) if ts else 0


def assign_sort_ms(sessions):
    """给每个会话填 "sort_ms"（会话先后的排序键；prior_exposure_index / list_sessions 用），返回 sessions。

    meta.created_ms 有值 → 用它。没有（meta_unreadable：meta.json 与 .bak 都读不出）→ 按目录名的开始时刻估：
    名义毫秒 + 时区偏移，偏移取同一批里既有 created_ms 又能从目录名读出时刻的会话的 (created_ms − 名义毫秒)
    中位数（脚本与后端不在同一时区也对）；没有这样的会话时用本机时区。目录名读不出时刻的 meta_unreadable
    会话用会话文件最早的修改时间。其余（旧时间轴数据，本来就没有 meta.json）仍为 0，排序与以前一样。
    不能简单把时间未知的会话排到最后：真正更早的那场就不会给后面的会话算 prior exposure 了。
    """
    offs = []
    for s in sessions:
        n = session_name_ms(s.get("session"))
        if s.get("created_ms") and n is not None and abs(s["created_ms"] - n) <= 15 * 3600 * 1000:
            offs.append(s["created_ms"] - n)
    if offs:
        off = int(np.median(offs))
    else:
        off = int(_dt.datetime.now().astimezone().utcoffset().total_seconds() * -1000)
    for s in sessions:
        if s.get("created_ms"):
            s["sort_ms"] = s["created_ms"]
            continue
        n = session_name_ms(s.get("session"))
        if n is not None and s.get("meta_unreadable"):
            s["sort_ms"] = n + off
        elif s.get("meta_unreadable"):
            s["sort_ms"] = _earliest_file_ms(s["dir"])
        else:
            s["sort_ms"] = 0
    return sessions


def session_info(sdir, withdrawn=None):
    """一个会话目录 → 元信息（meta.json + review.json）与默认跳过原因的依据（不含 include_pilot 的判断）。

    withdrawn：load_withdrawn(root) 的结果（不给时按 sdir 的上两级目录读）。
    撤回是受试者级的：本场 review.json 没勾 withdrawn、但同一受试者别的会话勾了，本场也算 withdrawn。
    """
    subject = os.path.basename(os.path.dirname(sdir))
    session = os.path.basename(sdir)
    meta, meta_src, meta_errs, meta_bad = read_json_with_bak(os.path.join(sdir, "meta.json"))
    review, review_err = read_json(os.path.join(sdir, "review.json"))
    if withdrawn is None:
        withdrawn = load_withdrawn(os.path.dirname(os.path.dirname(sdir)))
    purpose = session_purpose(meta, review)
    w_ent, w_name = withdrawn_entry(withdrawn, subject)          # 审查 2026-11-26：近似 ID 也算
    w_flag = bool(w_ent) or truthy(review.get("withdrawn"))
    w_reason = str((w_ent or {}).get("reason") or review.get("withdrawn_reason") or "")
    if w_ent and w_name.lower() != subject.lower():
        w_reason = (w_reason + "；" if w_reason else "") + f"与撤回名单里的 {w_name} 归一后相同，按同一人跳过"
    if not w_flag:
        w_flag, w_reason = _subject_review_withdrawn(sdir)
    return {
        "dir": sdir, "subject": subject, "session": session, "meta": meta, "review": review,
        "errors": [e for e in meta_errs + [review_err] if e],
        "kind": str(meta.get("kind") or ""), "status": str(meta.get("status") or ""),
        "source": str(meta.get("source") or ""), "pilot": purpose != "formal", "purpose": purpose,
        "exclude": truthy(review.get("exclude")), "exclude_reason": str(review.get("exclude_reason") or ""),
        "created_ms": to_int(meta.get("created_ms"), 0) or 0,
        "resumed_from": str(meta.get("resumed_from") or ""),
        "meta_src": meta_src, "meta_unreadable": bool(meta_bad),
        "withdrawn": w_flag,
        "withdrawn_reason": w_reason,
        "consent_ok": consent_ok(meta),
    }


def skip_reason(info, include_pilot=False, include_norming=False):
    """约定 §4.2 + spec §M 的默认跳过（按此顺序取第一条）：withdrawn / meta_unreadable / exclude / compare /
    norming（--include-norming 才读）/ pilot（--include-pilot 才读）/ no_consent；
    其余（含 stopped / error / aborted）照常读取。"""
    if info.get("withdrawn"):
        return "withdrawn"
    if info.get("meta_unreadable"):
        return "meta_unreadable"
    if info["exclude"]:
        return "exclude"
    if info["kind"] == "compare":
        return "compare"
    purpose = info.get("purpose") or ("pilot" if info.get("pilot") else "formal")
    if purpose == "norming" and not include_norming:
        return "norming"
    if purpose == "pilot" and not include_pilot:
        return "pilot"
    if purpose == "formal" and (info.get("created_ms") or 0) >= CONSENT_REQUIRED_FROM_MS \
            and not info.get("consent_ok", True):
        return "no_consent"
    return ""


def list_sessions(root, include_pilot=False, subjects=None, fallback_fea=False, include_norming=False):
    """<root>/<subject>/<session>/meta.json → 会话列表（含被跳过的，每项带 "skip" 原因），按受试者、开始时间排序。

    只有 meta.json.bak 的目录也算会话（meta.json 读不出时读 .bak，见 read_json_with_bak）。
    以 "_" 开头的受试者目录（_withdrawn/ 等）不是受试者，跳过。
    某受试者任一会话 review.json withdrawn == true → 该受试者全部会话都按 withdrawn 跳过（撤回是受试者级的）。
    fallback_fea=True：一个 meta.json 都没有时，退回按 fea.csv 找会话（旧时间轴数据）。
    """
    pats = ("meta.json", "meta.json.bak")
    dirs = sorted({os.path.dirname(p) for pat in pats for p in glob.glob(os.path.join(root, "*", "*", pat))})
    if not dirs and fallback_fea:
        dirs = sorted({os.path.dirname(p) for p in glob.glob(os.path.join(root, "*", "*", "fea.csv"))})
    dirs = [d for d in dirs if not os.path.basename(os.path.dirname(d)).startswith("_")]
    want = {str(x).lower() for x in subjects} if subjects else None      # 不分大小写（NTFS 上 P01 / p01 是同一目录）
    withdrawn = load_withdrawn(root)          # 审查 2026-11-26：名单读不出 → WithdrawnRegistryError（非 0 退出）
    out = []
    for d in dirs:
        info = session_info(d, withdrawn)
        if want is not None and info["subject"].lower() not in want:
            continue
        out.append(info)
    w_subj = {s["subject"].lower(): s["withdrawn_reason"] for s in out if s["withdrawn"]}
    for info in out:
        if info["subject"].lower() in w_subj and not info["withdrawn"]:
            info["withdrawn"] = True
            info["withdrawn_reason"] = w_subj[info["subject"].lower()]
        info["skip"] = skip_reason(info, include_pilot, include_norming)
    assign_sort_ms(out)
    out.sort(key=lambda s: (s["subject"], s["sort_ms"], s["session"]))
    return out


SKIP_HELP = ("withdrawn = 撤回同意（_withdrawn.json / review withdrawn）；meta_unreadable = meta.json 与 .bak 都读不出；"
             "exclude = review.json 排除；compare = 对比实验；pilot / norming = 试运行 / 常模评定"
             "（--include-pilot / --include-norming 保留）；no_consent = 2026-11-25 起的正式会话没有一般同意")


def report_skipped(sessions, tag="", file=None):
    """打印被默认规则跳过的会话（一行一个），返回 {原因: 数量}。"""
    counts = {}
    for s in sessions:
        if s["skip"]:
            counts[s["skip"]] = counts.get(s["skip"], 0) + 1
    if counts:
        print(f"{tag}[跳过] " + "，".join(f"{k}={v}" for k, v in sorted(counts.items()))
              + f"（{SKIP_HELP}）", file=file)
        for s in sessions:
            if s["skip"]:
                extra = ""
                if s["skip"] == "exclude" and s["exclude_reason"]:
                    extra = f"：{s['exclude_reason']}"
                elif s["skip"] == "withdrawn" and s.get("withdrawn_reason"):
                    extra = f"：{s['withdrawn_reason']}"
                elif s["skip"] == "meta_unreadable" and s["errors"]:
                    extra = f"：{s['errors'][0]}"
                print(f"{tag}    {s['subject']}/{s['session']}  {s['skip']}{extra}", file=file)
    return counts


def _norm_subject(sid):
    """归一键：小写 → 切成连续字母段 / 连续数字段（其它字符都是分隔符）→ 数字段去前导零（全零留 "0"）→ 用 "_"
    连接（p7 / P07 / P-007 → "p_7"；P1-2 → "p_1_2" ≠ P12 → "p_12"，审查 2026-11-26：以前先删分隔符，两者相撞）。
    与 withdraw_subject.norm_subject、后端 use_stimlib 的 safe_io.norm_subject / playback._norm_subject（开始前检查
    subject_reuse 用它提示相近 ID）/ compare._norm_subject 是同一规则，改一处同步其余。"""
    toks = re.findall(r"[a-z]+|[0-9]+", str(sid or "").lower())
    return "_".join(t if t[0].isalpha() else (t.lstrip("0") or "0") for t in toks)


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


def load_fea(path, drop_audio=True, dedupe_api=True, min_conf=0.0, dedupe_sdk=True):
    """读 fea.csv → Fea；文件不存在或没有有效行返回 None。

    f0..f69 按位置读（第 2 列起，旧版 63 维补零），附加列按表头名字读，所以旧文件（75 列或 71 列）照旧可读。
    新格式（表头含 ft_src … sdk_ms 全部 11 个附加列）的行长度必须等于表头列数，否则整行丢弃（stats n_bad_len：
    崩溃截断的末行、两次写入拼在一起的行；spec §M）。旧格式只要求至少 64 列。
    drop_audio：丢弃 ft_src == 2 的行（约定 §4.2）。dedupe_api：丢弃与 headset_batch 行相距 ±1 s 内的 api_fea 行（D17）。
    min_conf > 0：丢弃 min(conf_lower, conf_upper) < min_conf 的行（缺置信度的行保留）。
    dedupe_sdk（默认开，2026-11-26）：头显按显示帧（~90 Hz）采样，面部追踪本身只有 ~30 Hz 更新，约 60% 的行是
    sdk_ms 没推进的重复帧（预实验实测 83 行/s、32.5 个不同 sdk_ms/s）。只留每个 sdk_ms 的第一行：重复帧不是新的
    观测，留着会把追踪冻结当成有效数据（后端的覆盖率本来就不数这些行，约定 spec H）。没有 sdk_ms 的行照留（stats n_sdk_dup）。
    """
    if not os.path.exists(path):
        return None
    n_bad_len = 0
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
        strict_len = len(header) if all(c in idx for c in FEA_EXTRA_COLS) else None
        # 分块解析：长会话（45 min × 90 Hz ≈ 24 万行 × 86 列）整表留成 Python 字符串要上 GB 内存
        parts, chunk = [], []
        for row in r:
            if strict_len is not None and len(row) != strict_len:
                if row:
                    n_bad_len += 1
                continue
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
    stats = {"n_raw": len(ts) + n_bad_len, "n_bad_row": int((~good).sum()), "n_bad_len": n_bad_len,
             "n_audio": 0, "n_api_dup": 0, "n_low_conf": 0, "n_sdk_dup": 0}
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
    if dedupe_sdk and "sdk_ms" in cols:
        sdk = cols["sdk_ms"][sel]
        fin = np.isfinite(sdk)
        if fin.any():
            prev = np.full(len(sdk), np.nan)
            idx_f = np.where(fin)[0]
            prev[idx_f[1:]] = sdk[idx_f[:-1]]                 # 上一个有 sdk_ms 的行的值
            dup = fin & (sdk == prev)
            stats["n_sdk_dup"] = int(dup.sum())
            sel = sel[~dup]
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
    """注视 / 头部列放到与 blendshape 同一网格上：(n, len(names)) f32，缺失（空串、空洞、blendshape 无效帧）为 NaN。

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


def baseline_window(prows, trial, onset_ms, fix_s, tail_s=0.0):
    """试次基线窗（D15）：该试次自己的注视期 [fixation 开始, 进入 stimulus 阶段)。

    不取到 onset：stimulus 阶段开始后、头显确认首帧前的等待期里头显还在加载，不是干净的注视基线。
    tail_s > 0：只取注视期最后 tail_s 秒（spec §M --fix-tail-s：注视刚开始时还在从上一阶段过渡）。
    events.csv 里找不到（旧会话、提前跳过）时退回 [onset − fix_s, onset)。返回 (a, b, "phase" | "fixed")。
    """
    a, b, src = _baseline_window(prows, trial, onset_ms, fix_s)
    if src == "phase" and tail_s and tail_s > 0:
        a = max(a, int(b - tail_s * 1000))
    return a, b, src


def _baseline_window(prows, trial, onset_ms, fix_s):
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
        elif detail.startswith(("acquired", "ignored")):    # ignored：操作员强制越过失焦误报（2026-11-26）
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
    """暂停区间（pause_intervals）∪ App 失焦区间（focus_intervals），按开始排序（qc 的空档统计也用它）。"""
    return sorted(pause_intervals(events) + focus_intervals(events))


def baseline_excluded_intervals(events):
    """不能当基线（静息 / 注视）的时间段：excluded_intervals ∪ 操作员标注的说话 / 咳嗽 / 调整头显 / 噪声前后
    （note_intervals，2026-11-26 加）∪ 头显语音提示播放中（voice_intervals，2026-12-03 加）。"""
    return sorted(excluded_intervals(events) + note_intervals(events) + voice_intervals(events))


VOICE_POST_MS = 1500     # 语音念完后再留 1.5 s（受试者还在理解 / 回应提示，表情未回到静息）


def voice_intervals(events):
    """头显语音提示（evt:voice，detail "key=a+b dur_ms=N phase=P"）→ 播放区间 [(ts, ts + N + VOICE_POST_MS)]。
    语音只在指导语 / 静息开头 / 表演校准 / 休息 / 暂停 / 练习与结束刺激的注视 / 第一次自评 / 结束时念，正式试次的
    注视与刺激阶段不念；静息开头那一句（约 3 s）因此不进基线。读不出 dur_ms 时按 5 s 算。被下一句打断的按全长算（偏保守）。"""
    out = []
    for e in events:
        if (e.get("event") or "") != "evt:voice":
            continue
        t = to_int(e.get("ts_ms"))
        if t is None:
            continue
        m = re.search(r"dur_ms=(\d+)", e.get("detail") or "")
        dur = int(m.group(1)) if m else 5000
        out.append((t, t + dur + VOICE_POST_MS))
    return sorted(out)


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
    excl = baseline_excluded_intervals(events)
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


def row_condition(row):
    """试次的 V/A 条件：stimulus.csv 列尾的 condition（spec A4）优先，没有时用旧名 target_emotion。"""
    return (row.get("condition") or "").strip() or (row.get("target_emotion") or "").strip()


def trial_class_of(row):
    return (row.get("trial_class") or "").strip()


def is_main_trial(row):
    """正式试次：trial_class 不是 practice / closing（旧数据没有该列 = 正式）。"""
    return trial_class_of(row) not in NON_MAIN_CLASSES


def trial_usable(row, rated, new_format, keep_repeats=False, prior=0, allow_prior=False):
    """→ (可用?, 原因)。原因：""、"practice" / "closing"、"quality:<取值>"、"repeat"、"no_rating"、"prior_exposure"。

    prior = 该受试者更早的会话里该刺激的曝光次数（prior_exposure_index）；> 0 且 allow_prior 为假 → 不可用。
    """
    tc = trial_class_of(row)
    if tc in NON_MAIN_CLASSES:
        return False, tc
    q = (row.get("quality") or "").strip()
    if new_format:
        if q != "ok":
            return False, f"quality:{q or '?'}"
    elif q in ("bad", "aborted"):
        return False, f"quality:{q}"
    if (to_int(row.get("attempt"), 1) or 1) > 1 and not keep_repeats:
        return False, "repeat"
    if not rated:
        return False, "no_rating"
    if prior and not allow_prior:
        return False, "prior_exposure"
    return True, ""


def was_exposed(row):
    """该行刺激是否真的呈现给了受试者：有 exposed 列按它；旧数据以 onset_src 不是 timeout 视为曝光（约定 §2.6）。"""
    if "exposed" in row and (row.get("exposed") or "") != "":
        return (to_int(row.get("exposed"), 0) or 0) == 1
    return (row.get("onset_src") or "") != "timeout"


def ack_without_row(stim_rows, events):
    """events.csv 里有 ack / ack_late、stimulus.csv 却没有对应 (trial, stimulus_id) 行的曝光 → [(trial, id, ts_ms)]。

    后端在试次中途死掉时 stimulus.csv 来不及写；重启后 mark_orphaned_sessions 会补一行 quality=aborted，
    补之前（或补写失败）这些曝光只能从 ack 事件看出来（spec A5）。
    """
    have = {(str(r.get("trial") or ""), r.get("image_id") or "") for r in stim_rows}
    out, seen = [], set()
    for e in events:
        if (e.get("event") or "") not in EXPOSURE_ACK_EVENTS:
            continue
        key = (str(e.get("trial") or ""), e.get("stimulus_id") or "")
        if not key[1] or key in have or key in seen:
            continue
        seen.add(key)
        out.append((key[0], key[1], to_int(e.get("ts_ms"))))
    return out


def session_exposures(sdir, stim_rows=None, events=None):
    """一场会话里各刺激的曝光次数 Counter：stimulus.csv exposed（旧数据按 onset_src）+ 有 ack 无行的曝光。"""
    if stim_rows is None:
        stim_rows = read_csv(os.path.join(sdir, "stimulus.csv"))
    if events is None:
        events = read_csv(os.path.join(sdir, "events.csv"))
    c = Counter()
    for r in stim_rows:
        if r.get("image_id") and was_exposed(r):
            c[r["image_id"]] += 1
    for _tr, sid, _t in ack_without_row(stim_rows, events):
        c[sid] += 1
    return c


def prior_exposure_index(sessions):
    """{(subject, session): {stimulus_id: 本场之前该受试者已曝光次数}}。

    按会话开始时间累计，所有会话都算（包括被跳过的 exclude / compare / pilot / norming——人确实看过了），
    曝光 = session_exposures（含有 ack 无行的曝光）。后端的 attempt 只沿 resumed_from 链计算（2026-11-25 起
    新会话也计入以前的曝光），这里多查一层「同一 ID 的独立会话」（约定 §2.3 subject_reuse）。
    先后按 sort_ms（assign_sort_ms：created_ms；meta 读不出的会话按目录名的开始时刻估，不当成最早的一场）。
    """
    if any("sort_ms" not in s for s in sessions):
        assign_sort_ms(sessions)
    seen = defaultdict(Counter)
    out = {}
    for s in sorted(sessions, key=lambda s: (s["subject"].lower(), s["sort_ms"], s["session"])):
        key_subj = s["subject"].lower()
        out[(s["subject"], s["session"])] = ExposureCounts(seen[key_subj])
        c = session_exposures(s["dir"])
        for sid, n in list(c.items()):
            pk = pair_key(sid)
            if pk:
                c[pk] += n
        seen[key_subj].update(c)
    return out


LINE_SUFFIXES = (":image", ":video")


def pair_key(stimulus_id):
    """<pair>:image / <pair>:video → "pair#<pair>"（两条线是同一张全景：still 就是视频处理后的第 0 帧）；其他 id → ""。"""
    sid = str(stimulus_id or "")
    for suf in LINE_SUFFIXES:
        if sid.endswith(suf):
            return "pair#" + sid[:-len(suf)]
    return ""


class ExposureCounts(dict):
    """{stimulus_id: 次数} + {"pair#<pair>": 次数}。get(sid) 取「该 id」与「同一全景的任一条线」两者的较大值
    （2026-11-26：以前只按带线后缀的 id 计，看过图片线的全景再看视频线不算以前看过）。"""

    def get(self, key, default=0):
        n = dict.get(self, key, default) or 0
        pk = pair_key(key)
        return max(n, dict.get(self, pk, 0) or 0) if pk else n


def cond_hit(cond, v, a):
    """自评是否落在条件目标区域。高 ≥ 6、低 ≤ 4；NEU：效价 4–6 且唤醒 ≤ 4（与 use_stimlib/conditions.hit 一致）。
    条件未知或没有评分返回 None。"""
    if cond not in CONDITION_KEYS or v is None or a is None:
        return None
    if cond == "NEU":
        return 4 <= v <= 6 and a <= 4
    v_ok = v >= 6 if cond[0] == "H" else v <= 4
    a_ok = a >= 6 if cond[2] == "H" else a <= 4
    return v_ok and a_ok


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
    applied = sorted(t for t in (to_int(e.get("ts_ms")) for e in events
                                 if (e.get("event") or "") == "evt:phase_applied"
                                 and (e.get("detail") or "").split(" ")[0] == "posed") if t is not None)
    out = []
    for r in rows:
        ok, why = posed_usable(r, meta, pauses)           # 判定按后端记的原始起止（与后端 _posed_usable 一致）
        out.append((reanchor_posed(r, applied), ok, why))
    return out


POSED_APPLY_MAX_MS = 3000


def reanchor_posed(row, applied):
    """表演 hold 的起点改成头显真正显示提示的时刻（evt:phase_applied detail "posed v=…"，2026-11-26 起的 APK）：
    取 [onset − 50 ms, min(onset + 3 s, offset)) 里第一个打点。后端记的是自己进入 posed 阶段的时刻，
    头显下一次轮询才换上提示，窗口开头那段还是放松的脸却被标成目标表情。没有打点（旧 APK）时原样返回。
    返回新行（onset_ms 改写，另附 onset_server_ms 与 onset_src = phase_applied | server）。"""
    on, off = to_int(row.get("onset_ms")), to_int(row.get("offset_ms"))
    r = dict(row)
    r["onset_server_ms"] = row.get("onset_ms")
    r["onset_src"] = "server"
    if on is None or off is None or not applied:
        return r
    hi = min(on + POSED_APPLY_MAX_MS, off)
    for t in applied:
        if t >= on - 50 and t < hi:
            r["onset_ms"] = str(max(t, on))
            r["onset_src"] = "phase_applied"
            break
    return r


def reports_by_trial(rows):
    """selfreport.csv → {trial: 最后一次提交的行}。调用方再用 report_matches 核对刺激 ID。"""
    out = {}
    for r in rows:
        out[str(r.get("trial") or "")] = r
    out.pop("", None)
    return out


def report_matches(rep, stim_row):
    """自评行与 stimulus.csv 行是否同一刺激（后端 QC 按 (trial, image_id) 配对）；自评行没有 image_id 的旧数据视为匹配。"""
    if rep is None:
        return False
    rid = (rep.get("image_id") or "").strip()
    return not rid or rid == (stim_row.get("image_id") or "").strip()


# ── 操作员标注（op_note）与呈现故障（2026-11-26 审查）──────────────────
NOTE_ARTIFACT_KINDS = ("talk", "cough", "adjust", "noise")   # 非情绪的面部 / 头显干扰；laugh 是情绪反应，不算
NOTE_PRE_MS, NOTE_POST_MS = 8000, 2000       # 标注是操作员事后点的：往前多留 8 s、往后 2 s 当受影响区间
PRESENTATION_FAIL_EVENTS = ("evt:video_error", "evt:onset_fallback")   # 呈现失败 / onset 是猜的：默认不用该试次
PRESENTATION_WARN_EVENTS = ("evt:video_stall", "headset_error")        # 只记数


def note_kind(e):
    d = (e.get("detail") or "").strip()
    return d.split()[0][5:] if d.startswith("kind=") else ""


def note_events(events, kinds=NOTE_ARTIFACT_KINDS):
    """op_note（kind ∈ kinds）→ [(ts_ms, kind)]，按时间排序。"""
    out = []
    for e in events:
        if (e.get("event") or "") == "op_note" and note_kind(e) in kinds:
            t = to_int(e.get("ts_ms"))
            if t is not None:
                out.append((t, note_kind(e)))
    return sorted(out)


def note_intervals(events, kinds=NOTE_ARTIFACT_KINDS):
    """op_note（kind ∈ kinds）→ 受影响区间 [(t − NOTE_PRE_MS, t + NOTE_POST_MS)]。"""
    return [(t - NOTE_PRE_MS, t + NOTE_POST_MS) for t, _k in note_events(events, kinds)]


def rating_open_by_trial(events):
    """{trial: ts_ms}：边看边评（协议 rating_after_s > 0，2026-12-04）时评分面板叠到画面上的时刻
    （events.csv 的服务器事件 rating_open，每个试次取第一条）。之前的会话 / 看完再评的试次没有。"""
    out = {}
    for e in events:
        if (e.get("event") or "") != "rating_open":
            continue
        tr, t = str(e.get("trial") or ""), to_int(e.get("ts_ms"))
        if tr and t is not None and (tr not in out or t < out[tr]):
            out[tr] = t
    return out


def trial_flags(events):
    """{trial: Counter}：该试次期间的 artifact 标注（note:<kind>）与呈现故障 / 警告事件（按 events.csv 的 trial 列）。"""
    out = defaultdict(Counter)
    for e in events:
        ev = e.get("event") or ""
        tr = str(e.get("trial") or "")
        if not tr:
            continue
        if ev == "op_note" and note_kind(e) in NOTE_ARTIFACT_KINDS:
            out[tr]["note:" + note_kind(e)] += 1
        elif ev in PRESENTATION_FAIL_EVENTS or ev in PRESENTATION_WARN_EVENTS:
            out[tr][ev] += 1
    return out


# ── 会话完整性 / 备份 / 问卷 / 刺激特征（spec §H、§G、§F、§J；qc_sessions 与 prepare_trial_dataset 用）──
LEFTOVER_SUFFIXES = (".pending.csv", ".tmp", ".merged.json")     # safe_io 的暂存 / 原子写中间文件 / 并回旁注


def session_leftovers(sdir):
    """会话目录里残留的 *.pending.csv / *.tmp / *.merged.json（有暂存行没并回，或写到一半进程死了）。"""
    try:
        names = os.listdir(sdir)
    except OSError:
        return []
    return sorted(n for n in names if n.endswith(LEFTOVER_SUFFIXES))


def file_digest(path):
    """→ (sha256 hex, 字节数, 行数)。行数 = 换行符个数（末行没有换行也算一行）。"""
    h = hashlib.sha256()
    n_bytes = n_lines = 0
    last = b""
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
            n_bytes += len(chunk)
            n_lines += chunk.count(b"\n")
            last = chunk[-1:]
    if n_bytes and last != b"\n":
        n_lines += 1
    return h.hexdigest(), n_bytes, n_lines


def manifest_check(sdir):
    """manifest.json（后端 safe_io.write_manifest：{created_ms, files: {name: {sha256, bytes, rows}}}）逐个核对。

    → {"has": 有没有 manifest, "error": 读不出的说明, "changed": [name], "missing": [name], "ok": [name]}。
    sha256 或字节数对不上 = 文件在会话结束后被改过（Excel 另存、手工改行……）；rows 只作参考不判定
    （sha256 一致时 rows 必然一致）。
    """
    p = os.path.join(sdir, "manifest.json")
    out = {"has": os.path.exists(p), "error": "", "changed": [], "missing": [], "ok": []}
    if not out["has"]:
        return out
    m, err = read_json(p)
    files = m.get("files") if isinstance(m, dict) else None
    if err or not isinstance(files, dict):
        out["error"] = err or "manifest.json 没有 files"
        return out
    for name, want in sorted(files.items()):
        fp = os.path.join(sdir, name)
        if os.path.basename(name) != name or not os.path.isfile(fp):
            out["missing"].append(name)
            continue
        try:
            sha, n_bytes, _rows = file_digest(fp)
        except OSError:
            out["missing"].append(name)
            continue
        want = want if isinstance(want, dict) else {}
        if (want.get("sha256") and str(want["sha256"]).lower() != sha) or \
                (want.get("bytes") is not None and to_int(want.get("bytes")) != n_bytes):
            out["changed"].append(name)
        else:
            out["ok"].append(name)
    return out


def backup_status(sdir):
    """会话目录的 backup.json（spec §G：{"targets": {"<target>": {"ts_ms", "verified"}}}）
    → {"has", "n_targets", "n_verified", "ts_ms"（最近一次）}。"""
    d, err = read_json(os.path.join(sdir, "backup.json"))
    t = d.get("targets") if isinstance(d.get("targets"), dict) else {}
    ts = [to_int((v or {}).get("ts_ms"), 0) or 0 for v in t.values() if isinstance(v, dict)]
    return {"has": bool(t), "n_targets": len(t),
            "n_verified": sum(1 for v in t.values() if isinstance(v, dict) and v.get("verified") is True),
            "ts_ms": max(ts) if ts else None, "error": err}


def read_questionnaires(root, subject):
    """<root>/<subject>/questionnaires.json（spec §F）→ (entries, summary)。

    summary = {"<phase>:<instrument>": {complete, scores, ts_ms, session_id, version}}：每个 phase:instrument
    取没被 superseded 的条目里最新的 complete 条目（没有 complete 的取最新的一条）。读不出时返回 ([], {})。
    """
    d, _err = read_json(os.path.join(root, subject, "questionnaires.json"))
    entries = [e for e in (d.get("entries") or []) if isinstance(e, dict)]
    best = {}
    for e in entries:
        if e.get("superseded"):
            continue
        key = f"{e.get('phase') or 'other'}:{e.get('instrument') or '?'}"
        rank = (bool(e.get("complete")), to_int(e.get("ts_ms"), 0) or 0)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, e)
    summary = {k: {"complete": bool(e.get("complete")), "scores": e.get("scores") or {},
                   "ts_ms": e.get("ts_ms"), "session_id": e.get("session_id") or "",
                   "version": e.get("version") or ""} for k, (_r, e) in sorted(best.items())}
    return entries, summary


_lib_meta_cache = {}
_release_cache = {}


def _lib_meta(stim_dir, pair_id):
    key = (stim_dir, pair_id)
    if key not in _lib_meta_cache:
        m = {}
        if pair_id and re.fullmatch(r"[A-Za-z0-9_.\-]+", pair_id):
            m, _e = read_json(os.path.join(stim_dir, "lib", pair_id, "meta.json"))
        _lib_meta_cache[key] = m
    return _lib_meta_cache[key]


def release_manifest(stim_dir, release):
    """Stimulus/releases/<release>/manifest.json（freeze_stimuli.py 写）→ {(stimulus_id, sha): 行}；读不出为 {}。"""
    key = (stim_dir, release)
    if key not in _release_cache:
        rows = {}
        if release and re.fullmatch(r"[A-Za-z0-9_.\-]+", release):
            m, _e = read_json(os.path.join(stim_dir, "releases", release, "manifest.json"))
            for r in m.get("stimuli") or []:
                if isinstance(r, dict) and r.get("stimulus_id"):
                    rows[(r["stimulus_id"], str(r.get("sha") or ""))] = r
        _release_cache[key] = rows
    return _release_cache[key]


STIM_FEATURE_KEYS = ("luminance", "contrast", "colorfulness", "motion")


def stimulus_features(stim_dir, stimulus_id, sha="", release=""):
    """试次所呈现刺激的低层特征 {luminance, contrast, colorfulness, motion, src}。

    先查冻结的刺激集（release manifest，按 (id, sha)）；再查刺激库 lib/<pair>/meta.json 的 features[line]，
    且只在该对现在的 sha（sha.still / sha.video）与试次的 sha 一致时采用（重新生成过的刺激特征对不上）；
    试次没有 sha（很旧的会话）时直接采用。都没有返回各项 None、src=""。
    """
    out = {k: None for k in STIM_FEATURE_KEYS}
    out["src"] = ""
    if release:
        r = release_manifest(stim_dir, release).get((stimulus_id, sha or ""))
        if r:
            for k in STIM_FEATURE_KEYS:
                out[k] = to_float(r.get(k))
            out["src"] = "release"
            return out
    pid, _, line = (stimulus_id or "").partition(":")
    if line not in ("image", "video"):
        return out
    m = _lib_meta(stim_dir, pid)
    cur = str(((m.get("sha") or {}).get("still" if line == "image" else "video")) or "")
    feats = ((m.get("features") or {}).get(line)) or {}
    if feats and (not sha or sha == cur):
        for k in STIM_FEATURE_KEYS:
            out[k] = to_float(feats.get(k))
        out["src"] = "lib"
    return out


def subtract_intervals(a, b, excluded):
    """[a, b) 减去 excluded 区间后的子段列表（clean_spans 的单段版）。"""
    return clean_spans([(a, b)], excluded)


def max_gap_outside(ts, lo, hi, excluded):
    """[lo, hi] 内 blendshape 帧（ts 已排序）之间最长的空档（ms），去掉 excluded 区间（暂停 / 休息）后再量。

    首帧之前（lo → 首帧）与末帧之后（末帧 → hi）也算空档。没有帧时整段算一个空档。→ (最长 ms, 起点 ms)。
    """
    if lo is None or hi is None or hi <= lo:
        return 0.0, None
    t = ts[(ts >= lo) & (ts <= hi)] if ts is not None and len(ts) else np.asarray([], dtype="int64")
    pts = np.concatenate([[lo], t.astype("float64"), [hi]])
    d = np.diff(pts)
    best, at = 0.0, None
    for k in np.where(d > 1000)[0]:                 # 只细看 > 1 s 的空档（快）
        for x, y in subtract_intervals(pts[k], pts[k + 1], excluded):
            if y - x > best:
                best, at = float(y - x), float(x)
    small = d[d <= 1000]
    if len(small) and float(small.max()) > best:
        best, at = float(small.max()), None
    return best, at
