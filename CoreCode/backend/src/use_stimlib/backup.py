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

校验：复制完一个目标后，逐个会话（Capture/<受试者>/<会话>/ 有 meta.json 的）
  有 manifest.json → 目标端每个文件的 sha256 必须与 manifest 一致；不一致时再核对源端：源端也不一致 =
                     会话结束后文件被改过（verified=false，原因写明）；
  没有 manifest（旧会话 / 崩溃中断的会话）→ 目标端与源端逐个比 sha256。
  本次没复制过、上次已校验通过的会话不重算（文件没变）。
结果：每个会话目录写 backup.json {"targets": {"<target>": {ts_ms, verified, method, copy_started_ms, error?}}}
（并复制到目标端）；整次运行追加一行到 Capture/_backup_log.jsonl。

实验运行中不能备份（start 抛 RuntimeError → 409）；备份途中有实验开始 → 立即中止（已复制的文件有效，下次接着来）。
"""
import copy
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

_LOCK = threading.Lock()
_thread = None
_status: dict = {}
_last_loaded = False


def _now_ms() -> int:
    return int(time.time() * 1000)


def _idle_status() -> dict:
    return {"running": False, "state": "idle", "phase": "", "started_ms": None, "finished_ms": None,
            "targets": [], "current_target": "", "current": "",
            "files_total": 0, "bytes_total": 0, "files_done": 0, "bytes_done": 0,
            "files_copied": 0, "bytes_copied": 0, "files_skipped": 0,
            "sessions_total": 0, "sessions_verified": 0, "sessions_failed": [], "n_sessions_failed": 0,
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
     targets, current_target, current, files_total, bytes_total, files_done, bytes_done, files_copied, bytes_copied,
     files_skipped, sessions_total, sessions_verified, sessions_failed[{target, session, reason}], n_sessions_failed,
     errors[{target, path, error}], n_errors, results{target: {...}}, ok, message,
     last（上一次结束的运行，后端重启后取自 _backup_log.jsonl 最后一行）, configured_targets}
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


# ── 扫描 / 复制 / 校验 ───────────────────────────────────────────────
def _scan() -> list:
    """[(rel_posix, 源路径, size, mtime)]。"""
    plan = []
    for rel, src in _sources():
        try:
            if src.is_file():
                st = src.stat()
                plan.append((rel, src, st.st_size, st.st_mtime))
                continue
            if not src.is_dir():
                continue
        except OSError:
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            top = os.path.normcase(os.path.abspath(dirpath)) == os.path.normcase(os.path.abspath(src))
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS
                                 and not (top and rel == CAPTURE_REL and d in SKIP_CAPTURE_TOP))
            for fn in sorted(filenames):
                if fn in SKIP_NAMES or fn.endswith(SKIP_SUFFIXES):
                    continue
                p = Path(dirpath) / fn
                try:
                    st = p.stat()
                except OSError:
                    continue
                plan.append((f"{rel}/{p.relative_to(src).as_posix()}", p, st.st_size, st.st_mtime))
    return plan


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


def _sessions() -> list:
    """[(受试者, 会话, 目录)]：Capture/<受试者>/<会话>/meta.json 存在的（不含 _withdrawn）。"""
    out = []
    try:
        for p in sorted(config.CAPTURE_DIR.glob("*/*/meta.json")):
            subj = p.parent.parent.name
            if subj in SKIP_CAPTURE_TOP:
                continue
            out.append((subj, p.parent.name, p.parent))
    except OSError:
        pass
    return out


def _copy_target(target: Path, plan: list) -> dict:
    dest_root = target / DEST_SUBDIR
    res = {"ok": False, "files_copied": 0, "bytes_copied": 0, "files_skipped": 0, "n_errors": 0,
           "sessions_verified": 0, "sessions_failed": 0, "sessions_cached": 0}
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        res["error"] = f"目标不可用：{e}"
        _add_error(target, "", res["error"])
        res["n_errors"] = 1
        return res
    copy_started = _now_ms()
    touched = set()
    failed_copy = {}                 # (受试者, 会话) → 本次复制失败的文件名
    _set(current_target=str(target), phase="copy")
    for rel, src, size, mtime in plan:
        if _experiment_running():
            raise _Aborted()
        dst = dest_root.joinpath(*rel.split("/"))
        key = _session_key(rel)
        _set(current=rel)
        if _same(dst, size, mtime):
            res["files_skipped"] += 1
            with _LOCK:
                _status["files_skipped"] += 1
                _status["files_done"] += 1
                _status["bytes_done"] += size
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            n = safe_io.copy_file_atomic(src, dst)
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
                failed_copy.setdefault(key, []).append(rel.rsplit("/", 1)[-1])
            with _LOCK:
                _status["files_done"] += 1
                _status["bytes_done"] += size
            continue
        res["files_copied"] += 1
        res["bytes_copied"] += n
        if key and not rel.endswith("/" + BACKUP_JSON):     # backup.json 是备份自己的记录，不算会话数据变了
            touched.add(key)
        with _LOCK:
            _status["files_copied"] += 1
            _status["bytes_copied"] += n
            _status["files_done"] += 1
            _status["bytes_done"] += size

    _set(phase="verify", current="")
    for subj, sess, sdir in _sessions():
        if _experiment_running():
            raise _Aborted()
        name = f"{subj}/{sess}"
        _set(current=name)
        tdir = dest_root.joinpath(*CAPTURE_REL.split("/"), subj, sess)
        prior = ((safe_io.read_json_with_bak(sdir / BACKUP_JSON) or {}).get("targets") or {}).get(str(target)) \
            if (sdir / BACKUP_JSON).exists() else None
        if (subj, sess) not in touched and isinstance(prior, dict) and prior.get("verified") \
                and (tdir / "meta.json").exists():
            res["sessions_verified"] += 1
            res["sessions_cached"] += 1
            with _LOCK:
                _status["sessions_verified"] += 1
            continue
        ok, method, reason = _verify_session(sdir, tdir)
        if failed_copy.get((subj, sess)):
            ok = False
            reason = "; ".join(x for x in (f"复制失败：{', '.join(failed_copy[(subj, sess)])}", reason) if x)
        rec = {"ts_ms": _now_ms(), "verified": ok, "method": method, "copy_started_ms": copy_started}
        if reason:
            rec["error"] = reason
        _write_session_record(sdir, target, rec, tdir)
        if ok:
            res["sessions_verified"] += 1
            with _LOCK:
                _status["sessions_verified"] += 1
        else:
            res["sessions_failed"] += 1
            _add_session_fail(target, name, reason)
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


def _run(targets: list) -> None:
    started = _now_ms()
    results = {}
    state = "done"
    try:
        _set(phase="scan")
        plan = _scan()
        n_sess = len(_sessions())
        _set(files_total=len(plan) * len(targets), bytes_total=sum(s for _r, _p, s, _m in plan) * len(targets),
             sessions_total=n_sess * len(targets))
        for t in targets:
            results[str(t)] = _copy_target(t, plan)
            _set(results=copy.deepcopy(results))
        if not all(r["ok"] for r in results.values()):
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
    if state == "aborted":
        msg = "实验开始，备份已中止（已复制的文件有效，下次接着复制）"
    elif state == "done":
        msg = (f"备份完成：{len(targets)} 个目标，复制 {files_copied} 个文件（{_fmt_bytes(bytes_copied)}），"
               f"{n_ver} 个会话校验通过")
    else:
        bad = [t for t, r in results.items() if not r.get("ok")] or [str(t) for t in targets]
        msg = (f"备份有问题：{n_err} 个错误、{n_fail} 个会话校验不通过（{'; '.join(bad)}）——看 errors / sessions_failed")
    entry = {"ts_ms": finished, "started_ms": started, "state": state, "ok": state == "done",
             "targets": results, "files_copied": files_copied, "bytes_copied": bytes_copied,
             "n_errors": n_err, "sessions_verified": n_ver, "n_sessions_failed": n_fail, "message": msg}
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


def start(targets=None) -> dict:
    """POST /api/stimlib/backup：后台线程开始一次备份，立即返回 status()。

    targets 为 None 时用 conf.ini [backup] targets。实验运行中 / 已有备份在跑 → RuntimeError（409）；
    未配置目标、目标不是绝对路径或与数据目录重叠 → ValueError（400）。
    """
    global _thread
    if _experiment_running():
        raise RuntimeError("实验运行中不能备份：本场结束后再备份")
    tg = _resolve_targets(targets)
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            raise RuntimeError("备份已在运行")
        last = _status.get("last")
        _status.clear()
        _status.update(_idle_status())
        _status.update(state="running", running=True, started_ms=_now_ms(), targets=[str(t) for t in tg],
                       last=last, message="备份进行中")
        _thread = threading.Thread(target=_run, args=(tg,), name="m1-backup", daemon=True)
        _thread.start()
    return status()
