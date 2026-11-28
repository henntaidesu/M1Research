"""统一刺激清单（刺激重建方案 B.3）：每个刺激一个 catalog/<id>.json，目录本身就是真源。

    Stimulus/catalog/<id>.json        清单条目（字段见 _DEFAULTS）
    Stimulus/catalog/assets/<file>    视频 / 模仿片段等素材，经 /api/stimulus/files 静态服务给头显下载

kind（头显据此选呈现方式，见契约 contract v2）：
    skybox_image / skybox_video   360° 全景图 / 视频（天空盒）
    scene                         打进 APK 的 Unity 场景（prefab_key 查 StimulusSceneRegistry），没有 url
    mimicry                       正前方平面上播放的面孔 / 人声片段（media=video）
trial_class 决定试次模板（trialtypes.py）：immersive / event / mimicry。

现有图片库（library.py）的刺激不复制进来，而是按 id 自动映射：
    "<pair_id>:image" → skybox_image，"<pair_id>:video" → skybox_video，trial_class=immersive，rating=full。
所以 get_stimulus(id) 是全后端唯一的刺激查找入口：先查 catalog，再查图片库。

发给头显的刺激对象带 luma（0–1）：图片库刺激 = 该对 still.jpg 的平均亮度（视频线也用它：still.jpg 就是
处理后的视频第 0 帧），定义同 Unity SkyboxImagePresenter.MeanLuma——sRGB 编码值上
(0.299R + 0.587G + 0.114B) / 255 的全图均值（不按纬度加权，与 meta.features 的 luminance 不同）；
头显据此把注视 / 恢复期的灰屏亮度匹配到下一个刺激。算不出（没有 still.jpg、非图片库刺激）时为 −1。

视频线的人工复核：图片库刺激 "<pair_id>:video" 的 qc 不再改整对的 qc（那会连图片线一起隐藏），
而是写 meta.video_review = {verdict, note, ts_ms, sha}（set_video_review；sha = 复核时的 meta.sha.video，
重新生成视频后自动失效，见 protocol.review_valid）。审查 2026-11-26：请求必须带操作员看过的那个视频的 sha，
与当前 sha.video 不一致（或该对处在 meta.replacing 状态）→ 409，不写。

events 里可带抖动：{key, t_s, jitter_s: [lo, hi]}；to_headset 按种子确定性地算出实际时刻
（同一受试者同一种子重放得到同样的时刻，不同受试者不同，避免可预期）。
"""
import hashlib
import json
import os
import random
import threading
import time

from .. import config
from ..safe_path import is_safe_id
from . import conditions, library

CATALOG_DIR = config.IMAGE_DIR / "catalog"
ASSETS_DIR = CATALOG_DIR / "assets"
FILES_URL = "/api/stimulus/files/catalog/assets"      # 复用 IMAGE_DIR 的静态服务（头显下载前缀已放行）
ASSETS_DIR.mkdir(parents=True, exist_ok=True)

KINDS = ("skybox_image", "skybox_video", "scene", "mimicry")
TRIAL_CLASSES = ("immersive", "event", "mimicry")
RATINGS = ("full", "quick", "none")
QCS = ("pending", "ok", "reject")
_KIND_CLASS = {"skybox_image": "immersive", "skybox_video": "immersive", "scene": "event", "mimicry": "mimicry"}
_CLASS_RATING = {"immersive": "full", "event": "quick", "mimicry": "quick"}

_DEFAULTS = {
    "id": "", "name": "", "kind": "skybox_image", "trial_class": "", "rating": "",
    "condition": "NEU",           # 5 条件（HVHA / HVLA / LVHA / LVLA / NEU），播放顺序约束与操纵检验用
    "target_emotion": "",         # 7 类之一或空
    "audio": False, "prefab_key": "", "file": "", "duration_s": 0.0,
    "events": [],                 # [{key, t_s, jitter_s?: [lo, hi]}]
    "params": {},                 # kind 专用参数，给头显时序列化成 params_json
    "source": "", "license": "",
    "qc": "pending", "enabled": True,
    "norms": {"valence_mean": None, "arousal_mean": None, "valence_sd": None, "arousal_sd": None,
              "n": 0, "source": ""},
    "ethics_tier": 0,             # 0 = 普通；1 = 需提示；2 = 惊吓 / 强负性，需单独同意
    "habituation_group": "",      # 同组刺激（如 startle）在播放顺序里尽量隔开
    "note": "",
}

_LOCK = threading.Lock()
_sha_cache: dict = {}             # 素材路径 → (mtime_ns, size, sha1)
_luma_cache: dict = {}            # still.jpg 路径 → (mtime_ns, size, luma)
REVIEW_VERDICTS = ("ok", "reject", "")


# ── 读写 ────────────────────────────────────────────────────────────
def _path(item_id: str):
    if not is_safe_id(item_id):
        raise ValueError("非法 id（只能是字母、数字、_、-）")
    return CATALOG_DIR / f"{item_id}.json"


def _normalize(raw: dict, item_id: str) -> dict:
    """补默认值 + 推出 trial_class / rating 的默认（按 kind）。"""
    it = {**_DEFAULTS, **raw, "id": item_id}
    it["norms"] = {**_DEFAULTS["norms"], **(raw.get("norms") or {})}
    if not it["trial_class"]:
        it["trial_class"] = _KIND_CLASS.get(it["kind"], "immersive")
    if not it["rating"]:
        it["rating"] = _CLASS_RATING.get(it["trial_class"], "full")
    return it


def _validate(it: dict) -> None:
    if it["kind"] not in KINDS:
        raise ValueError(f"kind 只能是 {' / '.join(KINDS)}")
    if it["trial_class"] not in TRIAL_CLASSES:
        raise ValueError(f"trial_class 只能是 {' / '.join(TRIAL_CLASSES)}")
    if it["rating"] not in RATINGS:
        raise ValueError(f"rating 只能是 {' / '.join(RATINGS)}")
    if it["qc"] not in QCS:
        raise ValueError("qc 只能是 pending / ok / reject")
    if it["condition"] not in conditions.CONDITION_KEYS:
        raise ValueError(f"condition 只能是 {', '.join(conditions.CONDITION_KEYS)}")
    if it["target_emotion"] and it["target_emotion"] not in config.TRAIN_CLASSES:
        raise ValueError("target_emotion 必须是 7 类之一或留空")
    if int(it["ethics_tier"]) not in (0, 1, 2):
        raise ValueError("ethics_tier 只能是 0 / 1 / 2")
    if it["file"] and (os.path.basename(it["file"]) != it["file"] or it["file"].startswith(".")):
        raise ValueError("file 只能是 catalog/assets/ 下的文件名")
    for e in it["events"]:
        if not isinstance(e, dict) or not e.get("key"):
            raise ValueError("events 每项需要 key 与 t_s")
        float(e.get("t_s", 0))


def _read(item_id: str) -> dict | None:
    p = _path(item_id)
    if not p.exists():
        return None
    try:
        return _normalize(json.loads(p.read_text(encoding="utf-8")), item_id)
    except (OSError, ValueError):
        return None


def save(item: dict) -> dict:
    """写一个条目（整条替换）。"""
    item_id = str(item.get("id") or "")
    it = _normalize({k: v for k, v in item.items() if k in _DEFAULTS}, item_id)
    _validate(it)
    p = _path(item_id)
    with _LOCK:
        CATALOG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(it, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    return it


def set_video_review(pair_id: str, verdict: str, note: str = "", seen_sha: str = "") -> dict | None:
    """视频线人工复核：verdict = ok（视频可用）/ reject（视频剔除）/ ""（撤销复核）。

    写 meta.video_review = {verdict, note, ts_ms, sha = 当前 meta.sha.video}；在 library._LOCK 下
    重读 → 改 → 写回（生成线程替换视频时也在这把锁下重读 meta，不会互相覆盖）。不改整对的 qc。
    该对不存在返回 None；还没有视频时 ValueError。返回该对（同 GET /api/stimlib/items 的一项）。

    审查 2026-11-26：seen_sha = 操作员页面上显示（实际看过）的那个视频的 meta.sha.video，必填。
    以前请求不带它，开着的旧页面会把复核记到页面打开之后重新生成的新视频上（没人看过的文件被标成「视频可用」）。
      - 缺 seen_sha → ValueError（400）
      - meta.replacing 还在（生成器正在换文件，或上次替换中断没收尾：文件与 meta.sha 可能对不上）→ RuntimeError（409）
      - seen_sha ≠ 当前 meta.sha.video（页面打开后视频被重新生成过）→ RuntimeError（409），什么都不写
    """
    verdict = str(verdict or "")
    if verdict not in REVIEW_VERDICTS:
        raise ValueError("verdict 只能是 ok / reject / 空串（撤销）")
    seen_sha = str(seen_sha or "").strip()
    with library._LOCK:
        meta = library.read_meta(pair_id)
        if not meta:
            return None
        if meta.get("replacing"):           # = generator.JOURNAL_KEY（不在这里 import generator：避免循环依赖）
            raise RuntimeError("该对的视频正在替换（生成器在写文件，或上次替换中断还没收尾），现在的文件与记录可能对不上："
                               "等生成状态显示完成后，重新看一遍视频再复核")
        sha = (meta.get("sha") or {}).get("video") or ""
        if not (meta.get("files") or {}).get("video") or not sha:
            raise ValueError("该对还没有视频，不能复核")
        if not seen_sha:
            raise ValueError("缺少 sha（页面上显示的那个视频的 meta.sha.video）：请刷新页面后再复核")
        if seen_sha != sha:
            raise RuntimeError(f"你看的视频（sha {seen_sha[:8]}）已不是当前文件（现在是 {sha[:8]}）："
                               "页面打开后这一对的视频被重新生成过。请看过新视频再复核")
        if verdict:
            meta["video_review"] = {"verdict": verdict, "note": str(note or "")[:200],
                                    "ts_ms": int(time.time() * 1000), "sha": sha}
        else:
            meta.pop("video_review", None)
        library.write_meta(pair_id, meta)
    return {**library._with_urls(meta), "video_review_valid": bool(verdict)}


def _review_qc(meta: dict) -> str:
    """有效的人工复核（sha 与当前视频一致）→ ok / reject；没有或已失效 → 空串。"""
    rev = meta.get("video_review")
    sha = (meta.get("sha") or {}).get("video") or ""
    if isinstance(rev, dict) and sha and rev.get("sha") == sha and rev.get("verdict") in ("ok", "reject"):
        return rev["verdict"]
    return ""


def _lib_qc(meta: dict, line: str) -> str:
    """图片库刺激在 catalog 里显示的 qc：整对 qc；视频线被有效复核过时，reject 以外取复核结论。"""
    qc = meta.get("qc", "pending")
    if line == "video" and qc != "reject":
        qc = _review_qc(meta) or qc
    return qc


def patch(item_id: str, body: dict) -> dict | None:
    """网页质检：改 qc / enabled / note。图片库的刺激（"<pair_id>:<line>"）只能改 qc：
    "<pair_id>:image" 转给 library.set_qc（整对）；"<pair_id>:video" 转成视频复核 set_video_review
    （qc ok → 视频可用，reject → 视频剔除，pending → 撤销复核），不再改整对的 qc。
    审查 2026-11-26：":video" 同 POST .../video_review，body 必须带 sha（看过的那个视频的 sha.video），不一致 409。"""
    if ":" in item_id:
        if "qc" not in body:
            raise ValueError("图片库刺激只能改 qc（启用 / 停用请在场景里换选图）")
        pid, _, line = item_id.partition(":")
        qc = str(body["qc"])
        if line == "video":
            if qc not in QCS:
                raise ValueError("qc 只能是 pending / ok / reject")
            m = set_video_review(pid, "" if qc == "pending" else qc, str(body.get("note") or ""),
                                 seen_sha=str(body.get("sha") or ""))
        else:
            m = library.set_qc(pid, qc, str(body.get("note") or ""))
        return get(item_id) if m else None
    with _LOCK:
        it = _read(item_id)
    if not it:
        return None
    if "qc" in body:
        it["qc"] = str(body["qc"])
    if "enabled" in body:
        it["enabled"] = bool(body["enabled"])
    if "note" in body:
        it["note"] = str(body["note"] or "")[:200]
    return save(it)


def list_items(kind: str | None = None, qc: str | None = None, include_library: bool = False) -> list:
    """catalog 目录里的全部条目（按 id 排序）；include_library 时附上图片库映射出的条目。"""
    out = []
    if CATALOG_DIR.exists():
        for p in sorted(CATALOG_DIR.glob("*.json")):
            if not is_safe_id(p.stem):
                continue
            it = _read(p.stem)
            if it:
                out.append(it)
    if include_library:
        out += [_from_library(s, _lib_qc(m, s["line"])) for m in library.list_pairs() for s in m["stimuli"]]
    return [it for it in out if (not kind or it["kind"] == kind) and (not qc or it["qc"] == qc)]


# ── 查找（catalog 优先，再图片库）──────────────────────────────────
def _from_library(stim: dict, qc: str = "pending") -> dict:
    kind = "skybox_video" if stim.get("media") == "video" else "skybox_image"
    return _normalize({"name": stim["id"], "kind": kind, "trial_class": "immersive", "rating": "full",
                       "condition": stim.get("condition") or "NEU", "qc": qc, "enabled": True,
                       "source": "library", "_lib": stim}, stim["id"])


def get(item_id: str) -> dict | None:
    """catalog 条目，或图片库刺激映射出的条目（带 _lib = 原刺激对象）。"""
    item_id = str(item_id or "")
    if ":" in item_id:
        stim = library.get_stimulus(item_id)
        if not stim:
            return None
        try:
            meta = library.read_meta(stim["pair_id"]) or {}
        except ValueError:
            meta = {}
        return _from_library(stim, _lib_qc(meta, stim["line"]))
    try:
        return _read(item_id)
    except ValueError:
        return None


def get_stimulus(stim_id: str, seed: int = 0) -> dict | None:
    """id → 发给头显的刺激对象（全后端唯一的查找入口）。"""
    it = get(stim_id)
    return to_headset(it, seed) if it else None


def asset_path(it: dict):
    if not it.get("file"):
        return None
    p = (ASSETS_DIR / it["file"]).resolve()
    if not p.is_relative_to(ASSETS_DIR.resolve()):
        return None
    return p


def _sha1(path) -> str:
    """素材文件 sha1（头显校验缓存用），按 mtime + 大小缓存，避免每次轮询都重算大视频。"""
    try:
        st = path.stat()
    except OSError:
        return ""
    key = str(path)
    hit = _sha_cache.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    _sha_cache[key] = (st.st_mtime_ns, st.st_size, h.hexdigest())
    return _sha_cache[key][2]


def _mean_luma(path) -> float:
    """图片 sRGB 编码值上 (0.299R + 0.587G + 0.114B) / 255 的全图均值（同 Unity SkyboxImagePresenter.MeanLuma）。

    JPEG 用 draft 模式按 1/4 解码（DCT 缩放保持块均值，误差 < 0.002），2048×1024 的图几毫秒。"""
    import numpy as np
    from PIL import Image
    with Image.open(path) as im:
        if im.format == "JPEG":
            im.draft("RGB", (max(1, im.width // 4), max(1, im.height // 4)))
        a = np.asarray(im.convert("RGB"), dtype=np.float32)
    if a.size == 0:
        raise ValueError("空图")
    y = a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114
    return float(y.mean() / 255.0)


def pair_luma(pair_id: str) -> float:
    """图片库一对的 still.jpg 平均亮度（0–1，保留 4 位）；图片线、视频线共用。没有 still / 读不出返回 −1。
    按 (路径, mtime_ns, 大小) 缓存：生成线程替换 still.jpg 后自动重算。"""
    if not is_safe_id(pair_id):                 # 不用 library.pair_dir：两次 resolve() 每次轮询都要几百微秒
        return -1.0
    path = config.STIMLIB_DIR / pair_id / "still.jpg"
    try:
        st = path.stat()
    except OSError:
        return -1.0
    key = str(path)
    hit = _luma_cache.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        v = round(min(1.0, max(0.0, _mean_luma(path))), 4)
    except Exception:           # noqa: BLE001 —— 坏图 / 正在被替换：当作未知，下次轮询再算
        return -1.0
    _luma_cache[key] = (st.st_mtime_ns, st.st_size, v)
    return v


def _jittered_events(it: dict, seed: int) -> list:
    """events 的抖动按 (种子, id) 确定性展开；结果按时刻排序，限制在 [0, duration_s]。"""
    rng = random.Random(f"{seed}:{it['id']}")
    dur = float(it.get("duration_s") or 0)
    out = []
    for e in it.get("events") or []:
        t = float(e.get("t_s", 0))
        j = e.get("jitter_s")
        if isinstance(j, (list, tuple)) and len(j) == 2:
            t += rng.uniform(float(j[0]), float(j[1]))
        t = max(0.0, min(t, dur) if dur > 0 else t)
        out.append({"key": str(e["key"]), "t_s": round(t, 3)})
    out.sort(key=lambda e: e["t_s"])
    return out


def to_headset(it: dict, seed: int = 0) -> dict:
    """条目 → 契约里的刺激对象（state.stimulus / upcoming / prefetch 共用）。"""
    extra = {
        "kind": it["kind"], "trial_class": it["trial_class"], "rating": it["rating"], "audio": bool(it["audio"]),
        "prefab_key": it.get("prefab_key") or "", "target_emotion": it.get("target_emotion") or "",
        "events": _jittered_events(it, seed),
        "params_json": json.dumps(it["params"], ensure_ascii=False) if it.get("params") else "",
        "duration_s": float(it.get("duration_s") or 0), "habituation_group": it.get("habituation_group") or "", "ethics_tier": int(it.get("ethics_tier") or 0),
    }
    if it.get("_lib"):
        lib = it["_lib"]
        return {**lib, **extra, "luma": pair_luma(lib.get("pair_id") or "")}
    p = asset_path(it)
    has_file = p is not None and p.is_file()
    media = "video" if it["kind"] in ("skybox_video", "mimicry") else ("image" if it["kind"] == "skybox_image" else "")
    return {"id": it["id"], "pair_id": it["id"], "line": "catalog", "media": media,
            "url": f"{FILES_URL}/{it['file']}" if has_file else "", "sha": _sha1(p) if has_file else "",
            "condition": it["condition"], "scene_id": "", "scene_name": it.get("name") or it["id"], **extra,
            "luma": -1.0}


def problems_of(it: dict | None, item_id: str) -> list:
    """一个条目能不能进实验：不存在 / 已剔除 / 已停用 / 素材缺失。"""
    if not it:
        return [f"刺激 {item_id} 不存在"]
    if it["qc"] == "reject":
        return [f"刺激 {item_id} 已被质检剔除"]
    if not it.get("enabled", True):
        return [f"刺激 {item_id} 已停用"]
    if it["kind"] == "scene" and not it.get("prefab_key"):
        return [f"场景刺激 {item_id} 没有 prefab_key"]
    if it["kind"] != "scene" and not it.get("_lib"):
        p = asset_path(it)
        if p is None or not p.is_file():
            return [f"刺激 {item_id} 的素材 {it.get('file') or '(未填)'} 不在 catalog/assets/"]
    return []

