"""问卷：逐题录入 + 自动计分（规格 v3 F）。

量表定义：本目录下 instruments/<id>.json（内置 ssq / panas / ipq；研究者可替换或新增，读取时按文件 mtime 缓存）。
  {id, version, title{ja,zh,en}, note?, translation_status?, scale{min,max,labels{ja,zh,en}},
   items[{code, en, ja, zh, sub[...], reverse}], scoring{type: ssq | sum_by_sub | mean_by_sub, ...}}
  计分：反向题先换成 min + max − 回答；
    ssq          子量表原始和 × weights（N 9.54 / O 7.58 / D 13.92），TS = (N_raw + O_raw + D_raw) × 3.74，另给 *_raw；
    sum_by_sub   子量表求和（PANAS 的 PA / NA）；
    mean_by_sub  子量表求均值（IPQ 的 G / SP / INV / REAL）；
    scoring.total = "sum" | "mean"：另给全部题目（反向后、每题只算一次）的和 / 均值，键名 scoring.total_key（缺省 total）。
  有缺答的子量表（总分）记 None，不按部分题目估算。

录入：Capture/<受试者>/questionnaires.json（原子写 + .bak + 模块锁）：
  {subject_id, entries: [{entry_id, phase(pre|post|other), instrument, version, session_id, items{code: 值},
                          missing[...], complete, scores{...}, source(paper|tablet|operator), entered_by,
                          administered_ms, ts_ms, superseded}]}
  同一 (phase, instrument, session_id) 再提交 → 旧条目 superseded=true（附 superseded_by / superseded_ms），新条目追加；
  条目从不删除（转录错误的修改轨迹留着）。
  审查 2026-11-26：session_id 为空的条目（前测，不关联会话）只取代同一施测日（administered_ms，没有用 ts_ms；
  后端本地时间的日历日）的空 session_id 条目——以前第二次来访的前测会把第一次来访的前测标成 superseded。
  别的日子的条目保持有效，所以同一 phase:instrument 可能有多条有效条目（每次来访一条）；summary_of 仍取其中
  最新（ts_ms）的完整条目，早先来访的前测留在 entries 里（数据脚本 / 人工核对按 administered_ms 区分）。
"""
import copy
import json
import logging
import math
import secrets
import threading
import time
from pathlib import Path

from .. import config
from ..safe_path import is_safe_id
from . import safe_io

logger = logging.getLogger(__name__)

INSTRUMENTS_DIR = Path(__file__).resolve().parent / "instruments"
FILE_NAME = "questionnaires.json"
PHASES = ("pre", "post", "other")
SOURCES = ("paper", "tablet", "operator")
SCORING_TYPES = ("ssq", "sum_by_sub", "mean_by_sub")
SSQ_WEIGHTS = {"N": 9.54, "O": 7.58, "D": 13.92}
SSQ_TOTAL_WEIGHT = 3.74

_LOCK = threading.Lock()
_cache = {"sig": None, "defs": {}}


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── 量表定义 ────────────────────────────────────────────────────────
def _check_def(d, stem: str) -> dict:
    """校验一份定义；不合格抛 ValueError（消息写明哪里不对）。"""
    if not isinstance(d, dict):
        raise ValueError("不是 JSON 对象")
    iid = str(d.get("id") or stem)
    if iid != stem:
        raise ValueError(f"id={iid} 与文件名 {stem}.json 不一致")
    sc = d.get("scale")
    if not isinstance(sc, dict):
        raise ValueError("缺少 scale")
    lo, hi = sc.get("min"), sc.get("max")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (lo, hi)) or lo >= hi:
        raise ValueError("scale.min / scale.max 必须是整数且 min < max")
    items = d.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("items 为空")
    seen = set()
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("code"), str) or not it["code"]:
            raise ValueError("每题都要有 code")
        if it["code"] in seen:
            raise ValueError(f"题号 {it['code']} 重复")
        seen.add(it["code"])
        subs = it.get("sub", [])
        if not isinstance(subs, list) or not all(isinstance(s, str) and s for s in subs):
            raise ValueError(f"{it['code']}.sub 必须是字符串列表")
        if not isinstance(it.get("reverse", False), bool):
            raise ValueError(f"{it['code']}.reverse 必须是 true / false")
    scoring = d.get("scoring")
    if not isinstance(scoring, dict) or scoring.get("type") not in SCORING_TYPES:
        raise ValueError(f"scoring.type 必须是 {' / '.join(SCORING_TYPES)}")
    if scoring.get("total") not in (None, "sum", "mean"):
        raise ValueError("scoring.total 只能是 sum / mean")
    if scoring["type"] == "ssq":
        subs_all = {s for it in items for s in it.get("sub", [])}
        w = scoring.get("weights") or SSQ_WEIGHTS
        if not isinstance(w, dict) or not set(w) <= subs_all:
            raise ValueError("ssq 的 weights 必须对应题目里的子量表")
    d = dict(d)
    d["id"] = iid
    d.setdefault("version", "")
    return d


def _signature() -> tuple:
    try:
        return tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                            for p in INSTRUMENTS_DIR.glob("*.json")))
    except OSError:
        return ()


def load_instruments() -> dict:
    """{id: 定义}（按文件名排序）。定义文件不合格的跳过并记日志；文件没变时用缓存。"""
    sig = _signature()
    with _LOCK:
        if sig == _cache["sig"]:
            return _cache["defs"]
        defs = {}
        for p in sorted(INSTRUMENTS_DIR.glob("*.json")):
            try:
                defs[p.stem] = _check_def(json.loads(p.read_text(encoding="utf-8-sig")), p.stem)
            except (OSError, ValueError) as e:
                logger.warning("量表定义 %s 不可用：%s", p.name, e)
        _cache["sig"], _cache["defs"] = sig, defs
        return defs


def list_instruments() -> list:
    """GET /api/stimlib/instruments：全部定义（深拷贝）。"""
    return [copy.deepcopy(d) for d in load_instruments().values()]


def get_instrument(iid: str) -> dict:
    d = load_instruments().get(str(iid or ""))
    if d is None:
        raise ValueError(f"未知量表 {iid}（可用：{' / '.join(load_instruments()) or '无'}）")
    return d


# ── 计分 ────────────────────────────────────────────────────────────
def _int_value(code: str, v, lo: int, hi: int):
    """单题作答 → int；None / "" 为缺答（返回 None）；不是整数或越界抛 ValueError。"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError(f"{code} 必须是整数")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{code} 必须是整数（收到 {v!r}）")
    if not math.isfinite(f) or f != int(f):
        raise ValueError(f"{code} 必须是整数（收到 {v!r}）")
    n = int(f)
    if not lo <= n <= hi:
        raise ValueError(f"{code} = {n} 超出 {lo}–{hi}")
    return n


def clean_items(defn: dict, items) -> tuple:
    """校验作答 {code: 值} → (只含已答题目的 {code: int}, 缺答题号列表)。未知题号 / 越界抛 ValueError。"""
    if not isinstance(items, dict):
        raise ValueError("items 必须是对象 {题号: 值}")
    lo, hi = defn["scale"]["min"], defn["scale"]["max"]
    codes = [it["code"] for it in defn["items"]]
    known = set(codes)
    unknown = [k for k in items if k not in known]
    if unknown:
        raise ValueError(f"{defn['id']} 没有题目 {', '.join(map(str, unknown[:5]))}")
    clean = {}
    for c in codes:
        v = _int_value(c, items.get(c), lo, hi)
        if v is not None:
            clean[c] = v
    return clean, [c for c in codes if c not in clean]


def score(instrument, items: dict) -> dict:
    """按定义计分。instrument 为量表 id 或定义 dict；items 为 {code: 值}（会先校验）。

    返回 {子量表: 分数, ...}（ssq 另有 *_raw 与 TS；有 total 的另有总分）；有缺答的子量表 / 总分为 None。
    """
    d = instrument if isinstance(instrument, dict) else get_instrument(instrument)
    clean, _missing = clean_items(d, items)
    lo, hi = d["scale"]["min"], d["scale"]["max"]
    sc = d["scoring"]
    vals, subs = [], {}
    for it in d["items"]:
        v = clean.get(it["code"])
        if v is not None and it.get("reverse"):
            v = lo + hi - v
        vals.append(v)
        for s in it.get("sub") or []:
            subs.setdefault(s, []).append(v)

    def _full(vs):
        return bool(vs) and all(v is not None for v in vs)

    out = {}
    typ = sc["type"]
    if typ == "ssq":
        w = sc.get("weights") or SSQ_WEIGHTS
        raw = {s: (sum(subs[s]) if _full(subs.get(s)) else None) for s in w}
        for s in w:
            out[s] = round(raw[s] * float(w[s]), 2) if raw[s] is not None else None
        for s in w:
            out[f"{s}_raw"] = raw[s]
        tw = float(sc.get("total_weight", SSQ_TOTAL_WEIGHT))
        out[sc.get("total_key") or "TS"] = (round(sum(raw.values()) * tw, 2)
                                            if all(v is not None for v in raw.values()) else None)
    else:
        for s, vs in subs.items():
            if not _full(vs):
                out[s] = None
            elif typ == "sum_by_sub":
                out[s] = sum(vs)
            else:
                out[s] = round(sum(vs) / len(vs), 3)
    if sc.get("total") in ("sum", "mean") and typ != "ssq":
        key = sc.get("total_key") or "total"
        if _full(vals):
            out[key] = sum(vals) if sc["total"] == "sum" else round(sum(vals) / len(vals), 3)
        else:
            out[key] = None
    return out


# ── 受试者的录入 ────────────────────────────────────────────────────
def _subject_dir(subject_id: str) -> Path:
    """Capture/<受试者>；已有同名（不分大小写）目录就沿用它的写法（同 playback._subject_dir_name）。"""
    sid = str(subject_id or "").strip()
    if not is_safe_id(sid):
        raise ValueError("受试者 ID 只能用字母、数字、_、-")
    try:
        low = sid.lower()
        for d in config.CAPTURE_DIR.iterdir():
            if d.is_dir() and d.name.lower() == low:
                return d
    except OSError:
        pass
    return config.CAPTURE_DIR / sid


def _check_not_withdrawn(subject_id: str) -> None:
    """审查 2026-11-26：撤回同意的受试者不能再录入问卷——录入会 mkdir 重建 Capture/<id>，撤回过的 ID 悄悄回来。

    撤回名单 Capture/_withdrawn.json 里有该 ID（不分大小写），或与名单里某个 ID 归一后相同（p7 / P07 / P-007）
    → ValueError（400）；该受试者某场会话 review.json 勾了 withdrawn → 同样拒绝。
    名单文件存在却读不出 → RuntimeError（409）：读不出时不能当成没人撤回（fail closed）。
    """
    sid = str(subject_id or "").strip()
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    if reg["error"]:
        raise RuntimeError(f"撤回名单读不出（{reg['error']}）：修好 Capture/{safe_io.WITHDRAWN_FILE} 之前不能录入问卷")
    if safe_io.withdrawn_match(reg, sid):
        exact = any(n.lower() == sid.lower() for n in reg["names"])
        near = None if exact else next((n for n in reg["names"]
                                        if safe_io.norm_subject(n) == safe_io.norm_subject(sid)), None)
        same = f"（与撤回名单里的 {near} 归一后相同，视为同一人）" if near else ""
        raise ValueError(f"受试者 {sid} 已撤回同意{same}：不能再录入问卷（撤回的数据不得重新产生）")
    low = sid.lower()
    try:
        dirs = [d for d in config.CAPTURE_DIR.iterdir() if d.is_dir() and d.name.lower() == low]
    except OSError:
        dirs = []
    for d in dirs:
        for rp in d.glob("*/review.json"):
            rv = safe_io.read_json_with_bak(rp)
            if isinstance(rv, dict) and rv.get("withdrawn") is True:
                raise ValueError(f"受试者 {sid} 的会话 {rp.parent.name} 复核里已标记撤回同意（withdrawn）：不能再录入问卷")


def _load(path: Path, subject_id: str) -> tuple:
    """(数据, 读得出)。文件不存在 → 空数据、True；存在但主文件和 .bak 都读不出 → 空数据、False（不许覆盖）。"""
    if not path.exists() and not safe_io.bak_path(path).exists():
        return {"subject_id": subject_id, "entries": []}, True
    data = safe_io.read_json_with_bak(path)
    if data is None:
        return {"subject_id": subject_id, "entries": []}, False
    if not isinstance(data.get("entries"), list):
        data["entries"] = []
    data["entries"] = [e for e in data["entries"] if isinstance(e, dict)]
    data.setdefault("subject_id", subject_id)
    return data, True


def get_subject(subject_id: str) -> dict:
    """{subject_id, entries}（没录过为空列表）；文件坏了附 error。"""
    d = _subject_dir(subject_id)
    with _LOCK:
        data, ok = _load(d / FILE_NAME, d.name)
    if not ok:
        data["error"] = f"{FILE_NAME} 读不出（主文件与 .bak 都坏了），请手工检查"
    return data


def _pick(entries: list):
    """同一 phase:instrument 的多个有效条目里取：最新的完整条目；没有完整的取最新的。"""
    if not entries:
        return None
    full = [e for e in entries if e.get("complete")]
    pool = full or entries
    return max(pool, key=lambda e: e.get("ts_ms") or 0)


def summary_of(entries: list) -> dict:
    """{"pre:ssq": {complete, scores, ts_ms, entry_id, session_id, version, n_entries}, ...}（只看未被取代的条目）。

    审查 2026-11-26：不关联会话的前测按施测日分别保留（见 submit），同一 phase:instrument 可能有几次来访各一条
    有效条目；这里仍取最新（ts_ms）的完整条目，n_entries 是有效条目数（含早先来访的），早先的条目仍在 entries 里。"""
    groups = {}
    for e in entries:
        if e.get("superseded"):
            continue
        groups.setdefault(f"{e.get('phase')}:{e.get('instrument')}", []).append(e)
    out = {}
    for k, es in sorted(groups.items()):
        e = _pick(es)
        out[k] = {"complete": bool(e.get("complete")), "scores": e.get("scores") or {}, "ts_ms": e.get("ts_ms"),
                  "entry_id": e.get("entry_id"), "session_id": e.get("session_id") or "",
                  "version": e.get("version") or "", "n_entries": len(es)}
    return out


def summary(subject_id: str) -> dict:
    return summary_of(get_subject(subject_id)["entries"])


def missing_required(subject_id: str, required, phase: str | None = None) -> list:
    """required（如 ["pre:panas", "pre:ssq", ...]）里该受试者还没有完整条目的项；phase 给出时只看该阶段的。
    给开始前检查 q_pre 用（读不出 / 受试者 ID 不合法时按全部缺失处理）。"""
    keys = [str(k) for k in (required or []) if isinstance(k, str) and ":" in k]
    if phase:
        keys = [k for k in keys if k.split(":", 1)[0] == phase]
    try:
        s = summary(subject_id)
    except ValueError:
        return keys
    return [k for k in keys if not (s.get(k) or {}).get("complete")]


def _opt_ms(v):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError("administered_ms 必须是毫秒时间戳")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("administered_ms 必须是毫秒时间戳")
    if not math.isfinite(f) or f < 0:
        raise ValueError("administered_ms 必须是毫秒时间戳")
    return int(f)


def _local_day(ms) -> str:
    """毫秒时间戳 → 后端本地时间的日历日 "YYYY-MM-DD"；没有 / 不合法返回空串。"""
    try:
        v = float(ms)
        if not math.isfinite(v) or v <= 0:
            return ""
        return time.strftime("%Y-%m-%d", time.localtime(v / 1000.0))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def entry_day(e: dict) -> str:
    """条目的施测日（审查 2026-11-26）：administered_ms，没有用 ts_ms，按后端本地时间取日历日。"""
    return _local_day(e.get("administered_ms")) or _local_day(e.get("ts_ms"))


def _supersedes(new: dict, old: dict) -> bool:
    """new 提交后 old 要不要标 superseded（审查 2026-11-26）：同一 (phase, instrument, session_id)、old 还有效；
    session_id 为空（前测）时还要同一施测日——别的日子（上一次来访）的前测不取代，两条都有效。"""
    if old.get("superseded"):
        return False
    if (old.get("phase"), old.get("instrument"), old.get("session_id") or "") != \
            (new["phase"], new["instrument"], new["session_id"]):
        return False
    if new["session_id"]:
        return True
    d_new, d_old = entry_day(new), entry_day(old)
    return bool(d_new) and d_new == d_old


def submit(subject_id: str, body: dict) -> dict:
    """POST /api/stimlib/questionnaires/{subject_id}：{phase, instrument, items, source?, session_id?,
    administered_ms?, entered_by?} → 校验（越界 / 未知题号 ValueError → 400）、计分、追加条目，返回新条目。
    同一 (phase, instrument, session_id) 的旧条目标 superseded；session_id 为空时只取代同一施测日的（审查 2026-11-26）。
    文件读不出或写不进 → RuntimeError（409），绝不拿空列表覆盖已有录入。
    撤回同意的受试者（撤回名单 / 归一后相同的 ID / review withdrawn）→ ValueError（400）；撤回名单读不出 → RuntimeError
    （409）（审查 2026-11-26）。"""
    body = body or {}
    if not isinstance(body, dict):
        raise ValueError("请求体必须是对象")
    phase = str(body.get("phase") or "").strip()
    if phase not in PHASES:
        raise ValueError(f"phase 必须是 {' / '.join(PHASES)}")
    defn = get_instrument(str(body.get("instrument") or "").strip())
    clean, missing = clean_items(defn, body.get("items"))
    if not clean:
        raise ValueError("没有任何作答")
    source = str(body.get("source") or "paper").strip()
    if source not in SOURCES:
        raise ValueError(f"source 必须是 {' / '.join(SOURCES)}")
    session_id = str(body.get("session_id") or "").strip()
    if session_id and not is_safe_id(session_id):
        raise ValueError("session_id 只能用字母、数字、_、-")
    administered_ms = _opt_ms(body.get("administered_ms"))
    entered_by = str(body.get("entered_by") or "").strip()[:40]
    d = _subject_dir(subject_id)
    _check_not_withdrawn(subject_id)               # 审查 2026-11-26：在 mkdir 之前拦住撤回的 ID
    path = d / FILE_NAME
    now = _now_ms()
    entry = {"entry_id": f"{now}-{secrets.token_hex(2)}", "phase": phase, "instrument": defn["id"],
             "version": defn.get("version", ""), "session_id": session_id, "items": clean, "missing": missing,
             "complete": not missing, "scores": score(defn, clean), "source": source, "entered_by": entered_by,
             "administered_ms": administered_ms, "ts_ms": now, "superseded": False}
    if defn.get("translation_status"):
        entry["translation_status"] = defn["translation_status"]
    with _LOCK:
        data, ok = _load(path, d.name)
        if not ok:
            raise RuntimeError(f"{FILE_NAME} 读不出（主文件与 .bak 都坏了），先手工修复再录入")
        for e in data["entries"]:
            # 审查 2026-11-26：前测（session_id 为空）只取代同一施测日的，见 _supersedes
            if _supersedes(entry, e):
                e["superseded"] = True
                e["superseded_by"] = entry["entry_id"]
                e["superseded_ms"] = now
        data["entries"].append(entry)
        data["updated_ms"] = now
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RuntimeError(f"建不了目录 {d.name}：{e}")
        if not safe_io.write_json_atomic(path, data, keep_bak=True):
            raise RuntimeError(f"{FILE_NAME} 写不进（可能被其他程序占用），请重试")
    return entry
