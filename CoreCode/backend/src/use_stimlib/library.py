"""刺激库：每对刺激一个目录 + meta.json；自评追加写 ratings.csv。

    lib/<pair_id>/meta.json   生成参数、提示词、种子、模型、低层特征、质检状态
    lib/<pair_id>/pano.png    原始全景（存档用，不直接作刺激）
    lib/<pair_id>/still.jpg   图片线刺激
    lib/<pair_id>/video.mp4   视频线刺激
    lib/<pair_id>/thumb.jpg   缩略图

清单不单独维护一份总表，而是每次扫描 meta.json 拼出来：生成任务和网页删除并发时，
总表很容易和磁盘对不上，目录本身才是真源。

刺激 id = "<pair_id>:image" / "<pair_id>:video"。

冻结的刺激集（release，规格 J）：Stimulus/releases/<id>/<pair_id>/（文件副本）+ manifest.json / manifest.csv，
由 DataSet/MyDataSet/freeze_stimuli.py 生成。release_pairs(id) 给出其中的 pair_id（生成线程据此拒绝替换）。
"""
import csv
import json
import shutil
import threading
import time

from .. import config
from ..safe_path import is_safe_id

LINES = ("image", "video")
_LOCK = threading.Lock()
RELEASES_DIR = config.IMAGE_DIR / "releases"

RATINGS_PATH = config.STIMLIB_DIR / "ratings.csv"
RATING_FIELDS = ["ts_ms", "run_id", "subject_id", "cb_group", "trial", "stimulus_id", "pair_id", "line",
                 "condition", "valence", "arousal", "label7", "rating_ms", "scene_id"]

FILES_URL = "/api/stimulus/files/lib"


def pair_dir(pair_id: str):
    d = (config.STIMLIB_DIR / pair_id).resolve()
    if not d.is_relative_to(config.STIMLIB_DIR.resolve()) or d == config.STIMLIB_DIR.resolve():
        raise ValueError("非法 pair_id")
    return d


def new_pair_id(cond: str, seq: int) -> str:
    return f"{cond}_{time.strftime('%Y%m%d_%H%M%S')}_{seq:03d}"


def write_meta(pair_id: str, meta: dict) -> None:
    d = pair_dir(pair_id)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(d / "meta.json")


def read_meta(pair_id: str) -> dict | None:
    p = pair_dir(pair_id) / "meta.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _with_urls(meta: dict) -> dict:
    pid = meta["pair_id"]
    files = meta.get("files") or {}
    urls = {k: f"{FILES_URL}/{pid}/{v}" for k, v in files.items() if v}
    return {**meta, "urls": urls, "stimuli": stimuli_of(meta)}


def stimuli_of(meta: dict) -> list:
    """一对 → 可呈现的刺激列表（视频没生成成功的只有图片线）。"""
    pid = meta["pair_id"]
    files = meta.get("files") or {}
    sha = meta.get("sha") or {}
    out = []
    if files.get("still"):
        out.append({"id": f"{pid}:image", "pair_id": pid, "line": "image", "media": "image",
                    "url": f"{FILES_URL}/{pid}/{files['still']}", "sha": sha.get("still", ""),
                    "condition": meta.get("condition"), "scene_id": meta.get("scene_id", "")})
    if files.get("video"):
        out.append({"id": f"{pid}:video", "pair_id": pid, "line": "video", "media": "video",
                    "url": f"{FILES_URL}/{pid}/{files['video']}", "sha": sha.get("video", ""),
                    "condition": meta.get("condition"), "scene_id": meta.get("scene_id", "")})
    return out


def list_pairs(condition: str = "", qc: str = "") -> list:
    items = []
    if not config.STIMLIB_DIR.exists():
        return items
    for d in sorted(config.STIMLIB_DIR.iterdir()):
        if not d.is_dir() or d.name == "runs":
            continue
        meta = read_meta(d.name)
        if not meta:
            continue
        if condition and meta.get("condition") != condition:
            continue
        if qc and meta.get("qc", "pending") != qc:
            continue
        items.append(_with_urls(meta))
    items.sort(key=lambda m: m.get("created_ms", 0))
    return items


def get_stimulus(stim_id: str) -> dict | None:
    pid, _, line = stim_id.partition(":")
    if not pid or line not in LINES:
        return None
    try:
        meta = read_meta(pid)
    except ValueError:
        return None
    if not meta:
        return None
    for s in stimuli_of(meta):
        if s["line"] == line:
            return s
    return None


def set_qc(pair_id: str, qc: str, note: str = "") -> dict | None:
    if qc not in ("pending", "ok", "reject"):
        raise ValueError("qc 只能是 pending / ok / reject")
    with _LOCK:
        meta = read_meta(pair_id)
        if not meta:
            return None
        meta["qc"] = qc
        meta["qc_note"] = note[:200]
        write_meta(pair_id, meta)
    return _with_urls(meta)


def _pair_refs(pair_id: str) -> list:
    """当前实验流程（protocol.json）里用到这一对的地方：流程场景的已选图、extra_ids / practice_ids / closing_ids。"""
    from . import protocol, scenes         # 懒加载：这两个模块都 import 了 library
    p = protocol.get()
    all_sc = scenes.list_scenes()
    wanted = set(p.get("scene_ids") or [s["id"] for s in all_sc])
    refs = [f"场景{s.get('no', '')}「{s.get('name', '')}」的已选图" for s in all_sc
            if s["id"] in wanted and (s.get("selected_pair") or (s.get("selected") or {}).get("pair_id")) == pair_id]
    names = {"extra_ids": "附加刺激", "practice_ids": "练习刺激", "closing_ids": "结束刺激"}
    for key, name in names.items():
        if any(protocol._pair_of(str(x)) == pair_id for x in p.get(key) or []):
            refs.append(name)
    return refs


def delete_pair(pair_id: str) -> bool:
    """删整个对目录。持 _LOCK：生成线程在 _LOCK 下「重读 meta → 改 → 写回」，与删除互斥，
    就不会在删除之后把内存里的旧 meta 写回去、重建出一个僵尸对。
    meta.json 先删：Windows 下 rmtree(ignore_errors) 可能删不掉正被读取的 video.mp4，
    目录残留时也不会再被 list_pairs 当成一个对（没有 meta 的目录会被跳过）。
    审查 2026-11-26：实验运行中（含收尾）拒绝；当前流程用到这一对（_pair_refs）也拒绝（RuntimeError → 409）。
    以前运行中也能删，头显正在放的刺激文件没了；流程里的已选图删了要到下一场开始才报错。"""
    d = pair_dir(pair_id)
    from . import playback                  # 懒加载（playback import 了 library）
    if playback.sequence_running():
        raise RuntimeError("实验正在运行：不能删除刺激（本场结束后再删）")
    if d.exists():
        refs = _pair_refs(pair_id)
        if refs:
            raise RuntimeError("当前实验流程用到这一对（" + "、".join(refs)
                               + "）：先在 ③ 取消选定或在 ④ 去掉，再删除；只是不想用它请点「剔除」")
    with _LOCK:
        if not d.exists():
            return False
        try:
            (d / "meta.json").unlink(missing_ok=True)
        except OSError:
            pass
        shutil.rmtree(d, ignore_errors=True)
    return True


def append_rating(row: dict) -> str:
    """追加一行到 ratings.csv（跨会话汇总）。文件被占用时重试、再退到 ratings.pending.csv（safe_io）。

    返回 "ok" / "pending" / "failed"；不抛 OSError——写汇总表失败不能让头显的评分请求失败。
    """
    from . import safe_io
    with _LOCK:
        return safe_io.append_row(RATINGS_PATH, RATING_FIELDS, [row.get(k, "") for k in RATING_FIELDS])


def release_dir(release_id: str):
    """Stimulus/releases/<id>（id 非法时 ValueError）。"""
    if not is_safe_id(str(release_id or "")):
        raise ValueError("刺激集版本 id 只能是字母、数字、_、-")
    return RELEASES_DIR / str(release_id)


def release_manifest(release_id: str) -> dict | None:
    """releases/<id>/manifest.json（读不出 / 不存在为 None）。"""
    try:
        v = json.loads((release_dir(release_id) / "manifest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else {"items": v} if isinstance(v, list) else None


def _manifest_rows(man: dict) -> list:
    """manifest.json 的刺激行：{"items"|"stimuli"|"rows": [...]}（freeze_stimuli.py 写的格式），容错旧写法。"""
    for k in ("items", "stimuli", "rows"):
        v = man.get(k)
        if isinstance(v, list):
            return [r for r in v if isinstance(r, dict)]
    return []


def release_pairs(release_id: str) -> set:
    """冻结刺激集里的 pair_id：manifest 行的 pair_id（或 stimulus_id 冒号前的部分）∪ releases/<id>/ 下的子目录名。
    release_id 为空 / 不存在返回空集合。"""
    if not release_id:
        return set()
    try:
        d = release_dir(release_id)
    except ValueError:
        return set()
    out = set()
    for r in _manifest_rows(release_manifest(release_id) or {}):
        pid = str(r.get("pair_id") or str(r.get("stimulus_id") or "").partition(":")[0]).strip()
        if pid:
            out.add(pid)
    try:
        out |= {p.name for p in d.iterdir() if p.is_dir()}
    except OSError:
        pass
    return out


def read_ratings() -> list:
    if not RATINGS_PATH.exists():
        return []
    with open(RATINGS_PATH, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))
