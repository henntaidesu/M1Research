"""④ 实验流程：用哪些场景、什么顺序、各阶段多长。存于 Stimulus/protocol.json。

一次实验（会话）的结构（v3，posed_position=end，新默认）：
    指导语 instructions（头显内卡片，开放时长，头显打点 instructions_done 或操作员「跳过」结束）
    静息基线 rest_s（灰屏，整场一次，作个人校准）
    练习试次 practice_ids（按普通试次模板跑、含自评；trial_class=practice，不进训练、不重排）
    对每个场景：注视 fixation_s → 刺激 stimulus_s → 自评 → 恢复 recovery_s
        自评唤醒度 ≥ long_recovery_arousal 时恢复期延长到 recovery_long_s
        每 break_every 个正式试次插一次休息 break_s（操作员可点「跳过」提前结束；休息期间不判掉线，
        受试者可以摘下头显，休息结束时再检查一次）；rest_after_break_s > 0 时休息后再做一段静息
        （phase=rest，事件 detail=after_break），重新戴上头显后面部追踪的基线会变，给数据脚本重新取基线
        一次暂停 ≥ rebaseline_after_pause_s 或暂停期间出现过 user_absent：继续后在下一个注视之前插一段静息
        （detail=after_pause，时长 rest_after_break_s，为 0 时 10 s）
    结束静息 rest_end_s（phase=rest，事件 detail=end；给数据脚本估计基线漂移）
    表演校准 posed_intro_s 说明卡 + posed_reps 轮 × 7 类（每段先 posed_ready posed_lead_s 显示提示词，
        再 hold posed_hold_s、放松 posed_relax_s）；posed_position=start 时放在练习之前（旧流程的位置）
    结束刺激 closing_ids（情绪恢复：注视 3 s → 刺激 closing_s，不评分、无恢复；trial_class=closing）
    结束
v3 之前的流程快照（续跑旧会话）缺这些键时按 PRE_V3_FLOW 补，行为与旧流程相同。

视频线的流程检查（resolve，接口约定 2.11）：选定的那一对没有视频 / 正在生成 / matched 不为 true /
旧流水线（没有 video_qc）/ 结构漂移自动检测未通过且没有有效的人工「视频可用」/ 人工剔除 → problems；
没有有效的人工复核、视频短于刺激时长且不是整周期、选定的视频来自不同版本的流水线 → warnings。
人工复核 meta.video_review = {verdict: ok|reject, note, ts_ms, sha}，只在 sha == meta.sha.video 时有效
（重新生成视频后自动失效；catalog.set_video_review 写入）。任何线：选定的那一对 qc=reject → problems。

时长估计：estimate_s = 名义值（评分按 15 s、不算重看 / 长恢复 / 加载）；estimate_range 另给
expected / upper 两档（见该函数），整场预计超过 20 分钟又没有中途休息时给 warnings。

数据质量（每试次，见 playback.py 与接口约定 2.2 / 2.5）：
    fea_cov = 刺激期间按 100 ms 分箱、至少有一帧视觉 blendshape 的箱数 / 总箱数（不依赖声明的采样率）。
    quality：ok / bad（已呈现但覆盖率 < min_fea_coverage）/ not_shown（确认超时或确认前被跳过）/
             skipped（呈现后被操作员跳过，或刺激阶段内被「停止」截断）/ interrupted（刺激阶段内暂停过）。
    requeue_bad 时：not_shown 原样补到队尾（attempt 不变）；bad / interrupted 在 attempt < max_attempts
    且 ethics_tier 为 0 时重看（attempt = 已曝光次数 + 1）；skipped 不重排；每个刺激最多重排 3 次。
    「可用试次」= quality 为 ok 且 attempt 为 1 且已评分。

order（练习永远在最前、结束刺激永远在最后，都不参与排序）：
    fixed    按场景列表顺序（场景1 → 场景2 → …），extra_ids 接在后面
    random   每名受试者按种子随机打乱，约束：
             同一条件不连续超过 2 次；同一 trial_class 不连续超过 3 次；
             同一 habituation_group（如 startle）的刺激尽量相隔 ≥ 3 个试次（做不到时取违例最少的顺序）
    balanced （新默认，推荐）分块平衡：break_every > 0 时每 break_every 个正式试次一块，否则前后两半；
             条件 c（HVHA, HVLA, LVHA, LVLA, NEU 的序号 ci）里第 j 个场景放进块
             ((j + cb_index + ci) mod k) * B // k（k = 该条件的场景数，B = 块数），跨受试者用 cb_index 轮换；
             extra_ids 插到离目标块长最远的块里；块内按种子打乱，约束同 random，另加
             整场第一个 / 最后一个正式试次不是 LVHA / LVLA（违例最少，最多试 BALANCE_TRIES 次）。
             resolve() 的 balance 给出分块情况（每块每条件的数量）。

extra_ids：catalog 里的刺激 id（事件场景、模仿片段、带常模视频……），追加在场景刺激之后，
    混合范式先这样拼；不存在 / 已剔除 / 已停用的 id 会作为 problems 报出来。
templates：按 trial_class 覆盖试次模板的时长（见 trialtypes.py）。
headset_lang：头显（受试者）界面语言 ja / zh / en，缺省 ja（本研究在日本做）。与操作员网页的界面语言无关；
    playback.state() 的 lang 在空闲 / 手动时取当前流程的值，实验运行中取开始时锁定的值，并记入 meta.json 的 lang。
headset_voice：头显语音提示（2026-12-03，缺省开）：头显把指导语 / 阶段提示念出来（VOICEVOX 离线合成、打进 APK，
    见 voice.py 与 tools/voicevox/）。只有 headset_lang = ja 有音频。与 lang 一样开始时锁定（state().voice），
    记入 meta.json 的 voice。开启时 posed_intro_s / posed_lead_s 实际取 max(设定值, 语音时长 + 0.3 s)（voice.effective_posed），
    保证「次は X の表情です。準備してください」念完才进 hold；估时也按实际值算。
practice_ids / closing_ids：catalog id（"<pair>:image" / "<pair>:video" / catalog 条目 id），视频线门槛同场景刺激；
    与正式刺激重复 → problems（练习的曝光会让正式试次的 attempt 变成 2，不可用）。
stimulus_release：冻结的刺激集版本（Stimulus/releases/<id>/，由 DataSet/MyDataSet/freeze_stimuli.py 生成）；
    其中的对不能再被生成线程替换（generator 拒绝），开始前检查核对 (id, sha)。
低层特征：各条件场景刺激 features.<line>.luminance 的条件均值相差 > LUM_SPREAD_MAX → warnings（不阻止开始）。
"""
import collections
import json
import math
import os
import random
import threading

from .. import config
from ..safe_path import is_safe_id
from . import catalog, library, scenes, trialtypes, voice

PROTOCOL_PATH = config.IMAGE_DIR / "protocol.json"
_LOCK = threading.Lock()

# 每名受试者建议至少有这么多「需评分」的试次（少于它只给 warnings，不阻止开始；
# 开始前检查的 trials 项、prepare_trial_dataset.py --min-trials 的默认值都用它）
MIN_TRIALS = 14

DEFAULTS = {
    "scene_ids": [],            # 空 = 全部场景（按场景列表顺序）
    "order": "balanced",        # fixed / random / balanced（新默认；已有 protocol.json 里写的值照旧生效）
    "line": "image",            # image / video
    "rest_s": 60.0,
    "fixation_s": 5.0,
    "stimulus_s": 30.0,
    "rating_timeout_s": 0.0,    # 0 = 一直等受试者提交
    "recovery_s": 10.0,
    "ack_timeout_s": 20.0,
    "posed_reps": 2,            # 表演校准轮数；0 = 不做
    "posed_hold_s": 4.0,
    "posed_relax_s": 3.0,
    "recovery_long_s": 30.0,
    "long_recovery_arousal": 7,  # 自评唤醒度 ≥ 此值时恢复期用 recovery_long_s；0 = 不延长
    "break_every": 0,           # 每 N 个试次休息一次；0 = 不休息
    "break_s": 120.0,
    "rest_after_break_s": 0.0,  # 每次休息后再做一段静息基线（秒，0–600）；0 = 不做
    "require_label7": True,     # 自评面板 7 类情绪必选（不选则该试次没有 7 类标签）
    "ask_intensity": True,      # 追问所选情绪的强度（档数见 intensity_points）
    # 自评档数（2026-12-03 用户要求：愉快度 / 激动程度 5 档、强度 3 档，每个按钮写明含义）。
    # 头显按这里显示；selfreport.csv 的 valence / arousal / intensity 仍记 1–9 / 1–5 的等价值
    # （5 档 → 1,3,5,7,9；3 档 → 1,3,5），原始选择与档数另记在 *_raw / *_points 列。
    "va_points": 5,             # 愉快度 / 激动程度：5 或 9
    "intensity_points": 3,      # 强度：3 或 5
    # ── 2026-12-04 用户要求（缺省值保持旧行为，新值写在 protocol.json）──
    "ask_arousal": True,        # 问激动程度（唤醒度）；关掉时评分面板只有不快－快 / 情绪 / 强度，selfreport 的 arousal 为空
    "allow_neutral": True,      # 情绪一行给「特になし」（label7 = neutral）；关掉时只有 6 种情绪可选，后端拒收 neutral
    "rating_after_s": 0.0,      # > 0：刺激呈现这么多秒后，评分面板叠在仍在播放的画面上；评完即结束刺激段（最长 stimulus_s，
                                #       到时还没评就进评分阶段，画面不撤）。0 = 看完再评（旧流程）
    "sample_per_condition": 0,  # > 0：每场从 scene_ids 里每个条件随机抽这么多个场景（同一受试者优先没看过的）；0 = 全部
    "max_session_s": 0.0,       # > 0：从开始算（含指导语、暂停）到这么多秒立即结束，按正常结束（events 的 time_limit）
    "min_fea_coverage": 0.8,
    "requeue_bad": True,
    "max_attempts": 2,
    "extra_ids": [],            # catalog 刺激 id，追加在场景刺激之后
    "templates": {},            # {trial_class: {fixation_s, stimulus_s, rating_timeout_s, recovery_s}}
    "headset_lang": "ja",       # 头显（受试者）界面语言 ja / zh / en
    "headset_voice": True,      # 头显语音提示（VOICEVOX，只有 ja）；开始时锁定，记入 meta.json 的 voice
    # ── v3（2026-11-25）──
    "instructions": True,       # 静息前先显示头显内指导语卡片（阶段 instructions）
    "practice_ids": [],         # 练习试次（catalog id），trial_class 强制为 practice，不进训练
    "posed_position": "end",    # 表演校准放在正式试次之前（start）还是之后（end）
    "posed_intro_s": 8.0,       # 表演校准前的说明卡片（阶段 posed_intro），0 = 不显示
    "posed_lead_s": 1.0,        # 每段 hold 之前的准备时间（阶段 posed_ready）
    "rest_end_s": 60.0,         # 最后一个正式试次之后的结束静息（rest，detail=end），0 = 不做
    "closing_ids": [],          # 情绪恢复刺激（catalog id）：整场最后播放，不评分，trial_class=closing
    "closing_s": 60.0,          # closing 刺激的呈现时长
    "rebaseline_after_pause_s": 60.0,   # 暂停 ≥ 该秒数（或出现过 user_absent）→ 继续后补一段静息；0 = 关闭
    "stimulus_release": "",     # 冻结的刺激集版本（Stimulus/releases/ 下的目录名）
    "questionnaires_required": ["pre:panas", "pre:ssq", "post:panas", "post:ssq", "post:ipq"],
}
HEADSET_LANGS = ("ja", "zh", "en")
ORDERS = ("fixed", "random", "balanced")
POSED_POSITIONS = ("start", "end")
SIDE_CLASSES = ("practice", "closing")          # 练习 / 结束刺激：不算正式试次、不重排、不进训练
Q_PHASES = ("pre", "post", "other")
# v3 之前的流程快照（续跑旧会话、或旧 meta 没有这些键）：按旧流程补，行为与 v3 之前相同
PRE_V3_FLOW = {"instructions": False, "practice_ids": [], "posed_position": "start", "posed_intro_s": 0.0,
               "posed_lead_s": 0.0, "rest_end_s": 0.0, "closing_ids": [], "rebaseline_after_pause_s": 0.0,
               "stimulus_release": ""}
_NUM_KEYS = ("rest_s", "fixation_s", "stimulus_s", "rating_timeout_s", "recovery_s", "ack_timeout_s",
             "posed_hold_s", "posed_relax_s", "recovery_long_s", "break_s")
# v3 新增的数值项：(下限, 上限)，越界夹到范围内（与 _NUM_KEYS 相同的处理）
_RANGE_KEYS = {"posed_intro_s": (0.0, 60.0), "posed_lead_s": (0.0, 5.0), "rest_end_s": (0.0, 600.0),
               "closing_s": (10.0, 300.0), "rebaseline_after_pause_s": (0.0, 600.0),
               "rating_after_s": (0.0, 600.0), "max_session_s": (0.0, 7200.0)}
_INT_KEYS = {"posed_reps": (0, 5), "long_recovery_arousal": (0, 9), "break_every": (0, 100), "max_attempts": (1, 3),
             "sample_per_condition": (0, 20)}
_BOOL_KEYS = ("require_label7", "ask_intensity", "requeue_bad", "instructions", "headset_voice", "ask_arousal",
              "allow_neutral")
SCALE_POINTS = {"va_points": (5, 9), "intensity_points": (3, 5)}   # 自评档数的可选值
LUM_SPREAD_MAX = 0.15           # 各条件场景刺激平均亮度（features.<line>.luminance）的最大允许差
BALANCE_TRIES = 2000            # balanced 块内打乱最多试几次
CONDITION_ORDER = ("HVHA", "HVLA", "LVHA", "LVLA", "NEU")   # balanced 分块公式里的条件序号 ci（固定）
LOW_V = ("LVHA", "LVLA")        # 整场第一个 / 最后一个正式试次不放这两类
INSTRUCTIONS_EST_S = {"nominal": 60.0, "expected": 90.0, "upper": 180.0}   # 指导语卡片（开放时长）的估时


def get() -> dict:
    with _LOCK:
        p = dict(DEFAULTS)
        if PROTOCOL_PATH.exists():
            try:
                p.update(json.loads(PROTOCOL_PATH.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
    p["headset_lang"] = norm_lang(p.get("headset_lang"))
    return p


def norm_lang(v) -> str:
    """头显语言规范化：ja / zh / en（大小写、空白不敏感），其他值一律回到缺省 ja。"""
    v = str(v or "").strip().lower()
    return v if v in HEADSET_LANGS else DEFAULTS["headset_lang"]


_lang_cache = {"key": None, "lang": DEFAULTS["headset_lang"], "voice": DEFAULTS["headset_voice"]}


def _headset_cached() -> dict:
    """当前流程的头显语言 / 语音开关（playback.state() 每 0.3 s 被轮询一次：按 protocol.json 的 mtime / size 缓存）。"""
    try:
        st = os.stat(PROTOCOL_PATH)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is None:
        return {"lang": DEFAULTS["headset_lang"], "voice": DEFAULTS["headset_voice"]}
    if key != _lang_cache["key"]:
        p = get()
        _lang_cache.update(key=key, lang=p["headset_lang"], voice=bool(p.get("headset_voice", True)))
    return _lang_cache


def headset_lang() -> str:
    """当前流程的头显语言。"""
    return _headset_cached()["lang"]


def headset_voice() -> bool:
    """当前流程是否开启头显语音提示。"""
    return bool(_headset_cached()["voice"])


def _id_list(body: dict, key: str) -> list:
    v = body[key] or []
    if not isinstance(v, list):
        raise ValueError(f"{key} 必须是列表")
    return [str(x).strip() for x in v if str(x).strip()]


def _finite(key: str, v) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{key} 必须是数字")
    if not math.isfinite(f):
        raise ValueError(f"{key} 必须是有限数字")
    return f


def save(body: dict) -> dict:
    p = get()
    if "scene_ids" in body:
        p["scene_ids"] = [str(x) for x in (body["scene_ids"] or [])]
    if "extra_ids" in body:
        p["extra_ids"] = [str(x) for x in (body["extra_ids"] or [])]
    for k in ("practice_ids", "closing_ids"):
        if k in body:
            p[k] = _id_list(body, k)
    if "templates" in body:
        p["templates"] = trialtypes.clean_overrides(body["templates"])
    if "order" in body:
        if body["order"] not in ORDERS:
            raise ValueError("order 只能是 fixed / random / balanced")
        p["order"] = body["order"]
    if "posed_position" in body:
        if body["posed_position"] not in POSED_POSITIONS:
            raise ValueError("posed_position 只能是 start / end")
        p["posed_position"] = body["posed_position"]
    for k, (lo, hi) in _RANGE_KEYS.items():
        if k in body:
            p[k] = max(lo, min(hi, _finite(k, body[k])))
    if "stimulus_release" in body:
        rel = str(body["stimulus_release"] or "").strip()
        if rel and not is_safe_id(rel):
            raise ValueError("stimulus_release 只能是字母、数字、_、-")
        if rel and not library.release_dir(rel).is_dir():
            raise ValueError(f"刺激集版本 {rel} 不存在（先用 DataSet/MyDataSet/freeze_stimuli.py --release {rel} 冻结）")
        p["stimulus_release"] = rel
    if "questionnaires_required" in body:
        out = []
        for x in _id_list(body, "questionnaires_required"):
            ph, _, inst = x.partition(":")
            if ph not in Q_PHASES or not inst or not is_safe_id(inst):
                raise ValueError(f"questionnaires_required 的每项是 <pre|post|other>:<量表 id>（{x}）")
            if x not in out:
                out.append(x)
        p["questionnaires_required"] = out
    if "line" in body:
        if body["line"] not in library.LINES:
            raise ValueError("line 只能是 image / video")
        p["line"] = body["line"]
    if "headset_lang" in body:
        v = str(body["headset_lang"] or "").strip().lower()
        if v not in HEADSET_LANGS:
            raise ValueError("headset_lang 只能是 ja / zh / en")
        p["headset_lang"] = v
    for k in _NUM_KEYS:
        if k in body:
            p[k] = max(0.0, min(3600.0, float(body[k])))
    for k, (lo, hi) in _INT_KEYS.items():
        if k in body:
            p[k] = max(lo, min(hi, int(body[k])))
    for k in _BOOL_KEYS:
        if k in body:
            p[k] = bool(body[k])
    for k, allowed in SCALE_POINTS.items():
        if k in body:
            try:
                v = int(body[k])
            except (TypeError, ValueError):
                v = -1
            if v not in allowed:
                raise ValueError(f"{k} 只能是 {' / '.join(map(str, allowed))}")
            p[k] = v
    if "min_fea_coverage" in body:
        p["min_fea_coverage"] = max(0.0, min(1.0, float(body["min_fea_coverage"])))
    if "rest_after_break_s" in body:
        p["rest_after_break_s"] = max(0.0, min(600.0, float(body["rest_after_break_s"])))
    if p["stimulus_s"] < 1:
        raise ValueError("刺激时长至少 1 秒")
    with _LOCK:
        PROTOCOL_PATH.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def is_main(s: dict) -> bool:
    """正式试次（不是练习 / 结束刺激）。"""
    return (s.get("trial_class") or "immersive") not in SIDE_CLASSES


def _side_item(cid: str, role: str, p: dict, seed: int, gen_pid: str, problems: list, warnings: list):
    """练习 / 结束刺激（catalog id）→ 刺激对象（trial_class / role 强制为 practice / closing；
    练习按完整自评，结束刺激不评分）；不能用时把原因追加进 problems 并返回 None。"""
    label = {"practice": "练习刺激", "closing": "结束（情绪恢复）刺激"}[role]
    it = catalog.get(cid)
    bad = catalog.problems_of(it, cid)
    if bad:
        problems += [f"{label}：{b}" for b in bad]
        return None
    s = catalog.to_headset(it, seed)
    if ":" in cid and s.get("pair_id"):
        dur = float(p.get("closing_s") or 60) if role == "closing" else _stimulus_s(s, p)
        g = pair_gate(s["pair_id"], s.get("line") or "", f"{label} {cid}", s, dur, gen_pid)
        problems += g["problems"]
        warnings += g["warnings"]
        if g["problems"]:
            return None
        if g["unreviewed"]:
            warnings.append(f"{label} {cid} 的视频还没人工看过：在 ③ 看过后点「视频可用」")
        s.update(g["fields"])
    return {**s, "trial_class": role, "role": role, "rating": "full" if role == "practice" else "none"}


def _pair_of(stimulus_id: str) -> str:
    """<pair>:image / <pair>:video → <pair>（两条线是同一张全景）；其他 id 原样。"""
    sid = str(stimulus_id or "")
    for suf in (":image", ":video"):
        if sid.endswith(suf):
            return sid[:-len(suf)]
    return sid


def resolve(p: dict | None = None, seed: int = 0) -> dict:
    """把流程展开成可执行的试次列表，并检查每个场景 / catalog 刺激能否播放。

    返回 {"items": [练习…, 场景（按场景列表顺序）…, extra_ids…, 结束刺激…], "problems": [...],
    "warnings": [...], "estimate": estimate_range(p, items), "balance": balance_layout(...) | None}；
    problems 非空就不能开始实验（除非开始前检查选了强制开始）；warnings 只提示，不阻止开始
    （需评分的试次数 < MIN_TRIALS、视频线的复核 / 时长 / 版本提示、整场太长又没有休息、
    各条件平均亮度差 > LUM_SPREAD_MAX、balanced 时某条件的场景数少于块数）。
    每项带 role：practice / main（场景）/ extra（extra_ids）/ closing。
    场景刺激附带 video_qc_pass / video_qc_mean / video_review（见 pair_gate）。
    seed 只影响 events 的抖动（同一种子展开结果相同）。
    """
    p = p or get()
    all_scenes = scenes.list_scenes()
    wanted = p["scene_ids"] or [s["id"] for s in all_scenes]
    by_id = {s["id"]: s for s in all_scenes}
    items, problems, warnings = [], [], []
    gen_pid = generating_pair_id()
    unreviewed, versions = [], {}
    lum = collections.defaultdict(list)            # 条件 → 场景刺激的 features.<line>.luminance
    for sid in wanted:
        s = by_id.get(sid)
        if not s:
            problems.append(f"流程里的场景 {sid} 已被删除")
            continue
        label = f"场景{s['no']}「{s['name']}」"
        if not s.get("selected"):
            problems.append(f"{label} 还没有选定图片")
            continue
        pid = s["selected"]["pair_id"]
        stim = catalog.get_stimulus(f"{pid}:{p['line']}", seed)
        g = pair_gate(pid, p["line"], label, stim, _stimulus_s(stim, p), gen_pid)
        problems += g["problems"]
        warnings += g["warnings"]
        if g["problems"] or not stim:
            continue
        if g["unreviewed"]:
            unreviewed.append(f"场景{s['no']}")
        if g["version"] is not None:
            versions.setdefault(str(g["version"]), []).append(f"场景{s['no']}")
        if g.get("luminance") is not None:
            lum[s["condition"]].append(g["luminance"])
        items.append({**stim, "scene_id": s["id"], "scene_no": s["no"], "scene_name": s["name"],
                      "condition": s["condition"], "role": "main", **g["fields"]})
    for cid in p.get("extra_ids") or []:
        it = catalog.get(cid)
        bad = catalog.problems_of(it, cid)
        if bad:
            problems += bad
            continue
        items.append({**catalog.to_headset(it, seed), "role": "extra"})
    if not items and not problems:
        problems.append("流程里没有场景")
    # 同一刺激 / 同一张全景（图片线与视频线）在正式 + 附加刺激里出现不止一次：开始时 attempt 只按以前的会话算，
    # 第二次呈现也会记成 attempt=1 的「新」试次进数据集（审查 2026-11-26）
    cnt = collections.Counter(_pair_of(s["id"]) for s in items)
    dup_main = sorted(k for k, n in cnt.items() if n > 1)
    if dup_main:
        problems.append("同一刺激（或同一张全景的图片线 / 视频线）在正式 / 附加刺激里出现了不止一次（"
                        + "、".join(dup_main[:5]) + "）：第二次呈现会被当成新的试次，请去掉重复")
    main_ids = {_pair_of(s["id"]) for s in items}
    practice = [s for cid in p.get("practice_ids") or []
                if (s := _side_item(str(cid), "practice", p, seed, gen_pid, problems, warnings))]
    closing = [s for cid in p.get("closing_ids") or []
               if (s := _side_item(str(cid), "closing", p, seed, gen_pid, problems, warnings))]
    dup = sorted({s["id"] for s in practice + closing if _pair_of(s["id"]) in main_ids})
    if dup:
        problems.append("练习 / 结束刺激与正式刺激重复（" + "、".join(dup[:5])
                        + "）：练习的曝光会让正式试次的 attempt 变成 2（不可用），请换别的刺激")
    items = practice + items + closing
    if len(lum) > 1:
        means = {c: sum(v) / len(v) for c, v in lum.items()}
        spread = max(means.values()) - min(means.values())
        if spread > LUM_SPREAD_MAX:
            warnings.append(f"各条件场景刺激的平均亮度相差 {spread:.2f}（> {LUM_SPREAD_MAX:g}；"
                            + " / ".join(f"{c} {means[c]:.2f}" for c in CONDITION_ORDER if c in means)
                            + f"，features.{p['line']}.luminance）：亮度差会与情绪条件混淆，考虑换选亮度接近的图")
    balance = None
    if (p.get("order") or "") == "balanced":
        mains = [s for s in items if s.get("role") == "main"]
        extras = [s for s in items if s.get("role") == "extra"]
        if mains or extras:
            balance = balance_layout(mains, extras, p.get("break_every"))
            warnings += balance["warnings"]
    if unreviewed:
        warnings.append(f"{len(unreviewed)} 个场景的视频还没人工看过（{'、'.join(unreviewed[:8])}"
                        f"{'…' if len(unreviewed) > 8 else ''}）：在 ③ 逐个看过后点「视频可用」")
    if len(versions) > 1:
        warnings.append("选定的视频来自不同版本的视频流水线（" + "；".join(
            f"v{v}：{'、'.join(sc[:4])}{'…' if len(sc) > 4 else ''}" for v, sc in sorted(versions.items()))
            + "）：同一场实验建议全部用同一版本重新生成")
    if p.get("headset_voice", True):
        if p.get("headset_lang", "ja") != "ja":
            warnings.append("头显语音提示只有日语音频：头显语言不是日本語时不会念（只显示文字）")
        elif not voice.durations("ja"):
            warnings.append("开启了头显语音提示，但还没生成语音（tools/voicevox/gen_voice.py），头显只会显示文字；"
                            "生成后要重新打包安装 APK")
    n_rated = n_rated_trials(sample_items(items, p))
    if items and n_rated < MIN_TRIALS:
        warnings.append(f"计划的需评分试次只有 {n_rated} 个，少于建议的 {MIN_TRIALS} 个（每名受试者可用试次会偏少）")
    est = estimate_range(p, items)
    if items and est["expected_s"] > FATIGUE_S and not int(p.get("break_every") or 0):
        warnings.append(f"整场预计约 {est['expected_s'] / 60:.0f}–{est['upper_s'] / 60:.0f} 分钟且没有中途休息："
                        "建议 break_every=10、break_s=90、rest_after_break_s=30")
    return {"items": items, "problems": problems, "warnings": warnings, "estimate": est, "balance": balance}


def generating_pair_id() -> str:
    """刺激生成线程此刻正在处理的 pair_id（没在跑 / 读不到为空串）。懒加载 generator（只读 status）。"""
    try:
        from . import generator
        st = generator.status()
    except Exception:                       # noqa: BLE001 —— 只是检查项，生成模块出错不能挡住流程检查
        return ""
    if not st.get("running"):
        return ""
    return str((st.get("current") or {}).get("pair_id") or "")


def _stimulus_s(stim: dict | None, p: dict) -> float:
    """该刺激的刺激阶段时长（按试次模板；没有刺激时取流程设置）。"""
    if not stim:
        return float(p.get("stimulus_s") or 0)
    try:
        return float(trialtypes.plan(stim, {**DEFAULTS, **p})["stimulus_s"])
    except (KeyError, TypeError, ValueError):
        return float(p.get("stimulus_s") or 0)


def review_valid(meta: dict) -> dict | None:
    """meta.video_review 只在 sha == meta.sha.video（复核时看的就是现在这个文件）时有效；无效返回 None。"""
    rev = meta.get("video_review")
    sha = (meta.get("sha") or {}).get("video") or ""
    if isinstance(rev, dict) and rev.get("verdict") in ("ok", "reject") and sha and rev.get("sha") == sha:
        return rev
    return None


def pair_gate(pid: str, line: str, label: str, stim: dict | None, stimulus_s: float, gen_pid: str = "") -> dict:
    """场景选定的那一对能不能按 line 进实验（接口约定 2.11）→ {problems, warnings, fields, unreviewed, version,
    luminance}（luminance = meta.features.<line>.luminance，没有为 None）。

    任何线：qc=reject → problem；stim 为空（找不到该线的刺激）→ problem。
    视频线 problems（按此顺序，只报第一条）：没有视频 / 生成线程正在处理该对 / matched 不为 true /
    没有 video_qc（旧流水线）/ video_qc.pass 为 false 且没有有效的人工 ok / 有效的人工 reject。
    视频线 warnings：没有有效的人工复核（unreviewed=True，由调用方汇总成一条）/
    video_info.duration_s < 刺激时长且不是整周期循环；version = video_params.version（调用方查是否混用）。
    fields = {video_qc_pass, video_qc_mean, video_review}（video_review 附 valid）给 items 用。
    只读 library.read_meta，不改 library.py。
    """
    out = {"problems": [], "warnings": [], "fields": {}, "unreviewed": False, "version": None, "luminance": None}
    try:
        meta = library.read_meta(pid) or {}
    except ValueError:
        meta = {}
    try:                                    # 低层特征（resolve 按条件比较平均亮度）：该线的 features.<line>.luminance
        v = float(((meta.get("features") or {}).get(line) or {})["luminance"])
        out["luminance"] = v if math.isfinite(v) else None
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    vqc = meta.get("video_qc") if isinstance(meta.get("video_qc"), dict) else None
    rev = meta.get("video_review") if isinstance(meta.get("video_review"), dict) else None
    valid = review_valid(meta)
    out["fields"] = {"video_qc_pass": vqc.get("pass") if vqc else None,
                     "video_qc_mean": vqc.get("qc_mean") if vqc else None,
                     "video_review": {**rev, "valid": valid is not None} if rev else None}
    if meta.get("qc") == "reject":
        out["problems"].append(f"{label} 选定的那一对已被质检剔除（qc=reject）：在 ③ 换选一张")
        return out
    if meta.get("replacing"):
        # 生成器替换文件途中中断（meta.replacing 还在，generator.recover_interrupted 会在下次查询 / 生成时收尾）：
        # 文件与 meta 的 sha 可能对不上，两条线都不能用（审查 2026-11-26）
        out["problems"].append(f"{label} 选定的那一对正处在「替换文件」的中断状态：先在 ③ 打开生成状态让它收尾，再复核")
        return out
    vqc0 = meta.get("video_qc") if isinstance(meta.get("video_qc"), dict) else {}
    if line == "video" and vqc0.get("measured_frac") is not None and vqc0.get("min_measured") is not None             and float(vqc0["measured_frac"]) < float(vqc0["min_measured"]):
        out["warnings"].append(f"{label} 视频的漂移质检只测到 {float(vqc0['measured_frac']):.0%} 的帧（亮度变化太大），"
                               "漂移值不可靠：人工复核时重点看结构是否漂移")
    if line == "video" and ((meta.get("video_loop") or {}).get("ghost_flag")):
        out["warnings"].append(f"{label} 视频的循环接缝有重影（video_loop.ghost_flag）：复核时看接缝处")
    has_video = bool((meta.get("files") or {}).get("video"))
    if line != "video":
        if not stim:
            out["problems"].append(f"{label} 选定的那一对没有图片")
        return out
    generating = bool(gen_pid) and gen_pid == pid
    if not stim or not has_video:
        out["problems"].append(f"{label} 还没有视频" + ("（正在生成）" if generating
                                                       else "：在 ③ 点「▶ 为所有已选图生成视频」"))
        return out
    if generating:
        out["problems"].append(f"{label} 正在生成视频（会替换视频文件）：等生成结束")
    elif meta.get("matched") is not True:
        out["problems"].append(f"{label} 视频与静帧不匹配（matched=false）：重新生成该对视频")
    elif vqc is None:
        out["problems"].append(f"{label} 视频由旧流水线生成（没有 video_qc）：重新生成")
    elif vqc.get("pass") is False and not (valid and valid.get("verdict") == "ok"):
        try:
            why = f"{float(vqc.get('qc_mean')):.1f} px > {float(vqc.get('threshold')):g}"
        except (TypeError, ValueError):
            why = (meta.get("qc_note") or "")[:80]
        out["problems"].append(f"{label} 结构漂移自动检测未通过（{why}）：在 ③ 看过视频后点「视频可用」，或重新生成")
    elif valid and valid.get("verdict") == "reject":
        out["problems"].append(f"{label} 视频已被人工剔除" + (f"（{valid.get('note')}）" if valid.get("note") else "")
                               + "：在 ③ 换选或重新生成")
    if out["problems"]:
        return out
    out["unreviewed"] = valid is None
    info = meta.get("video_info") if isinstance(meta.get("video_info"), dict) else {}
    try:
        dur = float(info.get("duration_s"))
    except (TypeError, ValueError):
        dur = None
    if dur is not None and 0 < dur < stimulus_s - 0.05 and not info.get("whole_periods"):
        out["warnings"].append(f"{label} 视频只有 {dur:g} s，短于刺激时长 {stimulus_s:g} s，且不是整周期循环："
                               f"第 {dur:g} s 处的循环接缝可见")
    vp = meta.get("video_params") if isinstance(meta.get("video_params"), dict) else {}
    out["version"] = vp.get("version")
    return out


def sample_items(items: list, p: dict, seed: int = 0, exposures=None) -> list:
    """每场随机抽场景（2026-12-04 用户要求「每次启动或者换人都是随机的一组」）。

    sample_per_condition = k > 0 时，正式场景刺激（role=main）每个条件只留 k 个：先按 seed 打乱，再按该受试者的
    曝光次数（exposures {stimulus_id: 次数}）稳定排序，所以同一受试者优先抽没看过的、同样少的随机。
    保持 items 原来的相对顺序（之后由 order_items 排序）；extra / 练习 / 结束刺激不动；某条件不足 k 个时全留。
    幂等：对已抽过的列表（每条件 ≤ k）再抽结果不变——estimate_s / estimate_range 因此可以放心再抽一次。
    k = 0 时原样返回（全部 scene_ids）。"""
    k = int((p or {}).get("sample_per_condition") or 0)
    if k <= 0:
        return list(items)
    rng = random.Random(f"{seed}:sample")
    exp = exposures or {}
    by = collections.defaultdict(list)
    for i, s in enumerate(items):
        if _role(s) == "main":
            by[s.get("condition") or ""].append(i)
    keep = set()
    for cond in sorted(by):
        idx = by[cond]
        rng.shuffle(idx)
        idx.sort(key=lambda i: exp.get(items[i]["id"], 0))
        keep.update(idx[:k])
    return [s for i, s in enumerate(items) if _role(s) != "main" or i in keep]


def n_rated_trials(items: list) -> int:
    """需要自评的正式试次数（rating=none 的刺激、练习、结束刺激都不算）。"""
    return sum(1 for s in items if (s.get("rating") or "full") != "none" and is_main(s))


def playlist(p: dict, seed: int, cb_index: int = 0) -> list:
    """按 order 生成本次会话的试次顺序：练习在最前、结束刺激在最后，中间是排好序的正式试次。
    sample_per_condition > 0 时先按 seed 抽场景（sample_items；不看曝光，开始实验时 start_sequence 自己带曝光抽）。
    cb_index 只对 balanced 有用（跨受试者轮换各场景所在的块）。"""
    return order_items(sample_items(resolve(p, seed)["items"], p, seed), p, seed, cb_index)


def order_items(items: list, p: dict, seed: int, cb_index: int = 0) -> list:
    practice = [s for s in items if s.get("trial_class") == "practice"]
    closing = [s for s in items if s.get("trial_class") == "closing"]
    main = [s for s in items if is_main(s)]
    order = p.get("order") or "random"
    if order == "fixed":
        mid = main
    elif order == "balanced":
        mid = _balanced_order(main, p.get("break_every"), seed, cb_index)
    else:
        mid = _random_order(main, seed)
    return practice + mid + closing


def _random_order(items: list, seed: int) -> list:
    items = list(items)
    rng = random.Random(seed)
    best, best_v = list(items), None
    for _ in range(300):
        rng.shuffle(items)
        v = _violations(items)
        if best_v is None or v < best_v:
            best, best_v = list(items), v
        if v == 0:
            break
    return best


def block_sizes(n_main: int, break_every) -> list:
    """balanced 的目标块长：break_every > 0 时每 break_every 个正式试次一块（最后一块可以短），否则前后两半。"""
    if n_main <= 0:
        return []
    k = int(break_every or 0)
    if k > 0:
        return [k] * (n_main // k) + ([n_main % k] if n_main % k else [])
    return [s for s in (math.ceil(n_main / 2), n_main // 2) if s > 0]


def _cond_index(cond: str, extra: list) -> int:
    if cond in CONDITION_ORDER:
        return CONDITION_ORDER.index(cond)
    return len(CONDITION_ORDER) + extra.index(cond)


def _assign_blocks(mains: list, extras: list, sizes: list, cb_index: int, rng) -> list:
    """场景刺激按 A3 的公式分块，extra 刺激逐个放进离目标块长最远（同分按 rng）的块。"""
    n_b = len(sizes)
    blocks = [[] for _ in range(n_b)]
    if not n_b:
        return blocks
    groups = collections.OrderedDict()                 # 条件 → 场景（按 scene_ids 里的顺序）
    for s in mains:
        groups.setdefault(s.get("condition") or "", []).append(s)
    unknown = sorted(c for c in groups if c not in CONDITION_ORDER)
    for cond, ss in groups.items():
        ci, k = _cond_index(cond, unknown), len(ss)
        for j, s in enumerate(ss):
            blocks[((j + cb_index + ci) % k) * n_b // k].append(s)
    ex = list(extras)
    rng.shuffle(ex)
    for s in ex:
        gaps = [sizes[b] - len(blocks[b]) for b in range(n_b)]
        best = max(gaps)
        blocks[rng.choice([b for b in range(n_b) if gaps[b] == best])].append(s)
    return blocks


def _end_violations(seq: list) -> int:
    """整场第一个 / 最后一个正式试次是 LVHA / LVLA 各算一次违例。"""
    if not seq:
        return 0
    return int(seq[0].get("condition") in LOW_V) + int(seq[-1].get("condition") in LOW_V)


def _role(s: dict) -> str:
    """resolve 给的 role；没有（旧数据）时按有没有 scene_no 判场景 / 附加刺激。"""
    return s.get("role") or ("main" if s.get("scene_no") is not None else "extra")


def _cond_key(c: str):
    return (CONDITION_ORDER.index(c) if c in CONDITION_ORDER else len(CONDITION_ORDER), c)


def _balanced_order(main: list, break_every, seed: int, cb_index: int) -> list:
    mains = [s for s in main if _role(s) == "main"]
    extras = [s for s in main if _role(s) != "main"]
    rng = random.Random(seed)
    blocks = _assign_blocks(mains, extras, block_sizes(len(main), break_every), max(0, int(cb_index or 0)), rng)
    best, best_v = [s for b in blocks for s in b], None
    for _ in range(BALANCE_TRIES):
        for b in blocks:
            rng.shuffle(b)
        seq = [s for b in blocks for s in b]
        v = _violations(seq) + _end_violations(seq)
        if best_v is None or v < best_v:
            best, best_v = seq, v
        if v == 0:
            break
    return best


def balance_layout(mains: list, extras: list, break_every) -> dict:
    """balanced 方案的分块情况（与 cb_index 无关：轮换只改变哪个场景进哪块，不改变每块每条件的数量）。
    → {n_blocks, target_sizes, block_sizes, by_block: [{条件: 数量}], desc, warnings}。"""
    sizes = block_sizes(len(mains) + len(extras), break_every)
    blocks = _assign_blocks(mains, extras, sizes, 0, random.Random(0))
    by_block = [dict(sorted(collections.Counter(s.get("condition") or "" for s in b).items(),
                            key=lambda kv: _cond_key(kv[0]))) for b in blocks]
    desc = "；".join(f"第{i + 1}块 {len(b)} 个（" + " / ".join(f"{c} {n}" for c, n in by_block[i].items()) + "）"
                    for i, b in enumerate(blocks))
    warns = []
    per_cond = collections.Counter(s.get("condition") or "" for s in mains)
    few = [f"{c} {n}" for c, n in per_cond.items() if 0 < n < len(sizes)]
    if few:
        warns.append(f"平衡顺序：分成 {len(sizes)} 块，但这些条件的场景数少于块数（{'、'.join(few)}），"
                     "有的块里没有该条件")
    return {"n_blocks": len(sizes), "target_sizes": sizes, "block_sizes": [len(b) for b in blocks],
            "by_block": by_block, "desc": desc, "warnings": warns}


def _violations(items: list) -> int:
    """顺序约束的违例数：同条件连续 > 2、同 trial_class 连续 > 3、同 habituation_group 间隔 < 3。"""
    n = 0
    run_c = run_t = 1
    for a, b in zip(items, items[1:]):
        run_c = run_c + 1 if a["condition"] == b["condition"] else 1
        run_t = run_t + 1 if a.get("trial_class", "immersive") == b.get("trial_class", "immersive") else 1
        n += (run_c > 2) + (run_t > 3)
    last = {}
    for i, s in enumerate(items):
        g = s.get("habituation_group")
        if g:
            if g in last and i - last[g] < 3:
                n += 1
            last[g] = i
    return n


POSED_ORDER = ["neutral", "happy", "surprise", "sad", "angry", "fear", "disgust"]


def posed_cues(p: dict, seed: int) -> list:
    """表演校准的提示序列：每轮 7 类各一次，第 1 轮固定顺序（先易后难），之后各轮按种子打乱。"""
    rng = random.Random(seed ^ 0x5EED)
    cues = []
    for r in range(int(p.get("posed_reps", 0))):
        order = list(POSED_ORDER)
        if r > 0:
            rng.shuffle(order)
        cues += [{"rep": r + 1, "emotion": e} for e in order]
    return cues


def _n_breaks(n: int, break_every) -> int:
    k = int(break_every or 0)
    return (max(0, n - 1) // k) if k > 0 else 0


def _n_main(n: int, items: list | None) -> int:
    """正式试次数（休息按它算）：给了 items 时不算练习 / 结束刺激。"""
    return sum(1 for s in items if is_main(s)) if items is not None else n


def _posed_s(p: dict) -> float:
    """表演校准名义时长：说明卡 + 每段（准备 + hold + 放松）。posed_reps=0 时为 0。
    说明卡 / 准备时间按实际值（开启语音时至少念得完，voice.effective_posed）。"""
    reps = int(p.get("posed_reps", 0) or 0)
    if reps <= 0:
        return 0.0
    intro, lead = voice.effective_posed(p)
    unit = float(p.get("posed_hold_s", 0) or 0) + float(p.get("posed_relax_s", 0) or 0) + lead
    return intro + reps * 7 * unit


def estimate_s(p: dict, n: int, items: list | None = None) -> float:
    """整场名义时长（按每个刺激的试次模板估；没给 items 时按 n 个图片线试次、自评 15 秒估）。
    含指导语（开放时长按 INSTRUCTIONS_EST_S 估）、表演说明卡 / 准备时间、结束静息；练习 / 结束刺激按各自模板。
    不算重看、长恢复、加载等待；更现实的范围见 estimate_range。"""
    if items is not None:
        items = sample_items(items, p)          # 每场抽场景时按抽到的个数估
        n = len(items)
        trials = sum(trialtypes.estimate_s(s, p) for s in items)
    else:
        trials = n * (p["fixation_s"] + p["stimulus_s"] + 15 + p["recovery_s"])
    breaks = _n_breaks(_n_main(n, items), p.get("break_every")) * (float(p.get("break_s") or 0)
                                                                   + float(p.get("rest_after_break_s") or 0))
    instr = INSTRUCTIONS_EST_S["nominal"] if p.get("instructions") else 0.0
    total = p["rest_s"] + instr + _posed_s(p) + trials + breaks + float(p.get("rest_end_s") or 0)
    cap = float(p.get("max_session_s") or 0)
    return min(total, cap) if cap > 0 else total


# ── 时长范围（estimate_range）的经验参数 ──
# 加载 = 进入刺激阶段到头显确认首帧（视频要 prepare）；upper 取 ×2
LOAD_S = {"video": 1.5, "image": 0.5}
LOAD_OTHER_S = 1.0
# 自评唤醒度 ≥ long_recovery_arousal 的概率（→ 恢复期延长到 recovery_long_s）：高唤醒条件常见
LONG_P = {"expected": {"HVHA": 0.5, "LVHA": 0.5}, "upper": {"HVHA": 1.0, "LVHA": 1.0}}
LONG_P_OTHER = {"expected": 0.1, "upper": 0.3}
REQUEUE_P = {"expected": 0.10, "upper": 0.25}        # requeue_bad 时，每个试次被重排再看一遍的概率
POSED_RETRY_P = {"expected": 0.1, "upper": 1.0}      # 每段表演被补做的概率（每轮每类最多一次）
FLUSH_S = 2.0                                        # 收尾：最后一批 blendshape 到齐再算覆盖率
FATIGUE_S = 1200.0                                   # 预计超过 20 分钟且没有中途休息 → warnings


def estimate_range(p: dict, items: list) -> dict:
    """整场时长的三档估计 → {nominal_s, expected_s, upper_s, parts{...}, parts_upper{...}}（接口约定 C5）。

    nominal_s = estimate_s（名义值，评分按 trialtypes.RATING_EST_S）。expected / upper 在名义值上加：
      rating_extra_s   评分按 RATING_EXPECTED_S / RATING_UPPER_S（完整 SAM 20 / 30 s，快评 5 / 8 s）与名义值之差
      long_recovery_s  高唤醒延长恢复：概率 LONG_P（HVHA / LVHA 0.5 / 1.0，其他 0.1 / 0.3）× (recovery_long_s − recovery_s)
      requeue_s        requeue_bad 时每个试次以 REQUEUE_P（0.10 / 0.25）的概率重看一遍
      load_s           头显加载 / 准备：LOAD_S（视频 1.5、图片 0.5、其他 1.0 s；upper ×2）+ 收尾 2 s
      posed_retry_s    表演补做：POSED_RETRY_P（0.1 / 1.0）× 每段时长
      breaks_s / rest_after_break_s   按重排后的正式试次数算休息次数
      instructions_s   指导语卡片（开放时长）：INSTRUCTIONS_EST_S 90 / 180 s；posed_s 含说明卡与每段准备时间；
      rest_end_s       结束静息。练习 / 结束刺激按各自模板算进 trials_s，不延长恢复、不重排。
    默认 20 个场景的视频线流程（v3 之前的流程）：名义 ≈ 1358 s，expected ≈ 1740 s，upper ≈ 2440 s。
    不含戴头显、预缓存、问卷等准备时间（约 15–20 分钟）。p 可以是流程（protocol.json）或本场 settings。
    """
    q = {**DEFAULTS, **(p or {})}
    items = sample_items(items, q)              # 每场抽场景时按抽到的个数估（幂等）
    n = len(items)
    n_main = _n_main(n, items)
    plans = [trialtypes.estimate_plan(s, q) for s in items]
    posed_n = int(q.get("posed_reps") or 0) * 7
    posed_unit = float(q.get("posed_hold_s") or 0) + float(q.get("posed_relax_s") or 0)
    thr = int(q.get("long_recovery_arousal") or 0)
    rec_long = float(q.get("recovery_long_s") or 0)
    requeue = bool(q.get("requeue_bad"))
    out = {"nominal_s": round(estimate_s(q, n, items), 1)}
    for case, rtab, load_k in (("expected", trialtypes.RATING_EXPECTED_S, 1.0),
                               ("upper", trialtypes.RATING_UPPER_S, 2.0)):
        trials = rating_extra = long_rec = load = unit_sum = 0.0
        for s, pl in zip(items, plans):
            r_nom, r_case = trialtypes.rating_s(pl), trialtypes.rating_s(pl, rtab)
            ld = LOAD_S.get(s.get("media") or "", LOAD_OTHER_S) * load_k
            core_nom = trialtypes.core_s(pl, r_nom, q)          # 注视 + 刺激 + 评分 + 恢复（边看边评时评分在刺激段里）
            core_case = trialtypes.core_s(pl, r_case, q)
            trials += core_nom
            rating_extra += core_case - core_nom
            load += ld
            if not is_main(s):                  # 练习 / 结束刺激：不延长恢复、不重排
                continue
            if thr and pl["rating"] != "none":
                prob = LONG_P[case].get(s.get("condition") or "", LONG_P_OTHER[case])
                long_rec += prob * max(0.0, rec_long - pl["recovery_s"])
            unit_sum += core_case + ld
        n_case = n_main + (int(round(n_main * REQUEUE_P[case])) if requeue else 0)
        nb = _n_breaks(n_case, q.get("break_every"))
        parts = {
            "instructions_s": INSTRUCTIONS_EST_S[case] if q.get("instructions") else 0.0,
            "rest_s": float(q.get("rest_s") or 0),
            "posed_s": _posed_s(q),
            "posed_retry_s": posed_n * POSED_RETRY_P[case] * posed_unit,
            "trials_s": trials,
            "rating_extra_s": rating_extra,
            "long_recovery_s": long_rec,
            "requeue_s": REQUEUE_P[case] * unit_sum if requeue else 0.0,
            "load_s": load + (FLUSH_S if n else 0.0),
            "breaks_s": nb * float(q.get("break_s") or 0),
            "rest_after_break_s": nb * float(q.get("rest_after_break_s") or 0),
            "rest_end_s": float(q.get("rest_end_s") or 0),
        }
        total = sum(parts.values())
        cap = float(q.get("max_session_s") or 0)
        out[f"{case}_s"] = round(min(total, cap) if cap > 0 else total, 1)   # 到时间就结束（max_session_s）
        out["parts" if case == "expected" else "parts_upper"] = {k: round(v, 1) for k, v in parts.items()}
    return out
