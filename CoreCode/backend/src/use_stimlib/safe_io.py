"""采集日志的稳健写盘：CSV 追加重试 + 暂存文件兜底，JSON 原子写（接口约定 2.7）。

Windows 上实验员用 Excel 打开正在写的 CSV（想看看录没录上）时，Excel 会加写锁，
open(..., "a") 抛 PermissionError。写日志失败**绝不能中止实验**，所以：

  append_row   重试 3 次（每次隔 200 ms）；仍失败就写进 <name>.pending.csv 并返回 "pending"。
               该文件已经退到暂存后，下一次只试一次主文件（不再每行都在锁里睡 600 ms）；
               主文件恢复可写时，先把暂存的行按原顺序并回主文件、再删掉暂存文件。
  merge_pending 会话结束时再试一次并回。
  write_json_atomic  先写 <name>.tmp 再 os.replace；replace 被别的进程占用时同样重试。

暂存文件并回后删不掉（典型：实验员看到 write_warning 提示，又用 Excel 打开了 .pending.csv——
Excel 允许别人读、不允许删）时，**不能下次再整批并一遍**（会无限重复行）。做法：记下「前 N 行已并回」，
内存里一份，同时写旁注文件 <name>.pending.merged.json（后端重启后、或下一场跨会话汇总的 ratings.csv
也能接着跳过这 N 行）；以后只并第 N 行之后的新行，等能删掉时连同旁注一起删。
"""
import csv
import io
import json
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RETRIES = 3
RETRY_SLEEP_S = 0.2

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


def _write_rows(path: Path, header: list, rows: list) -> None:
    """一次 write 写完（先在内存里格式化好），尽量不留半批行。"""
    new = not path.exists() or path.stat().st_size == 0
    text = _format_rows(([header] if new and header else []) + list(rows))
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(text)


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


def write_json_atomic(path, obj, indent: int = 1) -> bool:
    """原子写 JSON：先写 .tmp 再 os.replace（进程中途死掉时 meta.json 不会只写一半）。失败返回 False。"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(obj, ensure_ascii=False, indent=indent)
    for i in range(RETRIES):
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            return True
        except OSError as e:
            if i + 1 < RETRIES:
                time.sleep(RETRY_SLEEP_S)
            else:
                logger.warning("写 %s 失败：%s", path, e)
    return False
