"""后台批量生成：按预设场景出候选。每个候选 = 一张全景（图片线），可选再由它生成视频（视频线）。

为什么放后端而不是浏览器：一批几十张、每张几分钟，浏览器标签页一关或电脑睡眠就断了；
后端线程不依赖网页开着。网页只负责发起、看进度、停止。

两种模式，共用同一个生成线程与状态（/api/stimlib/generate/status）：
  mode="pair"（默认）  生成顺序按场景交错（场景1#1, 场景2#1, …, 场景1#2, …），中途停止时每个场景都已有候选。
                      默认只出图（以图片刺激为主）；勾选视频后同一张全景再做 image-to-video，两条线成对。
  mode="video"        给**已有的对**用它的 pano.png 生成 / 重新生成视频，不出新全景：
                      {"pair_ids": [...]} 或 {"selected": true, "scene_ids": [...]}（各场景的选定图；
                      scene_ids 为空 = 全部场景，没选定图的场景跳过）。qc="reject" 的对跳过。
                      成功后 video.mp4 重写，still/thumb 换成处理后视频同一条链的第 0 帧（两条线保持匹配），
                      旧视频只在新视频完整写好后才被替换（先写临时文件再 replace）。

冻结的刺激集（规格 J）：当前 protocol.stimulus_release 里的对不能再生成 / 替换文件：mode=video 开始时
有这样的对 → RuntimeError「刺激集已冻结」（app.py 转 409）；开始之后才冻结的，轮到它时跳过、替换文件前再查一次。
mode=pair 只出新的对（新 pair_id），不受影响。

视频线管线（两种模式相同，2026-11-23 实验裁定，细节见 videoproc.py）：
  wrap_pad → Wan2.2 I2V（同一张上传图，最多 1+qc_retries 次，严格一个接一个）→ unwrap →
  结构漂移质检（不过就换种子 seed + a*100003 重生成，留最好的一次）→ 静态区锁定 →
  最佳切点 + 光流对齐过渡循环 → 编码整数个周期。

审查 2026-11-26（mode=video 替换已有对的文件）：
  - 提示词：画面描述用生成这张全景时记下的，动态描述用场景**现在**的 motion（_video_prompt）。以前整句沿用 meta 里
    的旧视频提示词，场景里改了 motion 再「重新生成视频」不起作用（S03 2026-11-25 那次重生成仍是「风扇转动」）。
  - 存档：替换前把旧的 video / still / thumb / pano + meta.json 存到 lib/<pair>/superseded/<时间>_<旧sha>/
    （同盘硬链接，不行就复制），meta.history 记一条；以前的会话按 stimulus.csv 的 sha 还能找回当时的文件。
  - 预写日志：换文件之前先在 meta 写 replacing（新 sha + 要写的字段）并置 matched=false，全部换完再一次写回；
    进程在中途退出时下次 status() / start() 按磁盘文件的实际 md5 收尾（recover_interrupted）。以前视频换了、
    meta 没写就退出 → meta.sha.video 仍是旧值，旧的人工复核（sha 相同）对一个没人看过的新视频「有效」。
  - 实验运行中（含收尾）不替换：等这一场结束再换（停止按钮可中断）。开始前检查的 generator 项可以被强制越过。
  - 停止打断了重试、手里最好的一次又没过门槛时，不再拿它替换现有文件。
"""
import json
import logging
import os
import random
import re
import shutil
import threading
import time

from . import comfy, conditions, library, postprocess, scenes, stablib, videoproc, workflows

logger = logging.getLogger(__name__)

DEFAULTS = {
    "scene_ids": [],            # 空 = 全部场景
    "per_scene": 3,
    "seed": -1,                 # -1 = 随机起点；之后每个候选 +1，全部写进 meta 可复现
    "pano": {"width": 2048, "steps": 20, "cfg": 3.5},
    "video": {"enabled": False, "gen_width": 1280, "gen_height": 640, "pad": 160,
              "frames": 121, "fps": 24, "steps": 20, "cfg": 5.0, "shift": 8.0,
              # 循环：最佳切点 + k 帧光流对齐的保方差过渡（"crossfade" = 旧的 crossfade_loop(12)，仅作兜底）
              "loop_mode": "best_cut_flow_vp", "loop_k": 16, "loop_min_period": 72, "loop_d_width": 64,
              "loop_ease": True,
              "stabilise": True,            # 静态区锁定（stablib.stabilise 默认参数）
              "qc_drift_mean_max": 3.0,     # 结构漂移门槛（px @512 宽）；超过就换种子重生成
              "qc_retries": 2,              # 最多重生成次数（总共 1+qc_retries 次 GPU 生成）
              "whole_periods": True},       # 文件写整数个循环周期（播放器自己循环文件时也无跳变）
    "output": {"width": 2048, "duration_s": 30, "crf": 20},
}

MODES = ("pair", "video")
QC_SEED_STRIDE = 100003         # 第 a 次重试的种子 = seed + a*100003（可复现，不撞下一个候选的 seed+1）
REPLACE_WAIT_VIDEO_S = 180.0    # 旧 video.mp4 被占用（头显 WAN 预取 35 MB / 网页播放器）时最多等多久再替换
REPLACE_WAIT_IMAGE_S = 60.0
# 审查 2026-11-26：可测（可信像素够多）的采样帧比例低于此值时漂移量不出来，不算通过（要人看）
QC_MIN_MEASURED = 0.5
SUPERSEDED_DIR = "superseded"   # 替换前的旧版本：lib/<pair>/superseded/<时间>_<旧sha前8位>/
JOURNAL_KEY = "replacing"       # meta 里的预写日志（替换进行中 / 中途退出）
SESSION_WAIT_POLL_S = 2.0
# 自动前缀（每次重新生成时先全部去掉再按本次结果加）："auto: structure drift …"、"auto: loop ghost …"
_AUTO_NOTE = re.compile(r"^auto: (?:structure drift|loop ghost|replace interrupted)[^|]*(?:\|\s*)?")
_RECOVER_LOCK = threading.Lock()
_recovered = False

_LOCK = threading.Lock()
_stop = threading.Event()
_thread = None
_state = {"running": False, "mode": "pair", "total": 0, "done": 0, "failed": 0, "current": None,
          "log": [], "started_ms": 0, "finished_ms": 0, "avg_pair_s": None, "eta_s": None,
          "params": None, "error": ""}


def _log(msg: str) -> None:
    logger.info("[stimlib-gen] %s", msg)
    with _LOCK:
        _state["log"].append({"ts": int(time.time() * 1000), "msg": msg})
        del _state["log"][:-80]


def _set(**kw) -> None:
    with _LOCK:
        _state.update(kw)


def status() -> dict:
    if not _recovered:              # 审查 2026-11-26：本进程第一次被问状态时（流程检查 / 开始前检查都会问）收尾上次中断的替换
        recover_interrupted()
    with _LOCK:
        s = dict(_state)
        s["log"] = list(_state["log"])
        s["current"] = dict(_state["current"]) if _state["current"] else None
    return s


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _clamp(lo, hi, x):
    """常数在前：x 为 NaN 时 min/max 都保留常数，NaN 不会漏进参数。"""
    return max(lo, min(hi, x))


def _merge_params(params: dict) -> dict:
    """DEFAULTS + 覆盖项 + 夹取（不含场景检查）。只接受 DEFAULTS 里有的键；空串 / null 视为「用默认」。

    类型不对（该是对象的给了数字、该是列表的给了字符串、数字字段给了列表）一律 ValueError（→ HTTP 400）。
    所有尺寸 / 帧数 / 步数都有上限：生成线程和实验服务在同一个后端进程里，参数过大会 GPU OOM
    或吃掉几 GB 内存（编码缓存 = 周期帧数 × 输出宽 × 宽/2 × 3 字节）。"""
    if not isinstance(params, dict):
        raise ValueError("请求体必须是 JSON 对象")
    try:
        return _merge_params_inner(params)
    except (TypeError, OverflowError) as e:
        raise ValueError(f"参数格式不对：{e}") from e


def _merge_params_inner(params: dict) -> dict:
    p = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    for k, v in params.items():
        if k not in p or v is None or v == "":
            continue
        if isinstance(p[k], dict):
            if not isinstance(v, dict):
                raise ValueError(f"{k} 必须是对象")
            p[k].update({kk: vv for kk, vv in v.items() if kk in p[k] and vv is not None and vv != ""})
        else:
            p[k] = v
    if not isinstance(p["scene_ids"], list):
        raise ValueError("scene_ids 必须是列表")
    v, o, pp = p["video"], p["output"], p["pano"]
    # Wan 的宽高步长 32、帧数须为 4k+1；输出宽须为 16 的倍数（H.264 宏块）且高 = 宽/2
    v["enabled"] = _as_bool(v["enabled"])
    v["gen_width"] = _clamp(256, 1920, int(v["gen_width"])) // 32 * 32
    v["gen_height"] = _clamp(128, 1088, int(v["gen_height"])) // 32 * 32
    # 补边不超过宽的一半（wrap_pad 取最左 pad 列；pad > 宽时 unwrap 形状对不上）
    v["pad"] = _clamp(0, v["gen_width"] // 2, int(v["pad"])) // 32 * 32
    v["frames"] = (_clamp(17, 241, int(v["frames"])) - 1) // 4 * 4 + 1
    v["fps"] = _clamp(1, 60, int(v["fps"]))
    v["steps"] = _clamp(1, 100, int(v["steps"]))
    v["cfg"] = _clamp(1.0, 20.0, float(v["cfg"]))
    v["shift"] = _clamp(0.5, 20.0, float(v["shift"]))
    if v["loop_mode"] not in videoproc.LOOP_MODES:
        raise ValueError(f"loop_mode 只能是 {' / '.join(videoproc.LOOP_MODES)}")
    v["loop_k"] = _clamp(8, 24, int(v["loop_k"]))
    # 片段帧数放不下 min_period + k + 2 时这里取 48，生成后自动退回 crossfade
    v["loop_min_period"] = max(48, min(int(v["loop_min_period"]), v["frames"] - v["loop_k"] - 2))
    v["loop_d_width"] = _clamp(32, 256, int(v["loop_d_width"])) // 2 * 2
    v["loop_ease"] = _as_bool(v["loop_ease"])
    v["stabilise"] = _as_bool(v["stabilise"])
    v["whole_periods"] = _as_bool(v["whole_periods"])
    v["qc_retries"] = _clamp(0, 3, int(v["qc_retries"]))
    v["qc_drift_mean_max"] = _clamp(0.5, 20.0, float(v["qc_drift_mean_max"]))
    o["width"] = _clamp(512, 4096, int(o["width"])) // 32 * 32
    o["duration_s"] = _clamp(2.0, 180.0, float(o["duration_s"]))
    o["crf"] = _clamp(0, 51, int(o["crf"]))
    pp["width"] = _clamp(512, 4096, int(pp["width"])) // 32 * 32
    pp["steps"] = _clamp(1, 100, int(pp["steps"]))
    pp["cfg"] = _clamp(0.0, 20.0, float(pp["cfg"]))
    p["seed"] = _clamp(-1, 2 ** 62, int(p["seed"]))     # 负数 = 随机（与原来一样）
    return p


def _merge(params: dict) -> dict:
    """mode="pair" 的参数。"""
    p = _merge_params(params)
    known = [s["id"] for s in scenes.list_scenes()]
    p["scene_ids"] = [s for s in (p["scene_ids"] or known) if s in known]
    if not p["scene_ids"]:
        raise ValueError("至少选择一个场景")
    try:
        p["per_scene"] = _clamp(1, 20, int(p["per_scene"]))
    except (TypeError, OverflowError) as e:
        raise ValueError(f"per_scene 格式不对：{e}") from e
    p["mode"] = "pair"
    return p


def frozen_release() -> tuple:
    """(当前 protocol.stimulus_release, 其中的 pair_id 集合)；没设 / 读不出为 ("", set())。懒加载 protocol。"""
    try:
        from . import protocol
        rel = str(protocol.get().get("stimulus_release") or "")
    except Exception:                       # noqa: BLE001 —— 读流程失败不挡生成（只是冻结检查）
        logger.exception("读 protocol.stimulus_release 失败")
        return "", set()
    return rel, library.release_pairs(rel)


def _frozen_msg(rel: str, pids: list) -> str:
    return (f"刺激集已冻结（{rel}）：{'、'.join(pids[:5])}{'…' if len(pids) > 5 else ''} 属于冻结的刺激集，"
            "不能重新生成 / 替换文件（要改请先在 ④ 清空 stimulus_release，或冻结一个新版本）")


def _check_frozen(pair_id: str) -> None:
    """替换文件前再查一次（生成期间才冻结的情况）：属于冻结刺激集 → RuntimeError。"""
    rel, pids = frozen_release()
    if pair_id in pids:
        raise RuntimeError(_frozen_msg(rel, [pair_id]))


def _check_pair(pair_id) -> str:
    """能否给这一对生成视频：返回空串 = 可以，否则是跳过原因。"""
    try:
        meta = library.read_meta(str(pair_id))
    except ValueError:
        return f"{pair_id}：非法 pair_id，跳过"
    if not meta:
        return f"{pair_id}：不存在，跳过"
    if meta.get("qc") == "reject":
        return f"{pair_id}：已被质检剔除（qc=reject），跳过"
    pano = library.pair_dir(str(pair_id)) / ((meta.get("files") or {}).get("pano") or "pano.png")
    if not pano.exists():
        return f"{pair_id}：没有全景原图 pano.png，跳过"
    return ""


def _merge_video(params: dict) -> tuple:
    """mode="video" 的参数 → (p, 跳过说明列表)。p["pair_ids"] 是要处理的对（已去重、已过滤）。"""
    p = _merge_params(params)
    p["mode"] = "video"
    p["video"]["enabled"] = True
    p["per_scene"] = 0
    selected = _as_bool(params.get("selected", False))
    raw_ids = params.get("pair_ids") or []
    if not isinstance(raw_ids, list):
        raise ValueError("pair_ids 必须是列表")
    cand, skipped = [], []
    if selected:
        sc = scenes.list_scenes()
        by_id = {s["id"]: s for s in sc}
        want = [str(s) for s in p["scene_ids"]]        # _merge_params 已检查是列表
        for sid in want:
            if sid not in by_id:
                skipped.append(f"场景 {sid} 不存在，跳过")
        ids = [s for s in want if s in by_id] if want else [s["id"] for s in sc]
        for sid in ids:
            sp = by_id[sid].get("selected_pair")
            if sp:
                cand.append(sp)
            else:
                skipped.append(f"场景{by_id[sid].get('no', '')}「{by_id[sid].get('name', sid)}」（{sid}）没有选定图，跳过")
        p["scene_ids"] = ids
    else:
        p["scene_ids"] = []
    cand += [str(x) for x in raw_ids]
    plan = []
    for pid in cand:
        if pid in plan:
            continue
        why = _check_pair(pid)
        if why:
            skipped.append(why)
        else:
            plan.append(pid)
    if not plan:
        raise ValueError("没有可生成视频的对" + ("：" + "；".join(skipped[:5]) if skipped else ""))
    p["selected"] = selected
    p["pair_ids"] = plan
    return p, skipped


def start(params: dict) -> dict:
    global _thread
    params = params or {}
    if not isinstance(params, dict):
        raise ValueError("请求体必须是 JSON 对象")
    mode = str(params.get("mode") or "pair")
    if mode not in MODES:
        raise ValueError(f"mode 只能是 {' / '.join(MODES)}")
    recover_interrupted()           # 审查 2026-11-26：先收尾上次进程中断的替换（只在本进程第一次时真正扫描）
    skipped = []
    if mode == "video":
        p, skipped = _merge_video(params)
        total = len(p["pair_ids"])
        rel, frozen = frozen_release()
        hit = [pid for pid in p["pair_ids"] if pid in frozen]
        if hit:
            raise RuntimeError(_frozen_msg(rel, hit))
    else:
        p = _merge(params)
        total = len(p["scene_ids"]) * p["per_scene"]
    with _LOCK:
        if _state["running"]:
            raise RuntimeError("已有生成任务在运行")
    if not comfy.online():
        raise RuntimeError("ComfyUI 未连接（检查 start_comfyUI.bat 是否已启动）")
    missing = comfy.missing_models(workflows.pano_required()) if mode == "pair" else []
    if p["video"]["enabled"]:
        missing += comfy.missing_models(workflows.video_required())
    if missing:
        raise RuntimeError("ComfyUI 缺少模型文件：" + ", ".join(sorted(set(missing))))

    with _LOCK:
        if _state["running"]:
            raise RuntimeError("已有生成任务在运行")
        _stop.clear()
        _state.update(running=True, mode=mode, total=total, done=0, failed=0, current=None, log=[], error="",
                      started_ms=int(time.time() * 1000), finished_ms=0, avg_pair_s=None, eta_s=None, params=p)
    for msg in skipped:
        _log(msg)
    _thread = threading.Thread(target=_run_video if mode == "video" else _run, args=(p,),
                               name="stimlib-gen", daemon=True)
    _thread.start()
    return status()


def stop() -> dict:
    """只置停止标志。正在等的那个 ComfyUI 任务由 comfy.wait 在下一次轮询（≤2 s）时定向取消
    （comfy.cancel：排队中就删掉、正在跑才中断它自己）；不调全局 /interrupt——那会打断 ComfyUI 上
    正在跑的任何任务（别的客户端的也算），而且 CPU 后处理阶段根本没有自己的任务可中断。"""
    _stop.set()
    _log("收到停止请求：取消本任务正在排队 / 运行的 ComfyUI 任务（不影响别人的），然后退出")
    return status()


def _attempt(pair_id: str, work) -> bool:
    """跑一对，记 done / failed。work() 返回完成日志。返回 False = 已取消（整批停止）。"""
    try:
        msg = work()
        with _LOCK:
            _state["done"] += 1
        _log(msg)
    except comfy.ComfyError as e:
        if _stop.is_set():
            _log(f"{pair_id} 已取消")
            return False
        with _LOCK:
            _state["failed"] += 1
        _log(f"失败 {pair_id}：{e}")
    except Exception as e:      # noqa: BLE001 —— 单对失败不应中断整批
        logger.exception("stimlib pair failed")
        with _LOCK:
            _state["failed"] += 1
        _log(f"失败 {pair_id}：{type(e).__name__}: {e}")
    return True


def _run(p: dict) -> None:
    base_seed = p["seed"] if int(p["seed"]) >= 0 else random.randint(0, 2 ** 31 - 1)
    plan = [sid for _ in range(p["per_scene"]) for sid in p["scene_ids"]]
    durations = []
    try:
        for n, sid in enumerate(plan):
            if _stop.is_set():
                break
            scene = scenes.get(sid)
            if not scene:
                _log(f"场景 {sid} 已被删除，跳过")
                continue
            seed = base_seed + n
            pair_id = library.new_pair_id(sid, n)
            t0 = time.time()
            _set(current={"pair_id": pair_id, "scene_id": sid, "condition": scene["condition"],
                          "scene": scene["name"], "step": "pano", "index": n + 1, "started_ms": int(t0 * 1000)})

            def work(pair_id=pair_id, scene=scene, seed=seed, t0=t0):
                _make_pair(pair_id, scene, seed, p)
                return f"完成 {pair_id}（{scene['name']}，{time.time() - t0:.0f}s）"
            if not _attempt(pair_id, work):
                break
            durations.append(time.time() - t0)
            avg = sum(durations) / len(durations)
            _set(avg_pair_s=round(avg, 1), eta_s=round(avg * (len(plan) - n - 1)))
    finally:
        _set(running=False, current=None, finished_ms=int(time.time() * 1000), eta_s=0)
        _log("任务结束" + ("（已停止）" if _stop.is_set() else ""))


def _run_video(p: dict) -> None:
    base_seed = p["seed"] if int(p["seed"]) >= 0 else random.randint(0, 2 ** 31 - 1)
    plan = list(p["pair_ids"])
    n_att = p["video"]["qc_retries"] + 1
    durations = []
    try:
        for n, pair_id in enumerate(plan):
            if _stop.is_set():
                break
            why = _check_pair(pair_id)          # 开始后到轮到它之间可能被剔除 / 删除 / 冻结
            if not why:
                rel, frozen = frozen_release()
                if pair_id in frozen:
                    why = f"{pair_id}：属于冻结的刺激集 {rel}，跳过"
            if why:
                _log(why)
                with _LOCK:
                    _state["total"] = max(0, _state["total"] - 1)
                continue
            meta = library.read_meta(pair_id) or {}
            seed = base_seed + n
            t0 = time.time()
            _set(current={"pair_id": pair_id, "scene_id": meta.get("scene_id", ""),
                          "condition": meta.get("condition", ""), "scene": meta.get("scene", ""),
                          "step": "video", "index": n + 1, "started_ms": int(t0 * 1000),
                          "attempt": 0, "attempts_max": n_att})

            def work(pair_id=pair_id, seed=seed, t0=t0):
                q = _make_video(pair_id, seed, p)
                tail = "" if q["pass"] else f"，结构漂移 {q['qc_mean']:.1f} px 未过门槛，已标注"
                return f"完成 {pair_id} 视频（{time.time() - t0:.0f}s，{len(q['attempts'])} 次生成{tail}）"
            if not _attempt(pair_id, work):
                break
            durations.append(time.time() - t0)
            avg = sum(durations) / len(durations)
            _set(avg_pair_s=round(avg, 1), eta_s=round(avg * (len(plan) - n - 1)))
    finally:
        _set(running=False, current=None, finished_ms=int(time.time() * 1000), eta_s=0)
        _log("任务结束" + ("（已停止）" if _stop.is_set() else ""))


def _cur(**kw) -> None:
    with _LOCK:
        if _state["current"]:
            _state["current"].update(kw)


def _step(name: str) -> None:
    _cur(step=name)


def _gpu_seconds(prompt_id: str):
    """ComfyUI history 里 execution_start → execution_success 的时长（不含排队）；取不到为 None。"""
    try:
        h = comfy._get_json(f"/history/{prompt_id}")[prompt_id]
        ts = {m[0]: m[1].get("timestamp") for m in h["status"]["messages"]}
        return round((ts["execution_success"] - ts["execution_start"]) / 1000.0, 1)
    except Exception:           # noqa: BLE001 —— 只是统计信息
        return None


def _strip_auto(note: str) -> str:
    """去掉开头所有自动前缀段（以前只去掉第一段 structure drift）。"""
    rest = note or ""
    while True:
        new = _AUTO_NOTE.sub("", rest, count=1)
        if new == rest:
            return rest.strip()
        rest = new


def _qc_note(note: str, vqc: dict, vloop: dict | None = None) -> str:
    """质检备注：去掉上一次自动加的前缀；本次没过门槛就加 "auto: structure drift X px > 阈值"。

    审查 2026-11-26：可测采样帧太少（量不出）写 "auto: structure drift unmeasurable …"；循环过渡有可见双影
    （video_loop.ghost_flag）另加 "auto: loop ghost X px"——以前这个标记只躺在 meta 里，网页卡片上看不到。"""
    rest = _strip_auto(note)
    auto = []
    if not vqc["pass"]:
        mf, mmin = vqc.get("measured_frac"), vqc.get("min_measured")
        if mf is not None and mmin is not None and mf < mmin:
            auto.append(f"auto: structure drift unmeasurable (measured {mf:.0%} of samples < {mmin:.0%})")
        else:
            auto.append(f"auto: structure drift {vqc['qc_mean']:.1f} px > {vqc['threshold']:g}")
    if vloop and vloop.get("ghost_flag"):
        auto.append(f"auto: loop ghost {float(vloop.get('ghost_px_mid') or 0):.1f} px")
    return " | ".join(auto + ([rest] if rest else []))[:200]


def _render_video(pair_id: str, d, pano, video_pos: str, seed: int, vp: dict, op: dict) -> dict:
    """全景 → 视频线：GPU 生成（质检不过换种子重试）→ CPU 后处理 → 编码到 d/video.new.mp4。

    返回 {"tmp", "still", "sha_video", "features", "info"}；调用方负责把 tmp 换成 video.mp4。"""
    W, H, pad = vp["gen_width"], vp["gen_height"], vp["pad"]
    out_w, out_h = op["width"], op["width"] // 2
    thr = float(vp["qc_drift_mean_max"])
    n_att = int(vp["qc_retries"]) + 1
    name = comfy.upload_image(postprocess.encode_png(postprocess.wrap_pad(pano, W, H, pad)),
                              f"stimlib_{pair_id}.png")
    # 审查 2026-11-26：最好的一次按 (量不出, qc_mean) 排：可测的优先，其次漂移小的
    attempts, best, best_frames, best_key = [], None, None, (2, float("inf"))
    for a in range(n_att):
        if a and _stop.is_set():
            _log(f"{pair_id}：收到停止，不再重试，用已有最好的一次")
            break
        vseed = seed + a * QC_SEED_STRIDE
        _cur(step="video", attempt=a + 1, attempts_max=n_att)
        wf = workflows.video_workflow(name, video_pos, conditions.VIDEO_NEGATIVE, vseed, W + pad, H,
                                      vp["frames"], vp["steps"], vp["cfg"], vp["shift"])
        t0 = time.time()
        try:
            pid = comfy.queue(wf)
            outs = comfy.output_images(comfy.wait(pid, timeout_s=3600, should_stop=_stop.is_set))
            if len(outs) < 8:
                raise comfy.ComfyError(f"视频帧数异常：{len(outs)}")
            frames = [postprocess.unwrap(postprocess.decode_png(comfy.fetch(*o)), W, pad) for o in outs]
            qmax, qmean, qinfo = videoproc.qc(frames, return_info=True)
        except Exception as e:      # noqa: BLE001 —— 重试失败（坏帧 / 网络断 / cv2.error …）不能丢掉已有的好结果
            if best is None:
                raise
            frames = None
            if not isinstance(e, comfy.ComfyError):
                logger.exception("stimlib video retry failed")
            why = "已取消" if _stop.is_set() else f"失败（{type(e).__name__}: {e}）"
            _log(f"{pair_id} 视频第 {a + 1} 次生成{why}，用已有最好的一次")
            break
        mfrac = float(qinfo.get("measured_frac", 1.0))
        rec = {"seed": vseed, "qc_max": round(qmax, 3), "qc_mean": round(qmean, 3),
               "measured_frac": round(mfrac, 3),
               "gpu_s": _gpu_seconds(pid), "wall_s": round(time.time() - t0, 1), "frames": len(frames)}
        attempts.append(rec)
        measurable = mfrac >= QC_MIN_MEASURED
        ok = measurable and qmean <= thr
        _log(f"{pair_id} 视频第 {a + 1}/{n_att} 次（seed {vseed}）：结构漂移 {qmean:.2f} px"
             f"（峰值 {qmax:.2f}，门槛 {thr:g}，可测采样帧 {mfrac:.0%}）"
             f"{'通过' if ok else ('未通过' if measurable else '量不出（可测帧太少），不算通过')}")
        key = (0 if measurable else 1, qmean)
        if key < best_key:                  # 平手留先出的那次
            best, best_frames, best_key = rec, frames, key
        frames = None
        if ok:
            break

    _step("encode")
    loop, info, first = videoproc.build_loop(best_frames, vp)
    # 图片线 = 处理链（unwrap → 锁定）之后的第 0 帧，同分辨率、同放大：静态区与视频每一帧逐像素相同，
    # 不会出现视频里从不出现的东西（原始 frame0 里的海鸥 / 火星在锁定参考里已换成时间中值）
    still = postprocess.resize(first, out_w, out_h)
    first = None
    n_gen = len(best_frames)
    best_frames = None
    features = postprocess.video_stats(loop)
    tmp = d / "video.new.mp4"
    try:
        total = postprocess.encode_mp4(loop, tmp, out_w, out_h, vp["fps"], op["duration_s"], op["crf"],
                                       whole_periods=vp["whole_periods"])
        sha = postprocess.file_md5(tmp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    period = len(loop)
    passed = best_key[0] == 0 and best_key[1] <= thr
    info["video_loop"]["repeats"] = total // period if total % period == 0 else round(total / period, 3)
    info["video_qc"] = {"attempts": attempts, "accepted_seed": best["seed"], "qc_mean": best["qc_mean"],
                        "qc_max": best["qc_max"], "pass": passed, "threshold": thr, "max_attempts": n_att,
                        "measured_frac": best["measured_frac"], "min_measured": QC_MIN_MEASURED}
    info["video_info"] = {"gen_frames": n_gen, "loop_frames": period, "period_frames": period,
                          "total_frames": total, "fps": vp["fps"], "duration_s": round(total / vp["fps"], 3),
                          "width": out_w, "height": out_h, "whole_periods": vp["whole_periods"]}
    info["video_params"] = {
        "pipeline": videoproc.PIPELINE, "version": videoproc.VERSION, "created_ms": int(time.time() * 1000),
        "seed": best["seed"], "base_seed": seed, "seed_stride": QC_SEED_STRIDE,
        "prompt": video_pos, "negative": conditions.VIDEO_NEGATIVE, "models": dict(workflows.VIDEO_MODELS),
        "video": {k: v for k, v in vp.items() if k != "enabled"}, "output": dict(op),
        "stabilise": dict(stablib.DEFAULTS) if vp["stabilise"] else None,
        "still_source": "processed_frame0" if vp["stabilise"] else "raw_frame0",
    }
    return {"tmp": tmp, "still": still, "sha_video": sha, "features": features, "info": info}


_VIDEO_META_KEYS = ("video_info", "video_qc", "video_loop", "video_stab", "video_params")


def _video_fields(res: dict, video_pos: str) -> dict:
    """视频线结果里要写进 meta 的字段（可 JSON 序列化：也存进预写日志 meta.replacing.video）。"""
    info = res["info"]
    return {"sha": res["sha_video"], "features": res["features"], "seed": info["video_qc"]["accepted_seed"],
            "prompt": video_pos, **{k: info[k] for k in _VIDEO_META_KEYS}}


def _apply_video_fields(meta: dict, vf: dict) -> None:
    """把视频线字段写进 meta（不含 still / thumb）。meta.qc 不动：那是实验员逐对的判定，剔除会连图片线一起隐藏。"""
    meta.setdefault("files", {})["video"] = "video.mp4"
    meta.setdefault("sha", {})["video"] = vf["sha"]
    meta.setdefault("features", {})["video"] = vf["features"]
    meta.setdefault("seeds", {})["video"] = vf["seed"]
    meta.setdefault("prompts", {}).update(video=vf["prompt"], video_negative=conditions.VIDEO_NEGATIVE)
    meta.setdefault("models", {})["video"] = dict(workflows.VIDEO_MODELS)
    for k in _VIDEO_META_KEYS:
        meta[k] = vf[k]
    meta["qc_note"] = _qc_note(meta.get("qc_note", ""), vf["video_qc"], vf.get("video_loop"))
    meta["matched"] = True


def _apply_video_meta(meta: dict, res: dict, video_pos: str) -> None:
    _apply_video_fields(meta, _video_fields(res, video_pos))


def _pano_desc(meta: dict) -> str:
    """生成这张全景时的画面描述（scenes.prompts 的逆：meta.prompts.pano 去掉 PANO_PREFIX）；没有为空串。"""
    pano = ((meta.get("prompts") or {}).get("pano") or "").strip()
    if pano.startswith(conditions.PANO_PREFIX):
        pano = pano[len(conditions.PANO_PREFIX):].strip()
    return pano


def _video_prompt_src(meta: dict) -> tuple:
    """已有对的视频提示词 → (提示词, 动态描述的来源 "scene" / "meta")。

    画面描述用生成这张全景时记下的（场景提示词之后可能改过，全景内容却没变）；动态描述（motion）用场景**现在**的：
    审查 2026-11-26——以前整句沿用 meta.prompts.video，场景里改了 motion（如 S03 改成「风扇关着不动」防闪烁）
    再「重新生成视频」仍按旧 motion 生成，2026-11-25 那次 S03 重生成用的就是「fan blades spinning」。
    场景已删除时退回 meta 里记下的整句。"""
    pr = meta.get("prompts") or {}
    scene = scenes.get(meta["scene_id"]) if meta.get("scene_id") else None
    desc = _pano_desc(meta)
    if scene:
        base = {"prompt": desc, "motion": scene.get("motion") or ""} if desc else scene
        return scenes.prompts(base)[1], "scene"
    if (pr.get("video") or "").strip():
        return pr["video"].strip(), "meta"
    if desc:
        return scenes.prompts({"prompt": desc, "motion": ""})[1], "meta"
    raise ValueError("该对没有提示词，无法生成视频")


def _video_prompt(meta: dict) -> str:
    return _video_prompt_src(meta)[0]


def _make_pair(pair_id: str, scene: dict, seed: int, p: dict) -> None:
    pp, vp, op = p["pano"], p["video"], p["output"]
    out_w, out_h = op["width"], op["width"] // 2
    d = library.pair_dir(pair_id)
    d.mkdir(parents=True, exist_ok=True)

    pano_pos, video_pos = scenes.prompts(scene)
    meta = {
        "pair_id": pair_id, "created_ms": int(time.time() * 1000), "condition": scene["condition"],
        "scene_id": scene["id"], "scene": scene["name"],
        "prompts": {"pano": pano_pos, "pano_negative": conditions.PANO_NEGATIVE,
                    "video": video_pos, "video_negative": conditions.VIDEO_NEGATIVE},
        "seeds": {"pano": seed, "video": seed},
        "models": {"pano": dict(workflows.PANO_MODELS), "video": dict(workflows.VIDEO_MODELS)},
        "params": p, "files": {}, "sha": {}, "features": {}, "status": "pano",
        "matched": False, "qc": "pending", "qc_note": "",
    }
    library.write_meta(pair_id, meta)

    # ① 全景
    wf = workflows.pano_workflow(pano_pos, conditions.PANO_NEGATIVE, seed,
                                 pp["width"], pp["width"] // 2, pp["steps"], pp["cfg"])
    pid = comfy.queue(wf)
    outs = comfy.output_images(comfy.wait(pid, timeout_s=900, should_stop=_stop.is_set))
    if not outs:
        raise comfy.ComfyError("全景没有输出")
    pano = postprocess.decode_png(comfy.fetch(*outs[0]))
    (d / "pano.png").write_bytes(postprocess.encode_png(pano))
    meta["files"]["pano"] = "pano.png"

    still = None
    if vp["enabled"]:
        # ② 视频：补边 → I2V（质检重试）→ 去补边 → 静态区锁定 → 最佳切点光流循环 → 放大编码
        _step("video")
        res = _render_video(pair_id, d, pano, video_pos, seed, vp, op)
        res["info"]["video_params"]["motion_source"] = "scene"
        postprocess.replace_file(res["tmp"], d / "video.mp4")
        _apply_video_meta(meta, res, video_pos)
        # 图片线 = 同一处理链的第 0 帧（与视频同分辨率、同放大、同接缝处理）
        still = res["still"]
    if still is None:
        still = postprocess.resize(pano, out_w, out_h)

    _step("finalize")
    postprocess.save_jpg(still, d / "still.jpg")
    postprocess.save_jpg(postprocess.resize(still, 512, 256), d / "thumb.jpg", quality=85)
    meta["files"]["still"] = "still.jpg"
    meta["files"]["thumb"] = "thumb.jpg"
    meta["sha"]["still"] = postprocess.file_md5(d / "still.jpg")
    meta["features"]["image"] = postprocess.still_stats(still)
    meta["status"] = "ok" if meta["files"].get("video") else "image_only"
    # 审查 2026-11-26：重读再写（与 _make_video 同一把锁）。生成的几分钟里这个新候选已出现在 ③ 里，实验员可能
    # 已改过 qc / 备注；以前直接写内存里的 meta 会覆盖掉，被删除了还会由 write_meta 重建出一个僵尸对。
    with library._LOCK:
        cur = library.read_meta(pair_id)
        if cur is None:
            raise ValueError("生成期间该对已被删除，结果丢弃")
        meta["qc"] = cur.get("qc", meta["qc"])
        # 审查 2026-11-26：生成期间场景改了条件 / 名称，scenes._sync_pairs 已同步进磁盘上的 meta（condition /
        # scene / condition_history）；以前这里只抄回 qc，内存里生成开始时的旧值会把同步结果覆盖回去。
        for k in ("condition", "scene", "scene_id", "condition_history"):
            if k in cur:
                meta[k] = cur[k]
        note = str(cur.get("qc_note") or "")
        meta["qc_note"] = (_qc_note(note, meta["video_qc"], meta.get("video_loop"))
                           if isinstance(meta.get("video_qc"), dict) else note[:200])
        library.write_meta(pair_id, meta)


# ── mode=video：替换已有对的文件（预写日志 + 存档旧版本）────────────────────
def _wait_no_session(pair_id: str) -> None:
    """实验运行中（含收尾）不替换刺激文件：等这一场结束（审查 2026-11-26）。停止按钮可中断（→ ComfyError 已取消）。
    开始前检查的 generator 项是 error 级但可以强制越过，所以生成线程自己也要守住。"""
    from . import playback              # 懒加载（playback 懒加载本模块）
    told = False
    while playback.sequence_running():
        if _stop.is_set():
            raise comfy.ComfyError("已取消")
        if not told:
            told = True
            _cur(step="wait_session")
            _log(f"{pair_id}：实验正在运行，新视频已生成好，等本场结束后再替换文件（点停止则放弃这一对）")
        time.sleep(SESSION_WAIT_POLL_S)


def _link_or_copy(src, dst) -> None:
    """同盘硬链接（瞬间、不占空间；之后 os.replace 只换掉原名字，存档的那份数据还在），不行就复制。"""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _archive_current(pair_id: str, d, meta: dict) -> dict | None:
    """替换前把这一对当前的刺激文件 + meta.json 存到 lib/<pair>/superseded/<时间>_<旧sha前8位>/，返回 meta.history 的一条。
    没有可存的文件（还没有 still / video）返回 None。审查 2026-11-26：以前直接覆盖，用过这一对的会话按 stimulus.csv
    的 sha 再也找不到当时看的文件（S03 那次是手工备份到 Stimulus/_superseded 的）。"""
    files = meta.get("files") or {}
    sha = dict(meta.get("sha") or {})
    names = []
    for key, default in (("video", ""), ("still", "still.jpg"), ("thumb", "thumb.jpg"), ("pano", "pano.png")):
        name = files.get(key) or default
        if name and (d / name).is_file():
            names.append(name)
    if not any(n for n in names if n not in ("thumb.jpg", "pano.png")):
        return None
    tag = time.strftime("%Y%m%d_%H%M%S") + "_" + ((sha.get("video") or sha.get("still") or "nosha")[:8])
    dst = d / SUPERSEDED_DIR / tag
    n = 2
    while dst.exists():
        dst = d / SUPERSEDED_DIR / f"{tag}_{n}"
        n += 1
    dst.mkdir(parents=True)
    for name in names:
        _link_or_copy(d / name, dst / name)
    (dst / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ts_ms": int(time.time() * 1000), "reason": "regenerate_video",
            "dir": f"{SUPERSEDED_DIR}/{dst.name}", "sha": sha, "files": names,
            "video_created_ms": (meta.get("video_params") or {}).get("created_ms")}


def _begin_replace(pair_id: str, d, vf: dict, image: dict) -> None:
    """换文件之前（library._LOCK 下重读）：存档旧版本、写预写日志 meta.replacing、matched=false。"""
    with library._LOCK:
        meta = library.read_meta(pair_id)
        if meta is None:
            raise ValueError("生成期间该对已被删除，结果丢弃")
        if meta.get(JOURNAL_KEY):           # 上次中断的日志还在（理论上 recover_interrupted 已处理）：先按磁盘收尾
            _recover_meta(pair_id, d, meta, clean_tmp=False)    # *.new.* 此刻是本次的新文件，不能删
        hist = _archive_current(pair_id, d, meta)
        if hist:
            meta.setdefault("history", []).append(hist)
        meta[JOURNAL_KEY] = {"ts_ms": int(time.time() * 1000), "pid": os.getpid(),
                             "sha": {"video": vf["sha"], "still": image["sha"]},
                             "prev": {"matched": meta.get("matched"), "status": meta.get("status")},
                             "video": vf, "image": image}
        meta["matched"] = False
        library.write_meta(pair_id, meta)


def _settle(meta: dict, video_new: bool, still_new: bool) -> None:
    """按实际换上的文件收尾预写日志：换上的那条线写新字段，没换上的保持原样；两条都换上才 matched=true。"""
    j = meta.pop(JOURNAL_KEY, None) or {}
    prev = j.get("prev") or {}
    if video_new and j.get("video"):
        _apply_video_fields(meta, j["video"])
        meta["status"] = "ok"
    if still_new and j.get("image"):
        meta.setdefault("files", {}).update(still="still.jpg", thumb="thumb.jpg")
        meta.setdefault("sha", {})["still"] = j["image"]["sha"]
        meta.setdefault("features", {})["image"] = j["image"]["features"]
    if video_new and still_new:
        meta["matched"] = True
    elif video_new or still_new:            # 视频与静帧不再是同一次处理的结果：protocol / 冻结都会挡住视频线
        meta["matched"] = False
    else:                                   # 一个文件都没换：回到替换前
        meta["matched"] = prev.get("matched", meta.get("matched", False))
        if prev.get("status"):
            meta["status"] = prev["status"]


def _finish_replace(pair_id: str, video_new: bool, still_new: bool) -> dict:
    with library._LOCK:                     # 重读：生成的几分钟里实验员可能改过 qc / 备注 / 复核
        meta = library.read_meta(pair_id)
        if meta is None:        # 换文件之后被删了：不能用内存里的旧 meta 写回去（write_meta 会重建目录 → 僵尸对）
            raise ValueError("生成期间该对已被删除，结果丢弃")
        _settle(meta, video_new, still_new)
        library.write_meta(pair_id, meta)
    return meta


def _md5_or_empty(path) -> str:
    try:
        return postprocess.file_md5(path)
    except OSError:
        return ""


def _recover_meta(pair_id: str, d, meta: dict, clean_tmp: bool = True) -> str:
    """meta 里有上次中断留下的预写日志：按磁盘上 video.mp4 / still.jpg 的实际 md5 判定换没换上，收尾（不写盘）。
    clean_tmp：顺手删掉上次留下的 *.new.* 临时文件。"""
    j = meta.get(JOURNAL_KEY) or {}
    sha = j.get("sha") or {}
    v_new = bool(sha.get("video")) and _md5_or_empty(d / "video.mp4") == sha["video"]
    s_new = bool(sha.get("still")) and _md5_or_empty(d / "still.jpg") == sha["still"]
    _settle(meta, v_new, s_new)
    if v_new != s_new:
        note = str(meta.get("qc_note") or "")
        meta["qc_note"] = ("auto: replace interrupted" + (" | " + note if note else ""))[:200]
    if clean_tmp:
        for t in ("video.new.mp4", "still.new.jpg", "thumb.new.jpg"):
            (d / t).unlink(missing_ok=True)
    return f"{pair_id}：上次替换中断（视频{'已' if v_new else '未'}换上、静帧{'已' if s_new else '未'}换上），已按磁盘文件收尾"


def recover_interrupted() -> list:
    """收尾上次进程在替换文件途中退出（崩溃 / 关掉后端窗口）留下的 meta.replacing（审查 2026-11-26）。
    每个进程只扫描一次（status() / start() 第一次调用时），本进程自己的替换不会被当成中断。返回收尾说明列表。"""
    global _recovered
    with _RECOVER_LOCK:
        if _recovered:
            return []
        _recovered = True
        out = []
        try:
            pairs = [m["pair_id"] for m in library.list_pairs() if m.get(JOURNAL_KEY)]
        except Exception:                   # noqa: BLE001 —— 收尾失败不能挡住生成状态查询
            logger.exception("扫描中断的替换失败")
            return out
        for pid in pairs:
            try:
                d = library.pair_dir(pid)
                with library._LOCK:
                    meta = library.read_meta(pid)
                    if not meta or not meta.get(JOURNAL_KEY):
                        continue
                    msg = _recover_meta(pid, d, meta)
                    library.write_meta(pid, meta)
                _log(msg)
                out.append(msg)
            except Exception:               # noqa: BLE001
                logger.exception("收尾中断的替换失败：%s", pid)
        return out


def _make_video(pair_id: str, seed: int, p: dict) -> dict:
    """mode="video"：已有对 → (重新)生成视频线，并把 still/thumb 换成匹配的第 0 帧。返回 meta.video_qc。

    替换顺序（审查 2026-11-26）：新文件写好 → 等实验结束 → 查删除 / 冻结 → 存档旧版本 + 预写日志（matched=false）→
    换 video.mp4 → 换 still.jpg → 一次写回 meta（matched=true）→ 最后换缩略图（只给网页看，换不上只记日志）。"""
    vp, op = p["video"], p["output"]
    meta = library.read_meta(pair_id)
    if not meta:
        raise ValueError("该对不存在（可能已被删除）")
    d = library.pair_dir(pair_id)
    pano = postprocess.decode_png((d / ((meta.get("files") or {}).get("pano") or "pano.png")).read_bytes())
    video_pos, motion_src = _video_prompt_src(meta)

    _step("video")
    res = _render_video(pair_id, d, pano, video_pos, seed, vp, op)
    res["info"]["video_params"]["motion_source"] = motion_src
    vqc = res["info"]["video_qc"]
    _step("finalize")
    still = res["still"]
    tmp_still, tmp_thumb = d / "still.new.jpg", d / "thumb.new.jpg"
    done = {"journal": False, "video": False, "still": False}
    try:
        if _stop.is_set() and not vqc["pass"]:
            # 停止打断了重试，手里只有没过门槛的那次：不拿它替换现有（可能已复核可用的）文件
            raise comfy.ComfyError("已取消")
        postprocess.save_jpg(still, tmp_still)
        postprocess.save_jpg(postprocess.resize(still, 512, 256), tmp_thumb, quality=85)
        image = {"sha": postprocess.file_md5(tmp_still), "features": postprocess.still_stats(still)}
        _wait_no_session(pair_id)
        if library.read_meta(pair_id) is None:
            raise ValueError("生成期间该对已被删除，结果丢弃")
        _check_frozen(pair_id)          # 生成期间被冻结：不能替换冻结刺激集里的文件，结果丢弃
        _begin_replace(pair_id, d, _video_fields(res, video_pos), image)
        done["journal"] = True
        # 视频先换（最可能被占用：头显预取 / 网页播放器正在读旧文件，Windows 下文件开着就换不掉）。
        # 新视频花了几分钟 GPU，多等一会儿，别因为一次慢下载就整个丢掉。
        postprocess.replace_file(res["tmp"], d / "video.mp4", timeout_s=REPLACE_WAIT_VIDEO_S,
                                 on_wait=lambda: _log(f"{pair_id}：旧 video.mp4 正被读取（头显 / 网页），"
                                                      f"最多等 {REPLACE_WAIT_VIDEO_S:.0f}s 再替换"))
        done["video"] = True
        postprocess.replace_file(tmp_still, d / "still.jpg", timeout_s=REPLACE_WAIT_IMAGE_S)
        done["still"] = True
        _finish_replace(pair_id, True, True)
    except BaseException:
        if done["journal"]:     # 换到一半失败：按实际换上的文件收尾（视频换了、图没换上 → 记新视频，matched=false）
            try:
                _finish_replace(pair_id, done["video"], done["still"])
            except Exception:   # noqa: BLE001 —— 日志留在 meta 里，下次进程启动时 recover_interrupted 收尾
                logger.exception("stimlib 替换收尾失败")
        tmp_thumb.unlink(missing_ok=True)
        raise
    finally:
        for t in (res["tmp"], tmp_still):
            t.unlink(missing_ok=True)
    try:
        postprocess.replace_file(tmp_thumb, d / "thumb.jpg", timeout_s=REPLACE_WAIT_IMAGE_S)
    except OSError as e:
        _log(f"{pair_id}：缩略图没换上（{type(e).__name__}），刺激文件与 meta 已更新")
    finally:
        tmp_thumb.unlink(missing_ok=True)
    return vqc
