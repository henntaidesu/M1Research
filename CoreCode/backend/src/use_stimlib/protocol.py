"""④ 实验流程：用哪些场景、什么顺序、各阶段多长。存于 Stimulus/protocol.json。

一次实验（会话）的结构：
    静息基线 rest_s（灰屏，整场一次，作个人校准）
    表演校准 posed_reps 轮 × 7 类（提示「请做出 X 的表情」保持 posed_hold_s，放松 posed_relax_s）
    对每个场景：注视 fixation_s → 刺激 stimulus_s → 自评 → 恢复 recovery_s
        自评唤醒度 ≥ long_recovery_arousal 时恢复期延长到 recovery_long_s
        每 break_every 个试次插一次休息 break_s（操作员可点「跳过」提前结束；休息期间不判掉线，
        受试者可以摘下头显，休息结束时再检查一次）；rest_after_break_s > 0 时休息后再做一段静息
        （phase=rest，事件 detail=after_break），重新戴上头显后面部追踪的基线会变，给数据脚本重新取基线
    结束

视频线的流程检查（resolve，接口约定 2.11）：选定的那一对没有视频 / 正在生成 / matched 不为 true /
旧流水线（没有 video_qc）/ 结构漂移自动检测未通过且没有有效的人工「视频可用」/ 人工剔除 → problems；
没有有效的人工复核、视频短于刺激时长且不是整周期、选定的视频来自不同版本的流水线 → warnings。
人工复核 meta.video_review = {verdict: ok|reject, note, ts_ms, sha}，只在 sha == meta.sha.video 时有效
（重新生成视频后自动失效；catalog.set_video_review 写入）。任何线：选定的那一对 qc=reject → problems。

时长估计：estimate_s = 名义值（评分按 15 s、不算重看 / 长恢复 / 加载）；estimate_range 另给
expected / upper 两档（见该函数），整场预计超过 20 分钟又没有中途休息时给 warnings。

数据质量（每试次，见 playback.py 与接口约定 2.2 / 2.5）：
    fea_cov = 刺激期间按 100 ms 分箱、至少有一帧视觉 FEA 的箱数 / 总箱数（不依赖声明的采样率）。
    quality：ok / bad（已呈现但覆盖率 < min_fea_coverage）/ not_shown（确认超时或确认前被跳过）/
             skipped（呈现后被操作员跳过，或刺激阶段内被「停止」截断）/ interrupted（刺激阶段内暂停过）。
    requeue_bad 时：not_shown 原样补到队尾（attempt 不变）；bad / interrupted 在 attempt < max_attempts
    且 ethics_tier 为 0 时重看（attempt = 已曝光次数 + 1）；skipped 不重排；每个刺激最多重排 3 次。
    「可用试次」= quality 为 ok 且 attempt 为 1 且已评分。

order：
    fixed    按场景列表顺序（场景1 → 场景2 → …），extra_ids 接在后面
    random   每名受试者按种子随机打乱（推荐：排除顺序效应），约束：
             同一条件不连续超过 2 次；同一 trial_class 不连续超过 3 次；
             同一 habituation_group（如 startle）的刺激尽量相隔 ≥ 3 个试次（做不到时取违例最少的顺序）

extra_ids：catalog 里的刺激 id（事件场景、模仿片段、带常模视频……），追加在场景刺激之后，
    混合范式先这样拼；不存在 / 已剔除 / 已停用的 id 会作为 problems 报出来。
templates：按 trial_class 覆盖试次模板的时长（见 trialtypes.py）。
"""
import json
import random
import threading

from .. import config
from . import catalog, library, scenes, trialtypes

PROTOCOL_PATH = config.IMAGE_DIR / "protocol.json"
_LOCK = threading.Lock()

# 每名受试者建议至少有这么多「需评分」的试次（少于它只给 warnings，不阻止开始；
# 开始前检查的 trials 项、prepare_trial_dataset.py --min-trials 的默认值都用它）
MIN_TRIALS = 14

DEFAULTS = {
    "scene_ids": [],            # 空 = 全部场景（按场景列表顺序）
    "order": "random",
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
    "ask_intensity": True,      # 追问所选情绪的强度 1–5
    "min_fea_coverage": 0.8,
    "requeue_bad": True,
    "max_attempts": 2,
    "extra_ids": [],            # catalog 刺激 id，追加在场景刺激之后
    "templates": {},            # {trial_class: {fixation_s, stimulus_s, rating_timeout_s, recovery_s}}
}
_NUM_KEYS = ("rest_s", "fixation_s", "stimulus_s", "rating_timeout_s", "recovery_s", "ack_timeout_s",
             "posed_hold_s", "posed_relax_s", "recovery_long_s", "break_s")
_INT_KEYS = {"posed_reps": (0, 5), "long_recovery_arousal": (0, 9), "break_every": (0, 100), "max_attempts": (1, 3)}
_BOOL_KEYS = ("require_label7", "ask_intensity", "requeue_bad")


def get() -> dict:
    with _LOCK:
        p = dict(DEFAULTS)
        if PROTOCOL_PATH.exists():
            try:
                p.update(json.loads(PROTOCOL_PATH.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
    return p


def save(body: dict) -> dict:
    p = get()
    if "scene_ids" in body:
        p["scene_ids"] = [str(x) for x in (body["scene_ids"] or [])]
    if "extra_ids" in body:
        p["extra_ids"] = [str(x) for x in (body["extra_ids"] or [])]
    if "templates" in body:
        p["templates"] = trialtypes.clean_overrides(body["templates"])
    if "order" in body:
        if body["order"] not in ("fixed", "random"):
            raise ValueError("order 只能是 fixed / random")
        p["order"] = body["order"]
    if "line" in body:
        if body["line"] not in library.LINES:
            raise ValueError("line 只能是 image / video")
        p["line"] = body["line"]
    for k in _NUM_KEYS:
        if k in body:
            p[k] = max(0.0, min(3600.0, float(body[k])))
    for k, (lo, hi) in _INT_KEYS.items():
        if k in body:
            p[k] = max(lo, min(hi, int(body[k])))
    for k in _BOOL_KEYS:
        if k in body:
            p[k] = bool(body[k])
    if "min_fea_coverage" in body:
        p["min_fea_coverage"] = max(0.0, min(1.0, float(body["min_fea_coverage"])))
    if "rest_after_break_s" in body:
        p["rest_after_break_s"] = max(0.0, min(600.0, float(body["rest_after_break_s"])))
    if p["stimulus_s"] < 1:
        raise ValueError("刺激时长至少 1 秒")
    with _LOCK:
        PROTOCOL_PATH.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def resolve(p: dict | None = None, seed: int = 0) -> dict:
    """把流程展开成可执行的试次列表，并检查每个场景 / catalog 刺激能否播放。

    返回 {"items": [...按场景列表顺序，再接 extra_ids...], "problems": [...], "warnings": [...],
    "estimate": estimate_range(p, items)}；
    problems 非空就不能开始实验（除非开始前检查选了强制开始）；warnings 只提示，不阻止开始
    （需评分的试次数 < MIN_TRIALS、视频线的复核 / 时长 / 版本提示、整场太长又没有休息）。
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
        items.append({**stim, "scene_id": s["id"], "scene_no": s["no"], "scene_name": s["name"],
                      "condition": s["condition"], **g["fields"]})
    for cid in p.get("extra_ids") or []:
        it = catalog.get(cid)
        bad = catalog.problems_of(it, cid)
        if bad:
            problems += bad
            continue
        items.append(catalog.to_headset(it, seed))
    if not items and not problems:
        problems.append("流程里没有场景")
    if unreviewed:
        warnings.append(f"{len(unreviewed)} 个场景的视频还没人工看过（{'、'.join(unreviewed[:8])}"
                        f"{'…' if len(unreviewed) > 8 else ''}）：在 ③ 逐个看过后点「视频可用」")
    if len(versions) > 1:
        warnings.append("选定的视频来自不同版本的视频流水线（" + "；".join(
            f"v{v}：{'、'.join(sc[:4])}{'…' if len(sc) > 4 else ''}" for v, sc in sorted(versions.items()))
            + "）：同一场实验建议全部用同一版本重新生成")
    n_rated = n_rated_trials(items)
    if items and n_rated < MIN_TRIALS:
        warnings.append(f"计划的需评分试次只有 {n_rated} 个，少于建议的 {MIN_TRIALS} 个（每名受试者可用试次会偏少）")
    est = estimate_range(p, items)
    if items and est["expected_s"] > FATIGUE_S and not int(p.get("break_every") or 0):
        warnings.append(f"整场预计约 {est['expected_s'] / 60:.0f}–{est['upper_s'] / 60:.0f} 分钟且没有中途休息："
                        "建议 break_every=10、break_s=90、rest_after_break_s=30")
    return {"items": items, "problems": problems, "warnings": warnings, "estimate": est}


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
    """场景选定的那一对能不能按 line 进实验（接口约定 2.11）→ {problems, warnings, fields, unreviewed, version}。

    任何线：qc=reject → problem；stim 为空（找不到该线的刺激）→ problem。
    视频线 problems（按此顺序，只报第一条）：没有视频 / 生成线程正在处理该对 / matched 不为 true /
    没有 video_qc（旧流水线）/ video_qc.pass 为 false 且没有有效的人工 ok / 有效的人工 reject。
    视频线 warnings：没有有效的人工复核（unreviewed=True，由调用方汇总成一条）/
    video_info.duration_s < 刺激时长且不是整周期循环；version = video_params.version（调用方查是否混用）。
    fields = {video_qc_pass, video_qc_mean, video_review}（video_review 附 valid）给 items 用。
    只读 library.read_meta，不改 library.py。
    """
    out = {"problems": [], "warnings": [], "fields": {}, "unreviewed": False, "version": None}
    try:
        meta = library.read_meta(pid) or {}
    except ValueError:
        meta = {}
    vqc = meta.get("video_qc") if isinstance(meta.get("video_qc"), dict) else None
    rev = meta.get("video_review") if isinstance(meta.get("video_review"), dict) else None
    valid = review_valid(meta)
    out["fields"] = {"video_qc_pass": vqc.get("pass") if vqc else None,
                     "video_qc_mean": vqc.get("qc_mean") if vqc else None,
                     "video_review": {**rev, "valid": valid is not None} if rev else None}
    if meta.get("qc") == "reject":
        out["problems"].append(f"{label} 选定的那一对已被质检剔除（qc=reject）：在 ③ 换选一张")
        return out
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


def n_rated_trials(items: list) -> int:
    """需要自评的试次数（rating=none 的刺激不算）。"""
    return sum(1 for s in items if (s.get("rating") or "full") != "none")


def playlist(p: dict, seed: int) -> list:
    """按 order 生成本次会话的试次顺序。"""
    items = resolve(p, seed)["items"]
    if p["order"] == "fixed":
        return items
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


def estimate_s(p: dict, n: int, items: list | None = None) -> float:
    """整场名义时长（按每个刺激的试次模板估；没给 items 时按 n 个图片线试次、自评 15 秒估）。
    不算重看、长恢复、加载等待；更现实的范围见 estimate_range。"""
    if items is not None:
        trials = sum(trialtypes.estimate_s(s, p) for s in items)
    else:
        trials = n * (p["fixation_s"] + p["stimulus_s"] + 15 + p["recovery_s"])
    posed = int(p.get("posed_reps", 0)) * 7 * (p.get("posed_hold_s", 0) + p.get("posed_relax_s", 0))
    breaks = _n_breaks(n, p.get("break_every")) * (float(p.get("break_s") or 0)
                                                    + float(p.get("rest_after_break_s") or 0))
    return p["rest_s"] + posed + trials + breaks


# ── 时长范围（estimate_range）的经验参数 ──
# 加载 = 进入刺激阶段到头显确认首帧（视频要 prepare）；upper 取 ×2
LOAD_S = {"video": 1.5, "image": 0.5}
LOAD_OTHER_S = 1.0
# 自评唤醒度 ≥ long_recovery_arousal 的概率（→ 恢复期延长到 recovery_long_s）：高唤醒条件常见
LONG_P = {"expected": {"HVHA": 0.5, "LVHA": 0.5}, "upper": {"HVHA": 1.0, "LVHA": 1.0}}
LONG_P_OTHER = {"expected": 0.1, "upper": 0.3}
REQUEUE_P = {"expected": 0.10, "upper": 0.25}        # requeue_bad 时，每个试次被重排再看一遍的概率
POSED_RETRY_P = {"expected": 0.1, "upper": 1.0}      # 每段表演被补做的概率（每轮每类最多一次）
FLUSH_S = 2.0                                        # 收尾：最后一批 FEA 到齐再算覆盖率
FATIGUE_S = 1200.0                                   # 预计超过 20 分钟且没有中途休息 → warnings


def estimate_range(p: dict, items: list) -> dict:
    """整场时长的三档估计 → {nominal_s, expected_s, upper_s, parts{...}, parts_upper{...}}（接口约定 C5）。

    nominal_s = estimate_s（名义值，评分按 trialtypes.RATING_EST_S）。expected / upper 在名义值上加：
      rating_extra_s   评分按 RATING_EXPECTED_S / RATING_UPPER_S（完整 SAM 20 / 30 s，快评 5 / 8 s）与名义值之差
      long_recovery_s  高唤醒延长恢复：概率 LONG_P（HVHA / LVHA 0.5 / 1.0，其他 0.1 / 0.3）× (recovery_long_s − recovery_s)
      requeue_s        requeue_bad 时每个试次以 REQUEUE_P（0.10 / 0.25）的概率重看一遍
      load_s           头显加载 / 准备：LOAD_S（视频 1.5、图片 0.5、其他 1.0 s；upper ×2）+ 收尾 2 s
      posed_retry_s    表演补做：POSED_RETRY_P（0.1 / 1.0）× 每段时长
      breaks_s / rest_after_break_s   按重排后的试次数算休息次数
    默认 20 个场景的视频线流程：名义 ≈ 1358 s，expected ≈ 1740 s，upper ≈ 2440 s。
    不含戴头显、预缓存、问卷等准备时间（约 15–20 分钟）。p 可以是流程（protocol.json）或本场 settings。
    """
    q = {**DEFAULTS, **(p or {})}
    n = len(items)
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
            trials += pl["fixation_s"] + pl["stimulus_s"] + r_nom + pl["recovery_s"]
            rating_extra += r_case - r_nom
            load += ld
            if thr and pl["rating"] != "none":
                prob = LONG_P[case].get(s.get("condition") or "", LONG_P_OTHER[case])
                long_rec += prob * max(0.0, rec_long - pl["recovery_s"])
            unit_sum += pl["fixation_s"] + pl["stimulus_s"] + r_case + pl["recovery_s"] + ld
        n_case = n + (int(round(n * REQUEUE_P[case])) if requeue else 0)
        nb = _n_breaks(n_case, q.get("break_every"))
        parts = {
            "rest_s": float(q.get("rest_s") or 0),
            "posed_s": posed_n * posed_unit,
            "posed_retry_s": posed_n * POSED_RETRY_P[case] * posed_unit,
            "trials_s": trials,
            "rating_extra_s": rating_extra,
            "long_recovery_s": long_rec,
            "requeue_s": REQUEUE_P[case] * unit_sum if requeue else 0.0,
            "load_s": load + (FLUSH_S if n else 0.0),
            "breaks_s": nb * float(q.get("break_s") or 0),
            "rest_after_break_s": nb * float(q.get("rest_after_break_s") or 0),
        }
        out[f"{case}_s"] = round(sum(parts.values()), 1)
        out["parts" if case == "expected" else "parts_upper"] = {k: round(v, 1) for k, v in parts.items()}
    return out
