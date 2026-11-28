"""采集日志的稳健写盘：CSV 追加重试 + 暂存文件兜底，JSON 原子写（接口约定 2.7）。

Windows 上实验员用 Excel 打开正在写的 CSV（想看看录没录上）时，Excel 会加写锁，
open(..., "a") 抛 PermissionError。写日志失败**绝不能中止实验**，所以：

  append_row   重试 3 次（每次隔 200 ms）；仍失败就写进 <name>.pending.csv 并返回 "pending"。
               该文件已经退到暂存后，下一次只试一次主文件（不再每行都在锁里睡 600 ms）；
               主文件恢复可写时，先把暂存的行按原顺序并回主文件、再删掉暂存文件。
  merge_pending 会话结束时再试一次并回。
  write_json_atomic  先写 <name>.tmp 再 os.replace；replace 被别的进程占用时同样重试。
               keep_bak=True（只给 meta.json 用）：替换前把旧文件复制成 <name>.bak（meta.json → meta.json.bak）。
  read_json_with_bak  主文件读不出（断电截断 / 被改坏）时读 <name>.bak。
  write_manifest  会话收尾时对 meta / fea / events / stimulus / selfreport / posed 算 sha256 / 字节数 / 行数，
               写 manifest.json（备份与 qc_sessions 据此校验文件有没有被改过、复制得对不对）。

CSV 追加与 JSON 写完都 flush + os.fsync（规格 v3 H）：断电 / 蓝屏时已返回 "ok" 的行确实在盘上。
fsync 本身失败只记日志、不算写失败（数据已交给系统，再重试会重复行）。
追加前文件末尾没有换行（断电截断的半行）时先补 \\n，新行不会粘到半行上（审查 2026-11-26）。

撤回名单（审查 2026-11-26）：read_withdrawn / withdrawn_match / norm_subject 给后端各处（问卷录入、备份）
统一读 Capture/_withdrawn.json——utf-8-sig，读不出就报错（fail closed），按归一键匹配近似 ID。

暂存文件并回后删不掉（典型：实验员看到 write_warning 提示，又用 Excel 打开了 .pending.csv——
Excel 允许别人读、不允许删）时，**不能下次再整批并一遍**（会无限重复行）。做法：记下「前 N 行已并回」，
内存里一份，同时写旁注文件 <name>.pending.merged.json（后端重启后、或下一场跨会话汇总的 ratings.csv
也能接着跳过这 N 行）；以后只并第 N 行之后的新行，等能删掉时连同旁注一起删。
"""
import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RETRIES = 3
RETRY_SLEEP_S = 0.2
# manifest.json 收录的会话文件（存在才收）。review.json / backup.json 会后还会改，不收。
MANIFEST_FILES = ("meta.json", "fea.csv", "events.csv", "stimulus.csv", "selfreport.csv", "posed.csv")
MANIFEST_NAME = "manifest.json"
_HASH_CHUNK = 1 << 20

_LOCK = threading.Lock()
_degraded: set = set()        # 已退到暂存文件、还有行没并回的主文件路径（str）
_merged_n: dict = {}          # str(暂存文件) → 其中前 N 行已并回主文件（暂存文件删不掉时才有）


def pending_path(path) -> Path:
    path = Path(path)
    return path.with_name(path.stem + ".pending.csv")


def _marker_path(pend: Path) -> Path:
    """events.pending.csv → events.pending.merged.json（记「前 N 行已并回」）。"""
    return pend.with_name(pend.stem + ".merged.json")


def has_degraded() -> bool:
    """是否还有文件的行停在暂存文件里（网页的 write_warning 据此清除）。"""
    with _LOCK:
        return bool(_degraded)


def forget(path) -> None:
    """不再跟踪该主文件的降级状态（会话收尾后调用：之后不会再往该目录写，
    并回失败的提示由调用方单独给出，不能让它一直挡着 write_warning 的自动清除）。"""
    with _LOCK:
        _degraded.discard(str(Path(path)))


def _format_rows(rows: list) -> str:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue()


def fsync_file(f) -> None:
    """flush + os.fsync；fsync 失败（网络盘 / 个别文件系统不支持）只记日志，不当作写失败。"""
    try:
        f.flush()
        os.fsync(f.fileno())
    except (OSError, ValueError) as e:
        logger.debug("fsync %s 失败：%s", getattr(f, "name", "?"), e)


def _ends_without_newline(path: Path) -> bool:
    """文件非空且最后一个字节不是 \\n（断电时写到一半的末行）。不存在 / 空文件为 False。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                return False
            f.seek(-1, os.SEEK_END)
            return f.read(1) != b"\n"
    except FileNotFoundError:
        return False


def _write_rows(path: Path, header: list, rows: list) -> None:
    """一次 write 写完（先在内存里格式化好），尽量不留半批行；写完 fsync。

    审查 2026-11-26：文件末尾没有换行（断电 / 蓝屏时最后一行只写了一半）时先补一个 \\n，
    否则新行会粘在半截行后面变成一行坏数据、把新行也一起毁掉；补换行后半截行单独成行，读取端按行长丢弃它。
    """
    new = not path.exists() or path.stat().st_size == 0
    text = _format_rows(([header] if new and header else []) + list(rows))
    if not new and _ends_without_newline(path):
        text = "\n" + text
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(text)
        fsync_file(f)


def _read_pending(pend: Path) -> list:
    with open(pend, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    return rows[1:]                       # 第一行是表头


def _merged_count(pend: Path) -> int:
    """暂存文件里已并回主文件的行数（内存优先，其次旁注文件，都没有为 0）。"""
    k = str(pend)
    if k not in _merged_n:
        n = 0
        try:
            n = max(0, int(json.loads(_marker_path(pend).read_text(encoding="utf-8")).get("merged_rows", 0)))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            logger.warning("读不出 %s，按 0 行已并回处理", _marker_path(pend).name)
        _merged_n[k] = n
    return _merged_n[k]


def _clear_merged(pend: Path) -> None:
    _merged_n.pop(str(pend), None)
    try:
        _marker_path(pend).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("旁注文件 %s 删不掉", _marker_path(pend))


def _append_pending(pend: Path, header: list, rows: list) -> None:
    if not pend.exists():
        _clear_merged(pend)               # 新开的暂存文件：旧的「已并回 N 行」不再适用
    _write_rows(pend, header, rows)


def _drop_pending(pend: Path, n_rows: int, main_name: str) -> bool:
    """暂存文件的 n_rows 行都已并回主文件：删掉它；删不掉就记下「前 n_rows 行已并回」，以后只并其后的行。"""
    try:
        pend.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        if _merged_n.get(str(pend)) == n_rows:
            return False                  # 上次已记下同样的行数（文件仍被占用）：不重复写旁注和日志
        _merged_n[str(pend)] = n_rows
        try:
            _marker_path(pend).write_text(json.dumps(
                {"merged_rows": n_rows, "into": main_name,
                 "note": f"{pend.name} 的前 {n_rows} 行已并回 {main_name}。暂存文件当时被占用删不掉；"
                         "关闭占用后可直接删除它和本文件，不要再手工合并这些行"},
                ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            logger.warning("旁注文件 %s 也写不进（后端重启后可能重复并回）", _marker_path(pend).name)
        logger.warning("暂存文件 %s 已并回主文件但删不掉（被占用）；已记下前 %d 行已并回，之后不会重复", pend, n_rows)
        return False
    _clear_merged(pend)
    return True


def append_row(path, header: list, row: list) -> str:
    """追加一行。返回 "ok"（写进主文件）/ "pending"（主文件写不进，已暂存）/ "failed"（都写不进）。"""
    path = Path(path)
    key = str(path)
    pend = pending_path(path)
    with _LOCK:
        tries = 1 if key in _degraded else RETRIES
        last = None
        for i in range(tries):
            n_pend = None
            try:
                rows = [row]
                if pend.exists():
                    body = _read_pending(pend)
                    n_pend = len(body)
                    rows = body[_merged_count(pend):] + rows
                _write_rows(path, header, rows)
            except OSError as e:
                last = e
                if i + 1 < tries:
                    time.sleep(RETRY_SLEEP_S)
                continue
            if n_pend is not None:
                _drop_pending(pend, n_pend, path.name)
            _degraded.discard(key)
            return "ok"
        try:
            _append_pending(pend, header, [row])
            if key not in _degraded:
                logger.warning("%s 写不进（%s），改写暂存文件 %s", path.name, last, pend.name)
            _degraded.add(key)
            return "pending"
        except OSError:
            logger.exception("%s 与暂存文件都写不进", path)
            _degraded.add(key)
            return "failed"


def merge_pending(path) -> bool:
    """把 <name>.pending.csv 里还没并回的行并回主文件（没有暂存文件也算成功）。

    返回 True = 暂存的行都已在主文件里（暂存文件可能因被占用删不掉而留在原处，旁注文件说明已并回）。
    """
    path = Path(path)
    pend = pending_path(path)
    with _LOCK:
        if not pend.exists():
            _degraded.discard(str(path))
            _clear_merged(pend)
            return True
        try:
            with open(pend, encoding="utf-8", newline="") as f:
                rows = list(csv.reader(f))
            header, body = (rows[0], rows[1:]) if rows else ([], [])
            todo = body[_merged_count(pend):]
            if todo:
                _write_rows(path, header, todo)
        except OSError:
            return False
        _drop_pending(pend, len(body), path.name)
        _degraded.discard(str(path))
        return True


def bak_path(path) -> Path:
    """meta.json → meta.json.bak（write_json_atomic(keep_bak=True) 留下的上一版）。"""
    path = Path(path)
    return path.with_name(path.name + ".bak")


def _refresh_bak(path: Path) -> None:
    """替换前把当前主文件复制成 .bak（先写 .bak.tmp 再 replace，.bak 也不会只写一半）。

    主文件不存在 / 为空 / 不是合法 JSON 时不动旧的 .bak（不能拿坏文件覆盖好的备份）。
    复制失败只记日志：.bak 只是兜底，不能挡住主文件的写入。
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    except OSError as e:
        logger.warning("读 %s 失败，本次不更新 .bak：%s", path.name, e)
        return
    if not raw.strip():
        return
    try:
        json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        logger.warning("%s 不是合法 JSON，保留旧的 %s", path, bak_path(path).name)
        return
    bak = bak_path(path)
    tmp = bak.with_name(bak.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            fsync_file(f)
        os.replace(tmp, bak)
    except OSError as e:
        logger.warning("写 %s 失败：%s", bak, e)


def write_json_atomic(path, obj, indent: int = 1, keep_bak: bool = False) -> bool:
    """原子写 JSON：先写 .tmp（flush + fsync）再 os.replace（进程中途死掉时 meta.json 不会只写一半）。失败返回 False。

    keep_bak=True：替换前把旧文件复制成 <name>.bak（只给 meta.json 用，read_json_with_bak 兜底读它）。
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(obj, ensure_ascii=False, indent=indent)
    bak_done = False
    for i in range(RETRIES):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                fsync_file(f)
            if keep_bak and not bak_done:
                _refresh_bak(path)
                bak_done = True
            os.replace(tmp, path)
            return True
        except OSError as e:
            if i + 1 < RETRIES:
                time.sleep(RETRY_SLEEP_S)
            else:
                logger.warning("写 %s 失败：%s", path, e)
    return False


def read_json_with_bak(path, with_src: bool = False, require_dict: bool = True):
    """读 JSON；主文件读不出（不存在除外：不存在也会去读 .bak）就读 <name>.bak。

    返回解析结果，都读不出返回 None。with_src=True 时返回 (结果, "main" | "bak" | None)。
    require_dict=True（默认）：解析出来不是 dict 也算读不出（meta / manifest / backup.json 都是对象）。
    """
    path = Path(path)
    for src, p in (("main", path), ("bak", bak_path(path))):
        try:
            v = json.loads(p.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            logger.warning("%s 读不出（%s）", p, e)
            continue
        if require_dict and not isinstance(v, dict):
            logger.warning("%s 不是 JSON 对象", p)
            continue
        if src == "bak":
            logger.warning("%s 读不出，改用 %s", path, p.name)
        return (v, src) if with_src else v
    return (None, None) if with_src else None


# ── 会话完整性：manifest.json（规格 v3 H）──────────────────────────────
def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _csv_records(path: Path):
    """CSV 的数据行数（csv.reader 计，不含表头、跳过空行；字段里带换行的也只算一行）。读不出返回 None。"""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            n = sum(1 for r in csv.reader(f) if r)
    except (OSError, csv.Error, UnicodeDecodeError):
        return None
    return max(0, n - 1)


def file_digest(path) -> dict:
    """{sha256, bytes, rows}。rows：.csv 为数据行数（不含表头），其他文件为 None。

    只读一遍：边算 sha256 边数换行；文件里出现双引号（可能有带换行的字段）时再用 csv.reader 精确数一遍。
    """
    path = Path(path)
    h = hashlib.sha256()
    n = nl = 0
    quoted = False
    last = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
            n += len(chunk)
            nl += chunk.count(b"\n")
            quoted = quoted or b'"' in chunk
            last = chunk[-1:]
    rows = None
    if path.suffix.lower() == ".csv":
        if quoted:
            rows = _csv_records(path)
        else:
            lines = nl + (1 if n and last != b"\n" else 0)
            rows = max(0, lines - 1)
    return {"sha256": h.hexdigest(), "bytes": n, "rows": rows}


def write_manifest(session_dir) -> dict:
    """对会话目录里存在的 MANIFEST_FILES 算 sha256 / 字节数 / 行数，原子写 manifest.json，返回其内容。

    {created_ms, files: {name: {sha256, bytes, rows}}}；读不出的文件记进 unreadable（列表，有才写）。
    在 _close_session 合并 pending、最后一次写 meta 之后调用；之后这些文件不应再变（review.json / backup.json 不收录）。
    manifest.json 写不进时只记日志，返回值多一个 write_failed: True。
    """
    d = Path(session_dir)
    files, unreadable = {}, []
    for name in MANIFEST_FILES:
        p = d / name
        if not p.is_file():
            continue
        try:
            files[name] = file_digest(p)
        except OSError as e:
            logger.warning("manifest：%s 读不出：%s", p, e)
            unreadable.append(name)
    man = {"created_ms": int(time.time() * 1000), "files": files}
    if unreadable:
        man["unreadable"] = unreadable
    if not write_json_atomic(d / MANIFEST_NAME, man):
        logger.warning("%s 写不进", d / MANIFEST_NAME)
        return {**man, "write_failed": True}
    return man


def verify_manifest(manifest: dict, target_dir) -> dict:
    """按 manifest 的 sha256 校验 target_dir 里的同名文件（备份目标端 / 会话目录本身都可）。

    返回 {ok, checked, missing: [name], mismatched: [name]}；manifest 没有 files 时 ok=False。
    """
    target_dir = Path(target_dir)
    files = (manifest or {}).get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or not files:
        return {"ok": False, "checked": 0, "missing": [], "mismatched": [], "error": "manifest 没有 files"}
    missing, mismatched = [], []
    for name, info in files.items():
        p = target_dir / name
        want = (info or {}).get("sha256") if isinstance(info, dict) else None
        try:
            got = sha256_file(p)
        except FileNotFoundError:
            missing.append(name)
            continue
        except OSError:
            missing.append(name)
            continue
        if not want or got != want:
            mismatched.append(name)
    return {"ok": not missing and not mismatched, "checked": len(files), "missing": missing,
            "mismatched": mismatched}


def prev_path(path) -> Path:
    """fea.csv → fea.csv.prev（备份目标端被覆盖前的上一版，只留一代；审查 2026-11-26）。"""
    path = Path(path)
    return path.with_name(path.name + ".prev")


def copy_file_atomic(src, dst, keep_prev: bool = False) -> int:
    """复制到 <dst>.m1tmp（写完 fsync）再 os.replace，并尽量保留 mtime（增量备份据此判断没变）。

    中途断掉不会在目标端留下看起来完整的半个文件。返回复制的字节数；失败抛 OSError（并删掉临时文件）。
    keep_prev=True（审查 2026-11-26，备份用）：dst 已存在时先把它改名成 <dst>.prev（只留一代）再换上新文件，
    覆盖错了（源端被 Excel 另存 / 截断）还能从 .prev 找回上一版。两次改名之间断电时 dst 暂缺、.prev 与 .m1tmp 都在，
    下次备份会重新复制。
    """
    src, dst = Path(src), Path(dst)
    tmp = dst.with_name(dst.name + ".m1tmp")
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            shutil.copyfileobj(fi, fo, _HASH_CHUNK)
            fsync_file(fo)
            n = fo.tell()
        try:
            shutil.copystat(src, tmp)
        except OSError as e:              # 个别网络盘不让改时间戳：内容照样有效，只是下次会再复制一遍
            logger.debug("copystat %s 失败：%s", dst, e)
        # 只读的旧文件（冻结刺激集的副本带着只读属性）：Windows 上 replace 不能覆盖只读目标，先去掉只读
        for p in ((dst, prev_path(dst)) if keep_prev else (dst,)):
            _make_writable(p)
        if keep_prev and dst.exists():
            os.replace(dst, prev_path(dst))
        os.replace(tmp, dst)
        return n
    except OSError:
        try:
            _make_writable(tmp)
            tmp.unlink()
        except OSError:
            pass
        raise


def _make_writable(p: Path) -> None:
    try:
        if p.exists() and not os.access(p, os.W_OK):
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


# ── 撤回名单（审查 2026-11-26）──────────────────────────────────────────
# Capture/_withdrawn.json 由 DataSet/MyDataSet/withdraw_subject.py 写。读取规则与 capture_io.load_withdrawn 一致：
# utf-8-sig（手工编辑存出的 BOM 不算坏）；文件存在却读不出 / 格式不对 = 出错（fail closed：不能当成「没人撤回」）。
WITHDRAWN_FILE = "_withdrawn.json"


def norm_subject(sid) -> str:
    """受试者 ID 归一键：小写 → 切成连续字母段 / 连续数字段（其它字符都是分隔符）→ 数字段去前导零（全零留 "0"）
    → 用 "_" 连接。p7 / P07 / P-007 / p_7 → "p_7"；P1-2 → "p_1_2" 与 P12 → "p_12" 不同。
    审查 2026-11-26：以前先删分隔符再去前导零，P1-2 == P12、P07-2 == P72 被当成同一人。
    与 capture_io._norm_subject、withdraw_subject.norm_subject、playback._norm_subject、compare._norm_subject
    同一规则，改一处同步其余。"""
    toks = re.findall(r"[a-z]+|[0-9]+", str(sid or "").lower())
    return "_".join(t if t[0].isalpha() else (t.lstrip("0") or "0") for t in toks)


def read_withdrawn(capture_dir) -> dict:
    """<capture_dir>/_withdrawn.json → {exists, error, ids: {小写 ID}, keys: {归一键}, names: [原写法]}。

    格式：{"subjects": [{"subject_id", ...} | "<id>", ...]} 或顶层列表。文件不存在 → error 为 ""、集合为空。
    存在但读不出（截断、手工改坏）、不是这两种格式、某条没有 subject_id → error 非空（调用方必须拒绝继续）。
    """
    p = Path(capture_dir) / WITHDRAWN_FILE
    out = {"exists": False, "error": "", "ids": set(), "keys": set(), "names": [], "path": str(p)}
    try:
        text = p.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return out
    except (OSError, UnicodeDecodeError) as e:
        out.update(exists=True, error=f"{WITHDRAWN_FILE} 读不出：{e}")
        return out
    out["exists"] = True
    try:
        raw = json.loads(text)
    except ValueError as e:
        out["error"] = f"{WITHDRAWN_FILE} 不是合法 JSON：{e}"
        return out
    items = raw.get("subjects") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        out["error"] = f"{WITHDRAWN_FILE} 格式不对：应为 {{\"subjects\": [...]}} 或列表"
        return out
    for i, it in enumerate(items):
        sid = it if isinstance(it, str) else (str(it.get("subject_id") or it.get("subject") or "")
                                              if isinstance(it, dict) else "")
        sid = sid.strip()
        if not sid:
            out["error"] = f"{WITHDRAWN_FILE} 第 {i + 1} 条没有 subject_id"
            return out
        out["ids"].add(sid.lower())
        out["names"].append(sid)
        k = norm_subject(sid)
        if k:
            out["keys"].add(k)
    return out


def withdrawn_match(reg: dict, subject_id) -> bool:
    """subject_id 在撤回名单里（不分大小写），或与名单里某个 ID 归一后相同（p7 / P07 / P-007 当同一人）。"""
    sid = str(subject_id or "").strip()
    if not sid or not reg:
        return False
    k = norm_subject(sid)
    return sid.lower() in reg.get("ids", ()) or bool(k and k in reg.get("keys", ()))
