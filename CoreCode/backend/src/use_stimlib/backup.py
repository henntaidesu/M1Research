"""数据备份（规格 v3 G）：把采集数据与刺激复制到 conf.ini [backup] targets，按会话 manifest 校验目标端。

复制范围（目标端是 <target>/M1Research/<与仓库相同的相对路径>）：
  DataSet/MyDataSet/Capture             （不含 Capture/_withdrawn/：撤回同意的数据不再往备份里扩散）
  DataSet/MyDataSet/Stimulus/lib        （刺激文件 + ratings.csv）
  DataSet/MyDataSet/Stimulus/catalog
  DataSet/MyDataSet/Stimulus/releases   （冻结的刺激集）
  DataSet/MyDataSet/Stimulus/scenes.json、protocol.json
  QuestProScene/Logs                    （quest.ps1 的 prox_state / crash 日志）
增量：目标端已有大小相同、mtime 相差 ≤ 2 s 的文件就跳过（FAT / exFAT 的时间精度是 2 s）；复制走临时文件再 replace。
只增不删：源端删掉的文件目标端照旧保留（撤回同意的受试者要另外到各备份目标手工删除）。

覆盖前先检查源端（审查 2026-11-26：以前源端被 Excel 另存 / 截断后会直接盖掉目标端唯一的好副本）：
  会话文件且 manifest.json 收录了它 → 源端 sha256 必须等于 manifest；
  Stimulus/releases/<id>/ 下的文件 → 必须等于该 release manifest.json 里的 sha256（没列出的文件 / manifest 读不出 →
                     不复制、记错误）；冻结的版本不该再变：目标端已有、内容不同 → 冲突；
  Capture / Stimulus 下的 .json → 源端必须能解析；questionnaires.json 还要包含目标端已有的全部 entry_id（条目只增不删）；
  Capture / Stimulus/lib 下的 .csv / .jsonl（只追加的日志）→ 目标端必须是源端的前缀；唯一的例外是删掉的行全属于
                     撤回名单里的受试者（withdraw_subject.py 改写 ratings.csv）——这时直接覆盖、不留 .prev
                     （.prev 会把撤回受试者的行留在备份里），目标端更早留下的、含撤回受试者行的 <name>.prev 与
                     <stem>.pending.csv.prev 一并删掉（审查 2026-11-26）。
                     safe_io 的暂存文件 *.pending.csv 不按这条检查（并回后删掉、下次重建，内容从头开始；审查 2026-11-26），
                     照常覆盖并留 .prev；目标端旧版含撤回受试者的行时不留 .prev。
  不通过 = 冲突：目标端原文件不动，源端另存为目标端旁边的 <name>.conflict-<时刻>（同内容不重复存；只追加文件的
  同一条分叉线原地更新最新的那份），记为错误（本次备份 failed），该会话校验不通过。
  扫描之后源文件不在了（暂存文件已并回删掉等）→ 跳过、记日志，不算冲突（审查 2026-11-26）。
  通过且目标端已有旧版本 → 旧版本改名为 <name>.prev（只留一代）再换上新文件（backup.json / 备份日志除外）。
完整校验（start(full=True)）：大小、mtime 相同的文件也逐个比 sha256（目标端被悄悄改坏时重新复制），
  所有会话都重新按 manifest 校验，不沿用上次的结果。上次校验没通过的会话，快速备份也按完整校验处理它的文件。
  只追加文件大小、mtime 相同而内容不同（审查 2026-11-26）：源端自检通过（UTF-8、无 NUL；CSV 没有比表头多列的行；
  JSONL 除写到一半的末行外每行是合法 JSON）→ 按目标端损坏修复，坏的目标端留作 .prev；自检不通过 → 照旧算冲突。
撤回（审查 2026-11-26）：撤回名单 Capture/_withdrawn.json 里的受试者（归一后相同的 ID 也算）、某场会话 review.json
  勾了 withdrawn 的受试者不复制、不校验；名单读不出 → 不备份（start 抛 RuntimeError）。每次运行都检查各目标端是否
  还留着撤回受试者的目录 / Capture/_withdrawn/ / ratings 里的行，有就记错误（要到目标端手动删除）。
扫描时读不出的目录 / 文件记错误（以前静默跳过）。

校验：复制完一个目标后，逐个会话（Capture/<受试者>/<会话>/ 有 meta.json 的）
  有 manifest.json → 目标端每个文件的 sha256 必须与 manifest 一致；不一致时再核对源端：源端也不一致 =
                     会话结束后文件被改过（verified=false，原因写明）；
  没有 manifest（旧会话 / 崩溃中断的会话）→ 目标端与源端逐个比 sha256。
  快速备份：本次没复制过、上次已校验通过的会话不重算（沿用，计入 sessions_cached）；完整校验时全部重算。
结果：每个会话目录写 backup.json {"targets": {"<target>": {ts_ms, verified, method, copy_started_ms, full, error?}}}
（并复制到目标端）；整次运行追加一行到 Capture/_backup_log.jsonl。

实验运行中不能备份（start 抛 RuntimeError → 409）；备份途中有实验开始 → 立即中止（已复制的文件有效，下次接着来）。
"""
import copy
import csv
import glob as _glob
import json
import logging
import os
import threading
import time
from pathlib import Path

from .. import config
from . import safe_io

logger = logging.getLogger(__name__)

DEST_SUBDIR = "M1Research"
BACKUP_JSON = "backup.json"
LOG_NAME = "_backup_log.jsonl"
MTIME_TOL_S = 2.0
SKIP_DIRS = {"__pycache__"}
SKIP_CAPTURE_TOP = {"_withdrawn"}
SKIP_SUFFIXES = (".tmp", ".m1tmp")
SKIP_NAMES = {"Thumbs.db", "desktop.ini"}
MAX_LISTED = 50                    # status 里最多列出的错误 / 校验失败条数
NO_PREV_NAMES = {BACKUP_JSON, LOG_NAME}          # 备份自己的记录：覆盖时不留 .prev
QUESTIONNAIRE_JSON = "questionnaires.json"
APPEND_ONLY_SUFFIXES = (".csv", ".jsonl")         # Capture / Stimulus/lib 下只追加的日志
PENDING_SUFFIX = ".pending.csv"                   # safe_io 暂存文件：并回后删掉、下次重建，不是只追加（审查 2026-11-26）
CONFLICT_TAG = ".conflict-"

_LOCK = threading.Lock()
_thread = None
_status: dict = {}
_last_loaded = False


def _now_ms() -> int:
    return int(time.time() * 1000)


def _idle_status() -> dict:
    return {"running": False, "state": "idle", "phase": "", "started_ms": None, "finished_ms": None,
            "targets": [], "current_target": "", "current": "", "mode": "quick",
            "files_total": 0, "bytes_total": 0, "files_done": 0, "bytes_done": 0,
            "files_copied": 0, "bytes_copied": 0, "files_skipped": 0, "files_hash_checked": 0,
            "sessions_total": 0, "sessions_verified": 0, "sessions_fresh": 0, "sessions_cached": 0,
            "sessions_failed": [], "n_sessions_failed": 0,
            "conflicts": [], "n_conflicts": 0, "withdrawn_on_targets": [], "n_withdrawn_on_targets": 0,
            "skipped_withdrawn": [],
            "errors": [], "n_errors": 0, "results": {}, "ok": None, "message": "", "last": None}


_status = _idle_status()


def _sources() -> list:
    """[(目标端相对路径（posix）, 源路径)]。相对路径固定按仓库布局写（测试把数据目录指到别处时目标端结构不变）。"""
    stim = config.IMAGE_DIR
    return [
        ("DataSet/MyDataSet/Capture", config.CAPTURE_DIR),
        ("DataSet/MyDataSet/Stimulus/lib", config.STIMLIB_DIR),
        ("DataSet/MyDataSet/Stimulus/catalog", stim / "catalog"),
        ("DataSet/MyDataSet/Stimulus/releases", stim / "releases"),
        ("DataSet/MyDataSet/Stimulus/scenes.json", stim / "scenes.json"),
        ("DataSet/MyDataSet/Stimulus/protocol.json", stim / "protocol.json"),
        ("QuestProScene/Logs", config.ROOT / "QuestProScene" / "Logs"),
    ]


CAPTURE_REL = "DataSet/MyDataSet/Capture"
STIM_REL = "DataSet/MyDataSet/Stimulus"
LIB_REL = STIM_REL + "/lib"
RELEASES_REL = STIM_REL + "/releases"


def _experiment_running() -> bool:
    from . import playback          # 延迟 import：playback 也可能 import 本模块（开始前检查的 backup 项）
    return playback.sequence_running()


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def _inside(a, b) -> bool:
    """a 是 b 或在 b 之下（只比字符串，不碰文件系统：离线的网络盘 resolve 会卡很久）。"""
    na, nb = _norm(a), _norm(b)
    return na == nb or na.startswith(nb.rstrip("\\/") + os.sep)


def _resolve_targets(targets) -> list:
    tg = config.backup_targets() if targets is None else [Path(str(t)) for t in targets if str(t).strip()]
    if not tg:
        raise ValueError("未配置备份目标：在 conf.ini [backup] targets 里填写（分号分隔，如 E:\\M1Backup;\\\\NAS\\share\\M1）")
    srcs = [config.ROOT] + [p for _r, p in _sources()]
    out, seen = [], set()
    for t in tg:
        if not t.is_absolute():
            raise ValueError(f"备份目标必须是绝对路径：{t}")
        dest = t / DEST_SUBDIR
        for s in srcs:
            if _inside(dest, s) or _inside(s, dest):
                raise ValueError(f"备份目标 {t} 与数据目录重叠（{s}），会复制进自己")
        if _norm(t) not in seen:
            seen.add(_norm(t))
            out.append(t)
    return out


# ── 状态 ────────────────────────────────────────────────────────────
def _last_log_entry():
    p = config.CAPTURE_DIR / LOG_NAME
    try:
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            v = json.loads(line)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return None


def status() -> dict:
    """GET /api/stimlib/backup/status：本次（或上次）运行的进度与结果 + 当前配置的目标。

    {running, state(idle|running|done|failed|aborted), phase(scan|copy|verify|""), started_ms, finished_ms,
     targets, current_target, current, mode(quick|full), files_total, bytes_total, files_done, bytes_done,
     files_copied, bytes_copied, files_skipped, files_hash_checked, sessions_total,
     sessions_verified（= sessions_fresh 本次重新校验通过 + sessions_cached 沿用以前的结果）, sessions_fresh, sessions_cached,
     sessions_failed[{target, session, reason}], n_sessions_failed,
     conflicts[{target, path, conflict, reason}], n_conflicts（源端没通过检查、另存为 .conflict-* 的文件）,
     withdrawn_on_targets[{target, path, what}], n_withdrawn_on_targets（目标端还留着的撤回受试者数据）,
     skipped_withdrawn（源端因撤回而没备份的受试者目录）,
     errors[{target, path, error}], n_errors, results{target: {...}}, ok, message,
     last（上一次结束的运行，后端重启后取自 _backup_log.jsonl 最后一行）, configured_targets}
    （mode / files_hash_checked / sessions_fresh / sessions_cached / conflicts / withdrawn_on_targets / skipped_withdrawn：
     审查 2026-11-26 新增）
    """
    global _last_loaded
    with _LOCK:
        if not _last_loaded and _status.get("last") is None:
            _status["last"] = _last_log_entry()
            _last_loaded = True
        s = copy.deepcopy(_status)
        s["running"] = _thread is not None and _thread.is_alive()
    s["configured_targets"] = [str(p) for p in config.backup_targets()]
    return s


def _set(**kw) -> None:
    with _LOCK:
        _status.update(kw)


def _add_error(target, path: str, err) -> None:
    with _LOCK:
        _status["n_errors"] += 1
        if len(_status["errors"]) < MAX_LISTED:
            _status["errors"].append({"target": str(target), "path": path, "error": str(err)[:300]})


def _add_session_fail(target, session: str, reason: str) -> None:
    with _LOCK:
        _status["n_sessions_failed"] += 1
        if len(_status["sessions_failed"]) < MAX_LISTED:
            _status["sessions_failed"].append({"target": str(target), "session": session, "reason": reason[:300]})


def _add_conflict(target, rel: str, conflict: str, reason: str) -> None:
    """审查 2026-11-26：源端没通过检查，目标端保留原文件、源端另存为 conflict（为空 = 另存也失败）。"""
    with _LOCK:
        _status["n_conflicts"] += 1
        if len(_status["conflicts"]) < MAX_LISTED:
            _status["conflicts"].append({"target": str(target), "path": rel, "conflict": conflict,
                                         "reason": reason[:300]})
    _add_error(target, rel, f"冲突，没有覆盖目标端：{reason}"
               + (f"；源端另存为 {conflict}" if conflict else "；源端另存也失败"))


def _add_withdrawn_present(target, path: str, what: str) -> None:
    with _LOCK:
        _status["n_withdrawn_on_targets"] += 1
        if len(_status["withdrawn_on_targets"]) < MAX_LISTED:
            _status["withdrawn_on_targets"].append({"target": str(target), "path": path, "what": what[:300]})
    _add_error(target, path, f"目标端仍有撤回受试者的数据（备份只增不删，要到目标端手动删除）：{what}")


# ── 会话备份记录 ─────────────────────────────────────────────────────
def _latest_mtime_ms(d: Path) -> int:
    """会话目录里（不含 backup.json / 临时文件）最新的文件 mtime。"""
    latest = 0
    try:
        for p in d.iterdir():
            if p.name == BACKUP_JSON or p.name.endswith(SKIP_SUFFIXES) or p.name.endswith(".bak.tmp"):
                continue
            try:
                if p.is_file():
                    latest = max(latest, int(p.stat().st_mtime * 1000))
            except OSError:
                continue
    except OSError:
        pass
    return latest


def session_backup_info(session_dir) -> dict:
    """会话列表用：{ok, ts_ms, stale, n_targets}。

    ok = 至少一个目标校验通过，且之后会话文件没再变（stale：复制开始后又改过，如会后复核写了 review.json）。
    ts_ms = 最近一次校验通过的时刻；没有备份记录为 None。
    """
    d = Path(session_dir)
    bj = safe_io.read_json_with_bak(d / BACKUP_JSON) if (d / BACKUP_JSON).exists() else None
    tg = (bj or {}).get("targets") if isinstance(bj, dict) else None
    ver = {t: v for t, v in (tg or {}).items() if isinstance(v, dict) and v.get("verified")}
    if not ver:
        return {"ok": False, "ts_ms": None, "stale": False, "n_targets": 0}
    ts = max(int(v.get("ts_ms") or 0) for v in ver.values())
    since = max(int(v.get("copy_started_ms") or v.get("ts_ms") or 0) for v in ver.values())
    stale = _latest_mtime_ms(d) > since
    return {"ok": not stale, "ts_ms": ts, "stale": stale, "n_targets": len(ver)}


def _write_session_record(sess_dir: Path, target, rec: dict, tdir: Path) -> None:
    cur = safe_io.read_json_with_bak(sess_dir / BACKUP_JSON) or {}
    tg = cur.get("targets") if isinstance(cur.get("targets"), dict) else {}
    tg[str(target)] = rec
    cur["targets"] = tg
    if not safe_io.write_json_atomic(sess_dir / BACKUP_JSON, cur):
        logger.warning("备份记录 %s 写不进", sess_dir / BACKUP_JSON)
        return
    try:
        tdir.mkdir(parents=True, exist_ok=True)
        safe_io.copy_file_atomic(sess_dir / BACKUP_JSON, tdir / BACKUP_JSON)
    except OSError as e:
        logger.debug("backup.json 复制到目标端失败：%s", e)


# ── 撤回（审查 2026-11-26）──────────────────────────────────────────
def _review_withdrawn(subj_dir: Path) -> bool:
    """该受试者某场会话的 review.json 勾了 withdrawn（撤回是受试者级的）。"""
    try:
        for rp in subj_dir.glob("*/review.json"):
            rv = safe_io.read_json_with_bak(rp)
            if isinstance(rv, dict) and rv.get("withdrawn") is True:
                return True
    except OSError:
        pass
    return False


def _withdrawn_state() -> dict:
    """{reg: 撤回名单（safe_io.read_withdrawn）, skip: Capture 下不备份的受试者目录名, in_registry: 其中在名单里的}。

    名单读不出 → RuntimeError（不能当成没人撤回，否则撤回受试者的数据会继续扩散到备份）。
    """
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    if reg["error"]:
        raise RuntimeError(f"撤回名单读不出（{reg['error']}）：修好 Capture/{safe_io.WITHDRAWN_FILE} 之前不能备份"
                           f"（{safe_io.WITHDRAWN_FILE}.bak 是 withdraw_subject.py 留的上一版）")
    skip, in_reg = set(), set()
    try:
        subs = [d for d in config.CAPTURE_DIR.iterdir() if d.is_dir() and not d.name.startswith("_")]
    except OSError:
        subs = []
    for d in subs:
        if safe_io.withdrawn_match(reg, d.name):
            skip.add(d.name)
            in_reg.add(d.name)
        elif _review_withdrawn(d):
            skip.add(d.name)
    return {"reg": reg, "skip": skip, "in_registry": in_reg}


def _withdrawn_rows(path: Path, reg: dict) -> int:
    """CSV（有 subject_id 列）里属于撤回名单受试者的行数；读不出 / 没有该列为 0。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            r = csv.reader(f)
            header = next(r, None) or []
            if "subject_id" not in header:
                return 0
            k = header.index("subject_id")
            return sum(1 for row in r if len(row) > k and safe_io.withdrawn_match(reg, row[k]))
    except (OSError, csv.Error, UnicodeDecodeError):
        return 0


def _check_withdrawn_on_target(target, dest_root: Path, wstate: dict) -> int:
    """每次运行都查：目标端还留着撤回受试者的 Capture 目录 / Capture/_withdrawn/ / ratings 里的行 → 逐条记错误。"""
    reg, n = wstate["reg"], 0
    cap = dest_root.joinpath(*CAPTURE_REL.split("/"))
    try:
        names = sorted(d.name for d in cap.iterdir() if d.is_dir())
    except OSError:
        names = []
    for name in names:
        if name in SKIP_CAPTURE_TOP:
            _add_withdrawn_present(target, f"{CAPTURE_REL}/{name}", "撤回数据的隔离目录 _withdrawn/ 不应出现在备份里")
            n += 1
        elif not name.startswith("_") and (safe_io.withdrawn_match(reg, name) or name in wstate["skip"]):
            why = "在撤回名单里（或与名单里的 ID 归一后相同）" if safe_io.withdrawn_match(reg, name) \
                else "源端复核已标记撤回同意（review withdrawn）"
            _add_withdrawn_present(target, f"{CAPTURE_REL}/{name}", f"受试者目录 {name} {why}")
            n += 1
    lib = dest_root.joinpath("DataSet", "MyDataSet", "Stimulus", "lib")
    try:
        cands = sorted(p for p in lib.iterdir() if p.is_file() and p.name.startswith("ratings")
                       and ".csv" in p.name and not p.name.endswith(SKIP_SUFFIXES))
    except OSError:
        cands = []
    for p in cands:
        k = _withdrawn_rows(p, reg) if reg["ids"] else 0
        if k:
            _add_withdrawn_present(target, f"DataSet/MyDataSet/Stimulus/lib/{p.name}", f"含撤回受试者的 {k} 行评分")
            n += 1
    return n


# ── 扫描 / 复制 / 校验 ───────────────────────────────────────────────
def _scan(wstate: dict) -> tuple:
    """→ (plan [(rel_posix, 源路径, size, mtime)], 扫描错误数)。

    审查 2026-11-26：撤回的受试者（wstate.skip）不进计划；读不出的目录（os.walk onerror）/ 文件记错误，不再静默跳过；
    releases/ 下以 "." 开头的目录（freeze_stimuli.py 冻结到一半的临时目录）不备份。
    """
    plan = []
    n_err = [0]

    def _err(path, e):
        n_err[0] += 1
        _add_error("", str(path), f"扫描时读不出，已跳过：{e}")

    for rel, src in _sources():
        try:
            if src.is_file():
                st = src.stat()
                plan.append((rel, src, st.st_size, st.st_mtime))
                continue
            if not src.is_dir():
                continue
        except OSError as e:
            _err(src, e)
            continue
        for dirpath, dirnames, filenames in os.walk(src, onerror=lambda e: _err(getattr(e, "filename", "") or src, e)):
            top = os.path.normcase(os.path.abspath(dirpath)) == os.path.normcase(os.path.abspath(src))
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                                 and not (top and rel == CAPTURE_REL
                                          and (d in SKIP_CAPTURE_TOP or d in wstate["skip"]))
                                 and not (top and rel == RELEASES_REL and d.startswith(".")))
            for fn in sorted(filenames):
                if fn in SKIP_NAMES or fn.endswith(SKIP_SUFFIXES):
                    continue
                p = Path(dirpath) / fn
                try:
                    st = p.stat()
                except OSError as e:
                    _err(p, e)
                    continue
                plan.append((f"{rel}/{p.relative_to(src).as_posix()}", p, st.st_size, st.st_mtime))
    return plan, n_err[0]


def _session_key(rel: str):
    """Capture 下会话目录里的文件 → (受试者, 会话)；其他 → None。"""
    if not rel.startswith(CAPTURE_REL + "/"):
        return None
    parts = rel[len(CAPTURE_REL) + 1:].split("/")
    return (parts[0], parts[1]) if len(parts) >= 3 else None


def _same(dst: Path, size: int, mtime: float) -> bool:
    try:
        st = dst.stat()
    except OSError:
        return False
    return st.st_size == size and abs(st.st_mtime - mtime) <= MTIME_TOL_S


class _Aborted(Exception):
    pass


# ── 覆盖前的源端检查（审查 2026-11-26）────────────────────────────────
def _is_prefix(small: Path, big: Path) -> bool:
    """small 的全部字节是 big 的开头（只追加的文件：目标端旧版必须是源端新版的前缀）。"""
    try:
        ns, nb = small.stat().st_size, big.stat().st_size
        if ns > nb:
            return False
        with open(small, "rb") as a, open(big, "rb") as b:
            left = ns
            while left > 0:
                n = min(left, 1 << 20)
                if a.read(n) != b.read(n):
                    return False
                left -= n
        return True
    except OSError:
        return False


def _read_csv_rows(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def _withdrawal_trim(dst: Path, src: Path, reg: dict) -> int:
    """目标端旧版去掉撤回名单受试者的行后，正好是源端新版的开头（withdraw_subject.py 删行后又追加了新行也算）
    → 去掉的行数（> 0）；不是这种情况 → 0。"""
    if not reg.get("ids"):
        return 0
    try:
        old, new = _read_csv_rows(dst), _read_csv_rows(src)
    except (OSError, csv.Error, UnicodeDecodeError):
        return 0
    if not old or not new or old[0] != new[0] or "subject_id" not in old[0]:
        return 0
    k = old[0].index("subject_id")
    body = [r for r in old[1:] if r]
    kept = [r for r in body if not (len(r) > k and safe_io.withdrawn_match(reg, r[k]))]
    n_removed = len(body) - len(kept)
    new_body = [r for r in new[1:] if r]
    return n_removed if n_removed and kept == new_body[:len(kept)] else 0


def _append_only_problem(path: Path) -> str:
    """没有 manifest 可对的只追加文件的自检（审查 2026-11-26）→ 问题说明，"" = 通过。

    UTF-8 可解码、没有 NUL 字节；CSV：能解析、有表头、没有比表头多列的行（比表头短的是断电截断后补了换行的半行，
    读取端按行长丢弃，允许）；JSONL：每个非空行都是合法 JSON（只有没换行的末行——写到一半——允许读不出）。
    逐行读，不把大文件整个读进内存。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            if path.name.endswith(".jsonl"):
                for i, line in enumerate(f, 1):
                    if "\x00" in line:
                        return f"第 {i} 行含 NUL 字节"
                    if not line.strip():
                        continue
                    try:
                        json.loads(line)
                    except ValueError:
                        if line.endswith("\n"):
                            return f"第 {i} 行不是合法 JSON"
                return ""
            r = csv.reader(f)
            header = next(r, None)
            if not header:
                return "没有表头"
            for row in r:
                if any("\x00" in c for c in row):
                    return f"第 {r.line_num} 行含 NUL 字节"
                if len(row) > len(header):
                    return f"第 {r.line_num} 行比表头多列"
            return ""
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        return f"读不出：{str(e)[:120]}"


def _vanished(src: Path) -> bool:
    """扫描之后源文件不在了（审查 2026-11-26：暂存文件并回后删掉等）。别的读不出（权限）不算。"""
    try:
        os.stat(src)
        return False
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _purge_withdrawn_prev(target, rel: str, dst: Path, reg: dict) -> list:
    """撤回删行后覆盖目标端（不留 .prev）之后调用（审查 2026-11-26）：目标端更早留下的 <name>.prev、以及主文件对应的
    暂存文件 <stem>.pending.csv.prev 还含撤回受试者的行 → 删掉（只删确实含撤回受试者行的）。→ 删掉的文件名。
    删不掉只记日志：本次运行最后的 _check_withdrawn_on_target 会把它列为「目标端仍有撤回受试者的数据」。"""
    cands = [safe_io.prev_path(dst)]
    if dst.name.endswith(".csv") and not dst.name.endswith(PENDING_SUFFIX):
        cands.append(safe_io.prev_path(safe_io.pending_path(dst)))
    removed = []
    for p in cands:
        try:
            if not (p.is_file() and _withdrawn_rows(p, reg)):
                continue
            if not os.access(p, os.W_OK):
                os.chmod(p, 0o666)
            p.unlink()
            removed.append(p.name)
        except OSError as e:
            logger.warning("备份 %s → %s：含撤回受试者行的旧版 %s 删不掉：%s", rel, target, p, e)
    if removed:
        logger.info("备份 %s → %s：删掉了含撤回受试者行的旧版 %s", rel, target, ", ".join(removed))
    return removed


def _json_entry_ids(path: Path):
    v = json.loads(path.read_text(encoding="utf-8-sig"))
    ents = v.get("entries") if isinstance(v, dict) else None
    return {str(e.get("entry_id")) for e in ents or [] if isinstance(e, dict) and e.get("entry_id")}


class _Ctx:
    """一个目标的复制过程中缓存的 manifest（会话 / release）与撤回名单。"""

    def __init__(self, wstate: dict):
        self.reg = wstate["reg"]
        self.sess_man = {}            # (受试者, 会话) → manifest files dict 或 None
        self.rel_man = {}             # release id → {"files": {(pair, 文件名): sha256}, "error": str}
        self.rel_src = config.IMAGE_DIR / "releases"

    def session_manifest(self, key):
        if key not in self.sess_man:
            p = config.CAPTURE_DIR / key[0] / key[1] / safe_io.MANIFEST_NAME
            man = safe_io.read_json_with_bak(p) if p.exists() else None
            files = man.get("files") if isinstance(man, dict) else None
            self.sess_man[key] = files if isinstance(files, dict) and files else None
        return self.sess_man[key]

    def release_manifest(self, rid: str) -> dict:
        if rid not in self.rel_man:
            out = {"files": {}, "error": ""}
            p = self.rel_src / rid / "manifest.json"
            try:
                man = json.loads(p.read_text(encoding="utf-8-sig"))
                for st in man.get("stimuli") or []:
                    pid = str(st.get("pair_id") or "")
                    for name, info in (st.get("files") or {}).items():
                        if isinstance(info, dict) and info.get("sha256"):
                            out["files"][(pid, name)] = str(info["sha256"])
                if not out["files"]:
                    out["error"] = "release manifest.json 里没有任何文件的 sha256"
            except FileNotFoundError:
                out["error"] = "release 没有 manifest.json"
            except (OSError, ValueError, AttributeError, TypeError) as e:
                out["error"] = f"release manifest.json 读不出：{e}"
            self.rel_man[rid] = out
        return self.rel_man[rid]


def _sha_equal(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and safe_io.sha256_file(a) == safe_io.sha256_file(b)
    except OSError:
        return False


def _source_check(rel: str, src: Path, dst: Path, ctx: _Ctx, corrupt_suspect: bool = False) -> tuple:
    """覆盖 / 新建目标端文件前检查源端 → (动作, 原因, 留 .prev?, 清掉含撤回受试者行的旧 .prev?)。

    动作：copy（照常复制）/ same（内容与目标端相同，不用复制）/ conflict（目标端不动，源端另存为 .conflict-*）/
         refuse（不复制、记错误：源端没法校验，另存也没有意义）。
    corrupt_suspect（审查 2026-11-26）：目标端大小、mtime 都与源端相同但 sha256 不同（完整校验 / 复查时发现）。
    第 4 个值（审查 2026-11-26）：True = 复制成功后删掉目标端含撤回受试者行的 .prev（_purge_withdrawn_prev）。
    """
    act, why, keep_prev = _source_check3(rel, src, dst, ctx, corrupt_suspect)
    purge = False
    # 审查 2026-11-26：要覆盖的目标端旧版含撤回受试者的行（撤回删行 / 重建的暂存文件 / 损坏修复）→ 不能再留成 .prev
    if act == "copy" and keep_prev and rel.endswith(".csv") and ctx.reg.get("ids") and dst.exists() \
            and _withdrawn_rows(dst, ctx.reg):
        keep_prev = False
        why = "; ".join(x for x in (why, "目标端旧版含撤回受试者的行（不留 .prev）") if x)
    if act == "copy" and not keep_prev and rel.endswith(".csv") and ctx.reg.get("ids"):
        purge = True
    return act, why, keep_prev, purge


def _source_check3(rel: str, src: Path, dst: Path, ctx: _Ctx, corrupt_suspect: bool = False) -> tuple:
    """_source_check 的主体 → (动作, 原因, 留 .prev?)。"""
    name = rel.rsplit("/", 1)[-1]
    keep_prev = name not in NO_PREV_NAMES
    exists = dst.exists()
    key = _session_key(rel)
    # 1) 会话文件：manifest 收录的必须与 manifest 一致（会话结束后不应再变）
    if key and rel.count("/") == CAPTURE_REL.count("/") + 3:
        files = ctx.session_manifest(key)
        info = files.get(name) if files else None
        if isinstance(info, dict):
            try:
                got = safe_io.sha256_file(src)
            except OSError as e:
                return "refuse", f"源端读不出：{e}", keep_prev
            if got != info.get("sha256"):
                return "conflict", "源端与会话 manifest.json 记录的 sha256 不符（会话结束后被改过 / 截断 / 被 Excel 另存）", keep_prev
            if exists and _sha_equal(src, dst):
                return "same", "", keep_prev
            return "copy", "", keep_prev
    # 2) 冻结的刺激集：按该 release 的 manifest 校验，冻结后不该再变
    if rel.startswith(RELEASES_REL + "/"):
        parts = rel[len(RELEASES_REL) + 1:].split("/")
        if len(parts) == 2 and parts[1] in ("manifest.json", "manifest.csv"):
            if parts[1] == "manifest.json":
                try:
                    json.loads(src.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError) as e:
                    return "refuse", f"release manifest.json 读不出：{e}", keep_prev
            if exists:
                if _sha_equal(src, dst):
                    return "same", "", keep_prev
                return "conflict", "冻结刺激集的 manifest 与目标端已有的不同（冻结后不应再改）", keep_prev
            return "copy", "", keep_prev
        rm = ctx.release_manifest(parts[0])
        if rm["error"]:
            return "refuse", f"{rm['error']}，不能校验，没有复制", keep_prev
        want = rm["files"].get((parts[1], parts[2])) if len(parts) == 3 else None
        if not want:
            return "refuse", "该文件不在 release manifest.json 里（冻结后被加进来的？），没有复制", keep_prev
        try:
            got = safe_io.sha256_file(src)
        except OSError as e:
            return "refuse", f"源端读不出：{e}", keep_prev
        if got != want:
            return "conflict", "冻结刺激集文件与 release manifest.json 的 sha256 不符（冻结后被改过）", keep_prev
        if exists and _sha_equal(src, dst):
            return "same", "", keep_prev
        return "copy", "", keep_prev                 # 源端与 manifest 一致：以它为准（目标端坏了就换掉，旧的留 .prev）
    in_data = rel.startswith(CAPTURE_REL + "/") or rel.startswith(STIM_REL + "/")
    # 3) JSON：源端必须能解析；问卷录入只增不删
    if in_data and name.endswith(".json"):
        try:
            json.loads(src.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            return "conflict", f"源端 JSON 读不出（截断 / 被改坏）：{str(e)[:120]}", keep_prev
        if exists and name == QUESTIONNAIRE_JSON:
            try:
                old_ids, new_ids = _json_entry_ids(dst), _json_entry_ids(src)
            except (OSError, ValueError):
                old_ids, new_ids = set(), set()
            lost = old_ids - new_ids
            if lost:
                return "conflict", f"源端少了目标端已有的 {len(lost)} 条问卷录入（条目只增不删）", keep_prev
        return "copy", "", keep_prev
    # 4) 只追加的 CSV / JSONL：目标端旧版必须是源端的前缀（例外：删掉的只是撤回受试者的行）
    #    审查 2026-11-26：safe_io 的暂存文件 *.pending.csv 不算只追加文件——并回主文件后删掉、下次写不进时重建（从头开始），
    #    按前缀规则会把重建的暂存文件当成永久冲突。照常覆盖、留 .prev（含撤回受试者行时 _source_check 改成不留）。
    if exists and name.endswith(APPEND_ONLY_SUFFIXES) and not name.endswith(PENDING_SUFFIX) \
            and (rel.startswith(CAPTURE_REL + "/") or rel.startswith(LIB_REL + "/")):
        if _is_prefix(dst, src):
            return "copy", "", keep_prev
        n = _withdrawal_trim(dst, src, ctx.reg) if name.endswith(".csv") else 0
        if n:
            return "copy", f"目标端去掉了撤回受试者的 {n} 行（不留 .prev）", False
        if corrupt_suspect:
            # 审查 2026-11-26：大小、mtime 都相同而内容不同——源端被改写（Excel 另存 / 截断）时 mtime 或大小会变，
            # 这种情况更像目标端被悄悄改坏。源端自检通过就按目标端损坏修复，坏的目标端留作 .prev（不丢）；
            # 自检不通过（源端自己也坏了）照旧算冲突，两边都不动。
            bad = _append_only_problem(src)
            if not bad:
                return ("copy", "目标端与源端大小、mtime 相同但内容不同，源端自检通过：按目标端损坏修复"
                        "（坏的目标端留作 .prev）", keep_prev)
            return ("conflict", f"目标端与源端大小、mtime 相同但内容不同，源端自检也不通过（{bad}），"
                    "分不清哪边坏了", keep_prev)
        return "conflict", "源端不是目标端的追加（已有的行被删改 / 被 Excel 另存过 / 截断）", keep_prev
    return "copy", "", keep_prev


def _write_conflict(src: Path, dst: Path) -> str:
    """源端另存为目标端旁边的 <name>.conflict-<时刻> → 冲突文件名。同内容已存过就不再存；只追加文件的最新一份冲突副本
    是源端的前缀时原地更新它（同一条分叉线，不每次多一个文件）。失败抛 OSError。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    old = sorted((p for p in dst.parent.glob(_glob.escape(dst.name) + CONFLICT_TAG + "*")
                  if not p.name.endswith(SKIP_SUFFIXES)), key=lambda p: p.name)
    for p in old:
        if _sha_equal(src, p):
            return p.name
    if old and dst.name.endswith(APPEND_ONLY_SUFFIXES) and _is_prefix(old[-1], src):
        safe_io.copy_file_atomic(src, old[-1])
        return old[-1].name
    stamp = time.strftime("%Y%m%d-%H%M%S")
    p = dst.with_name(f"{dst.name}{CONFLICT_TAG}{stamp}")
    i = 2
    while p.exists():
        p = dst.with_name(f"{dst.name}{CONFLICT_TAG}{stamp}-{i}")
        i += 1
    safe_io.copy_file_atomic(src, p)
    return p.name


def _verify_session(sess_dir: Path, tdir: Path) -> tuple:
    """(verified, method, reason)。"""
    man = safe_io.read_json_with_bak(sess_dir / safe_io.MANIFEST_NAME) if (sess_dir / safe_io.MANIFEST_NAME).exists() else None
    if isinstance(man, dict) and isinstance(man.get("files"), dict) and man["files"]:
        res = safe_io.verify_manifest(man, tdir)
        if res["ok"]:
            return True, "manifest", ""
        src = safe_io.verify_manifest(man, sess_dir)
        bad = res["missing"] + res["mismatched"]
        if not src["ok"]:
            changed = src["missing"] + src["mismatched"]
            return False, "manifest", f"源端文件与 manifest 不符（会话结束后被改过）：{', '.join(changed)}"
        return False, "manifest", f"目标端文件缺失或校验不符：{', '.join(bad)}"
    bad = []
    n = 0
    for name in safe_io.MANIFEST_FILES:
        sp = sess_dir / name
        if not sp.is_file():
            continue
        n += 1
        try:
            if safe_io.sha256_file(sp) != safe_io.sha256_file(tdir / name):
                bad.append(name)
        except OSError:
            bad.append(name)
    if not n:
        return False, "source", "会话目录里没有可校验的文件"
    if bad:
        return False, "source", f"目标端与源端 sha256 不符：{', '.join(bad)}"
    return True, "source", ""


def _sessions(skip=()) -> list:
    """[(受试者, 会话, 目录)]：Capture/<受试者>/<会话>/meta.json 存在的（不含 _withdrawn、"_" 开头的目录，
    以及 skip 里的撤回受试者——审查 2026-11-26）。"""
    out = []
    try:
        for p in sorted(config.CAPTURE_DIR.glob("*/*/meta.json")):
            subj = p.parent.parent.name
            if subj in SKIP_CAPTURE_TOP or subj.startswith("_") or subj in skip:
                continue
            out.append((subj, p.parent.name, p.parent))
    except OSError:
        pass
    return out


def _prior_record(sdir: Path, target):
    if not (sdir / BACKUP_JSON).exists():
        return None
    rec = ((safe_io.read_json_with_bak(sdir / BACKUP_JSON) or {}).get("targets") or {}).get(str(target))
    return rec if isinstance(rec, dict) else None


def _done(size: int, skipped: bool = False) -> None:
    with _LOCK:
        if skipped:
            _status["files_skipped"] += 1
        _status["files_done"] += 1
        _status["bytes_done"] += size


def _copy_target(target: Path, plan: list, wstate: dict, full: bool = False) -> dict:
    """复制 plan 到一个目标并校验会话。full=True（完整校验）：大小、mtime 相同的文件也比 sha256，会话全部重新校验。"""
    dest_root = target / DEST_SUBDIR
    res = {"ok": False, "files_copied": 0, "bytes_copied": 0, "files_skipped": 0, "files_hash_checked": 0,
           "n_errors": 0, "n_conflicts": 0, "sessions_verified": 0, "sessions_fresh": 0, "sessions_cached": 0,
           "sessions_failed": 0, "withdrawn_on_target": 0, "full": bool(full)}
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        res["error"] = f"目标不可用：{e}"
        _add_error(target, "", res["error"])
        res["n_errors"] = 1
        return res
    copy_started = _now_ms()
    ctx = _Ctx(wstate)
    sessions = _sessions(wstate["skip"])
    priors = {(s, se): _prior_record(d, target) for s, se, d in sessions}
    # 上次校验没通过的会话：快速备份也逐个比内容（目标端被改坏时大小、mtime 可能都没变，只看它们永远修不好）
    recheck = {k for k, p in priors.items() if isinstance(p, dict) and p.get("verified") is False}
    touched = set()
    failed_copy = {}                 # (受试者, 会话) → 本次复制失败 / 冲突的文件名
    _set(current_target=str(target), phase="copy")
    for rel, src, size, mtime in plan:
        if _experiment_running():
            raise _Aborted()
        dst = dest_root.joinpath(*rel.split("/"))
        key = _session_key(rel)
        fname = rel.rsplit("/", 1)[-1]
        _set(current=rel)
        corrupt_suspect = False
        if _same(dst, size, mtime):
            if not (full or key in recheck):
                res["files_skipped"] += 1
                _done(size, skipped=True)
                continue
            res["files_hash_checked"] += 1
            with _LOCK:
                _status["files_hash_checked"] += 1
            if _sha_equal(src, dst):
                res["files_skipped"] += 1
                _done(size, skipped=True)
                continue
            # 大小、mtime 一样但内容不同：目标端被改坏（或源端改过又还原了 mtime）→ 走下面的检查与复制
            corrupt_suspect = True
        try:
            action, why, keep_prev, purge = _source_check(rel, src, dst, ctx, corrupt_suspect)
        except OSError as e:
            action, why, keep_prev, purge = "refuse", f"检查时读不出：{e}", True, False
        if action == "same":
            res["files_skipped"] += 1
            _done(size, skipped=True)
            continue
        if action in ("conflict", "refuse") and _vanished(src):
            # 审查 2026-11-26：扫描之后源文件没了（暂存文件已并回删掉等）：检查当然不通过，但这不是冲突，跳过
            logger.info("备份 %s → %s：扫描后源文件已不在，跳过", rel, target)
            with _LOCK:
                _status["files_done"] += 1
            continue
        if action in ("conflict", "refuse"):
            res["n_errors"] += 1
            if action == "conflict":
                res["n_conflicts"] += 1
                try:
                    cname = _write_conflict(src, dst)
                except OSError as e:
                    logger.warning("冲突副本写不进 %s：%s", dst, e)
                    cname = ""
                _add_conflict(target, rel, cname, why)
            else:
                _add_error(target, rel, why)
            if key:
                touched.add(key)
                failed_copy.setdefault(key, []).append(f"{fname}（{why}）")
            _done(size)
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            n = safe_io.copy_file_atomic(src, dst, keep_prev=keep_prev)
        except FileNotFoundError:
            if not src.exists():           # 扫描后源文件没了（如暂存文件已并回删掉）：不算错误
                with _LOCK:
                    _status["files_done"] += 1
                continue
            n = None
            err = "目标路径不可用"
        except OSError as e:
            n = None
            err = e
        if n is None:
            res["n_errors"] += 1
            _add_error(target, rel, err)
            if key:
                touched.add(key)
                failed_copy.setdefault(key, []).append(fname)
            _done(size)
            continue
        if why:                                              # 如 ratings.csv 去掉了撤回受试者的行
            logger.info("备份 %s → %s：%s", rel, target, why)
        if purge:                                            # 审查 2026-11-26：更早的 .prev 还含撤回受试者的行
            _purge_withdrawn_prev(target, rel, dst, ctx.reg)
        res["files_copied"] += 1
        res["bytes_copied"] += n
        if key and fname != BACKUP_JSON:                     # backup.json 是备份自己的记录，不算会话数据变了
            touched.add(key)
        with _LOCK:
            _status["files_copied"] += 1
            _status["bytes_copied"] += n
            _status["files_done"] += 1
            _status["bytes_done"] += size

    _set(phase="verify", current="")
    for subj, sess, sdir in sessions:
        if _experiment_running():
            raise _Aborted()
        name = f"{subj}/{sess}"
        _set(current=name)
        tdir = dest_root.joinpath(*CAPTURE_REL.split("/"), subj, sess)
        prior = priors.get((subj, sess))
        if not full and (subj, sess) not in touched and isinstance(prior, dict) and prior.get("verified") \
                and (tdir / "meta.json").exists():
            res["sessions_verified"] += 1
            res["sessions_cached"] += 1
            with _LOCK:
                _status["sessions_verified"] += 1
                _status["sessions_cached"] += 1
            continue
        ok, method, reason = _verify_session(sdir, tdir)
        if failed_copy.get((subj, sess)):
            ok = False
            reason = "; ".join(x for x in (f"复制失败 / 冲突：{', '.join(failed_copy[(subj, sess)])}", reason) if x)
        rec = {"ts_ms": _now_ms(), "verified": ok, "method": method, "copy_started_ms": copy_started,
               "full": bool(full)}
        if reason:
            rec["error"] = reason
        _write_session_record(sdir, target, rec, tdir)
        if ok:
            res["sessions_verified"] += 1
            res["sessions_fresh"] += 1
            with _LOCK:
                _status["sessions_verified"] += 1
                _status["sessions_fresh"] += 1
        else:
            res["sessions_failed"] += 1
            _add_session_fail(target, name, reason)
    n_wd = _check_withdrawn_on_target(target, dest_root, wstate)
    res["withdrawn_on_target"] = n_wd
    res["n_errors"] += n_wd
    res["ok"] = res["n_errors"] == 0 and res["sessions_failed"] == 0
    return res


def _append_log(entry: dict) -> None:
    p = config.CAPTURE_DIR / LOG_NAME
    try:
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            safe_io.fsync_file(f)
    except OSError as e:
        logger.warning("备份日志 %s 写不进：%s", p, e)


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _run(targets: list, full: bool = False) -> None:
    started = _now_ms()
    results = {}
    state = "done"
    n_scan_err = 0
    try:
        _set(phase="scan")
        wstate = _withdrawn_state()          # 名单读不出 → RuntimeError → failed（不备份）
        if wstate["skip"]:
            _set(skipped_withdrawn=sorted(wstate["skip"]))
        for name in sorted(wstate["in_registry"]):
            # 名单里的受试者目录又出现在 Capture 下（从备份恢复回来 / 近似 ID）：不备份，并提示要处理
            n_scan_err += 1
            _add_error("", f"{CAPTURE_REL}/{name}",
                       "该受试者在撤回名单里（或与名单里的 ID 归一后相同），目录却在 Capture 下：没有备份；"
                       "核对后用 withdraw_subject.py 处理")
        plan, n_err_scan = _scan(wstate)
        n_scan_err += n_err_scan
        n_sess = len(_sessions(wstate["skip"]))
        _set(files_total=len(plan) * len(targets), bytes_total=sum(s for _r, _p, s, _m in plan) * len(targets),
             sessions_total=n_sess * len(targets))
        for t in targets:
            results[str(t)] = _copy_target(t, plan, wstate, full)
            _set(results=copy.deepcopy(results))
        if n_scan_err or not all(r["ok"] for r in results.values()):
            state = "failed"
    except _Aborted:
        state = "aborted"
    except Exception as e:      # noqa: BLE001 —— 后台线程：异常写进状态，不能悄悄消失
        logger.exception("备份出错")
        state = "failed"
        _add_error("", "", f"{type(e).__name__}: {e}")
    finished = _now_ms()
    with _LOCK:
        st = _status
        files_copied, bytes_copied = st["files_copied"], st["bytes_copied"]
        n_err, n_fail, n_ver = st["n_errors"], st["n_sessions_failed"], st["sessions_verified"]
        n_fresh, n_cached, n_hash = st["sessions_fresh"], st["sessions_cached"], st["files_hash_checked"]
        n_conf, n_wd = st["n_conflicts"], st["n_withdrawn_on_targets"]
        skipped_wd = list(st["skipped_withdrawn"])
    mode = "完整校验" if full else "快速"
    ver_txt = (f"{n_ver} 个会话校验通过（本次重新校验 {n_fresh} 个，沿用以前的校验结果 {n_cached} 个"
               + (f"；逐个比对内容 {n_hash} 个文件" if n_hash else "") + "）")
    wd_txt = f"；撤回的受试者 {len(skipped_wd)} 名没有备份" if skipped_wd else ""
    if state == "aborted":
        msg = "实验开始，备份已中止（已复制的文件有效，下次接着复制）"
    elif state == "done":
        msg = (f"备份完成（{mode}）：{len(targets)} 个目标，复制 {files_copied} 个文件（{_fmt_bytes(bytes_copied)}），"
               f"{ver_txt}{wd_txt}")
    else:
        bad = [t for t, r in results.items() if not r.get("ok")] or [str(t) for t in targets]
        extra = "".join(x for x in (f"、{n_conf} 个冲突（源端另存为 .conflict-*，目标端没被覆盖）" if n_conf else "",
                                    f"、{n_wd} 处目标端仍有撤回受试者的数据（手动删除）" if n_wd else "") if x)
        msg = (f"备份有问题（{mode}）：{n_err} 个错误{extra}、{n_fail} 个会话校验不通过（{'; '.join(bad)}）；"
               f"{ver_txt}{wd_txt}——看 errors / conflicts / sessions_failed")
    entry = {"ts_ms": finished, "started_ms": started, "state": state, "ok": state == "done",
             "mode": "full" if full else "quick",
             "targets": results, "files_copied": files_copied, "bytes_copied": bytes_copied,
             "n_errors": n_err, "sessions_verified": n_ver, "sessions_fresh": n_fresh, "sessions_cached": n_cached,
             "files_hash_checked": n_hash, "n_conflicts": n_conf, "n_withdrawn_on_targets": n_wd,
             "n_skipped_withdrawn": len(skipped_wd), "n_sessions_failed": n_fail, "message": msg}
    _append_log(entry)
    for t in targets:                          # 把刚追加的运行日志也带到目标端（尽力而为）
        if results.get(str(t), {}).get("error"):
            continue
        try:
            dst = (t / DEST_SUBDIR).joinpath(*CAPTURE_REL.split("/"), LOG_NAME)
            dst.parent.mkdir(parents=True, exist_ok=True)
            safe_io.copy_file_atomic(config.CAPTURE_DIR / LOG_NAME, dst)
        except OSError:
            pass
    _set(state=state, phase="", current="", finished_ms=finished, ok=state == "done", message=msg,
         last=entry, results=results)
    log = logger.info if state == "done" else logger.warning
    log("备份结束（%s）：%s", state, msg)


def start(targets=None, full: bool = False) -> dict:
    """POST /api/stimlib/backup：后台线程开始一次备份，立即返回 status()。

    targets 为 None 时用 conf.ini [backup] targets。实验运行中 / 已有备份在跑 → RuntimeError（409）；
    未配置目标、目标不是绝对路径或与数据目录重叠 → ValueError（400）。
    full=True（审查 2026-11-26）：完整校验——目标端每个文件都与源端比 sha256、每个会话都重新按 manifest 校验
    （慢：要把源端与目标端都读一遍）。撤回名单 Capture/_withdrawn.json 读不出 → RuntimeError（409），不备份。
    """
    global _thread
    if _experiment_running():
        raise RuntimeError("实验运行中不能备份：本场结束后再备份")
    tg = _resolve_targets(targets)
    reg = safe_io.read_withdrawn(config.CAPTURE_DIR)
    if reg["error"]:
        raise RuntimeError(f"撤回名单读不出（{reg['error']}）：修好 Capture/{safe_io.WITHDRAWN_FILE} 之前不能备份"
                           "（读不出时分不清谁撤回了，备份会把撤回受试者的数据继续扩散出去）")
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            raise RuntimeError("备份已在运行")
        last = _status.get("last")
        _status.clear()
        _status.update(_idle_status())
        _status.update(state="running", running=True, started_ms=_now_ms(), targets=[str(t) for t in tg],
                       last=last, mode="full" if full else "quick",
                       message="完整校验备份进行中" if full else "备份进行中")
        _thread = threading.Thread(target=_run, args=(tg, bool(full)), name="m1-backup", daemon=True)
        _thread.start()
    return status()
