"""受试者撤回同意（v3 规格 §M）：把该受试者的数据移出（或删除），并记进撤回名单。

    python DataSet/MyDataSet/withdraw_subject.py --subject P07 --reason "本人申请撤回（2026-12-01 撤回书）"
    python DataSet/MyDataSet/withdraw_subject.py --subject P07 --reason "..." --delete      # 永久删除（不可恢复）

步骤（顺序固定，前一步失败就停；撤回一经记入名单就生效，之后的步骤失败可重跑同一条命令补做）：
  0. 预检：
     - 撤回名单 Capture/_withdrawn.json 存在却读不出 → 拒绝（不新建空名单：那会让以前的撤回全部失效）；
     - 近似 ID（审查 2026-11-26）：归一键（小写、按字母段 / 数字段切开、数字段去前导零、用 _ 连接：p7 / P07 / P-07 /
       P007 同键 p_7；P1-2 与 P12 不同键）
       与该受试者相同的 Capture 目录、AffectData 目录（目录名或 sessions.csv 的 subject_id）、ratings 行全部列出；
       有近似 ID 时不加 --include-similar 就停（什么都没改）——数据脚本、问卷录入、备份都按归一键把它们当同一人；
     - 后端有任何受试者正在跑实验（任一会话 status=running）→ 拒绝（--force 越过：确认后端没在跑）；
     - ratings.pending.merged.json 存在（暂存评分已并回但没删掉）→ 拒绝：此时改写 ratings.pending.csv 会让后端按旧的
       「前 N 行已并回」跳过别的受试者的行（审查 2026-11-26，以前会悄悄丢掉别人的评分）；
     - 要改的 ratings.csv 被别的程序以禁止写入的方式打开（典型：Excel）时在这里停，什么都没改。
  1. 把 Capture/<id>/（--include-similar 时连同近似 ID 的目录）整个改名移到 Capture/_withdrawn/<id>_<ms>/
     （同盘改名，原子；文件被占用时这一步就失败、已移的移回去、什么都没改）。
     以 "_" 开头的目录不是受试者，所有读取脚本与后端都不会再读到它。
  2. 追加 Capture/_withdrawn.json：{"subjects": [{subject_id, reason, ts_ms, mode, moved_to, sessions, ratings_removed,
     by, pending, aliases?, derived_pending}]}（pending = 还没做完的步骤 "ratings" / "delete"，全部做完后清空）。
     近似 ID 各记一条 {subject_id, alias_of: <主 ID>, ts_ms 同主条目, moved_to, sessions}，只读小写比较的读取端也能认出。
     写之前把旧名单复制成 _withdrawn.json.bak（审查 2026-11-26）。写不进去时把目录移回原处（什么都没改）。
     capture_io（qc_sessions / analyze_yield / prepare_trial_dataset / norm_stimuli）据此把该受试者按 withdrawn 跳过——
     即使以后从备份里把目录恢复回来也不会再被读进数据集。
  3. Stimulus/lib/ratings.csv（与 ratings.pending.csv，如果有）里删掉这些 ID 的行（subject_id 不分大小写）：
     先把原文件复制到 _withdrawn/<id>_<ms>/ratings.csv.before_withdraw，删掉的行另存 ratings_removed.csv，
     新文件先写 .tmp 再替换（被占用时重试），替换后重读核对行数。
     这一步失败（ratings.csv 被占用等）：删掉残留的 .tmp 后停下，撤回已生效（目录已移出、已记入名单）；关掉占用后
     **再运行同一条命令**补做——Capture/<id> 已不在、名单里有该受试者时，只补做第 3 步（与该条 mode=delete 时的第 4 步）。
     补做时 _withdrawn/<id>_<ms>/ 已被研究者删掉、或该条是 mode=delete：不重建该目录、不留 ratings 备份与删掉的行
     （不把撤回受试者的行写回磁盘），只从 ratings 里删行并打印删了多少。
     最后更新名单（pending / ratings_removed）失败时返回非 0：撤回已生效，再运行同一条命令只更新名单（或手工改该条）。
  4. --delete：再把 _withdrawn/<id>_<ms>/（含近似 ID 的目录）整个删掉（含第 3 步的 ratings 备份）。不加 --delete 时
     保留在那里，由研究者按伦理审查的规定决定何时删除。
  5. 打印需要重建 / 手动处理的派生产物（审查 2026-11-26：任何退出路径都打印，含失败、补做、dry-run；名单里有该条
     且已确认时记进该条的 derived_pending——没有要补做的重新核对只在加了 --yes 时记）：数据集（任意深度、meta.json 的 subjects / per_subject / splits 含该受试者）、
     CoreCode/backend/Eval/ 下（递归）提到该受试者的结果、模型权重目录（predict_checkpoints / checkpoints / Model）、
     AffectData/ 与 AffectCapture/（链路 A）、DeviceBackup/、演讲素材 public/presentation/*.json、QuestProScene/Logs、
     Stimulus/stimulus_norms.csv、备份目标（conf.ini [backup] targets）里的副本。

安全：不加 --yes 时要求输入受试者 ID 确认（非交互环境必须加 --yes）。--dry-run 只打印将要做的事。
审查 2026-11-26：撤回名单的每一次写入（含补做时只更新名单、derived_pending）都在确认之后；--dry-run、取消、
确认前被拒绝的路径不写任何文件（名单与 .bak 都不动）。
"""
import argparse
import configparser
import csv
import getpass
import glob
import json
import os
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
WITHDRAWN_FILE = "_withdrawn.json"
PENDING_MARKER = "ratings.pending.merged.json"     # 后端 safe_io._marker_path(ratings.pending.csv)
TEXT_EXTS = (".json", ".jsonl", ".csv", ".tsv", ".txt", ".md", ".log", ".yaml", ".yml", ".ini")
MAX_SCAN_BYTES = 64 << 20
RAW_TOP = {"Capture", "SimCapture", "Stimulus", "AffectData", "AffectCapture", "DeviceBackup", "__pycache__"}


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:          # 审查 2026-11-26：手工编辑存出的 BOM 不算坏
            return json.load(f)
    except (OSError, ValueError):
        return default


RETRIES = 3                 # os.replace 被别的进程占用时重试（同后端 safe_io）
RETRY_SLEEP_S = 0.2


def _write_tmp_replace(path, write, newline=None):
    """write(f) 写 <path>.tmp（flush + fsync）再 os.replace 到 path；替换被占用时重试。
    最终失败时删掉 .tmp 再抛 OSError（不留残留文件）。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline=newline) as f:
            write(f)
            f.flush()
            os.fsync(f.fileno())
        for i in range(RETRIES):
            try:
                os.replace(tmp, path)
                return
            except OSError:
                if i + 1 >= RETRIES:
                    raise
                time.sleep(RETRY_SLEEP_S)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path, obj):
    _write_tmp_replace(path, lambda f: json.dump(obj, f, ensure_ascii=False, indent=1))


def norm_subject(sid):
    """受试者 ID 归一键：小写 → 切成连续字母段 / 连续数字段（其它字符都是分隔符）→ 数字段去前导零（全零留 "0"）
    → 用 "_" 连接（p7 / P07 / P-007 / p_7 → "p_7"；P1-2 → "p_1_2" ≠ P12 → "p_12"，审查 2026-11-26：以前先删分隔符，
    P1-2 与 P12 被当成同一人）。与 capture_io._norm_subject、后端 safe_io.norm_subject / playback._norm_subject /
    compare._norm_subject 同一规则，改一处同步其余。"""
    toks = re.findall(r"[a-z]+|[0-9]+", str(sid or "").lower())
    return "_".join(t if t[0].isalpha() else (t.lstrip("0") or "0") for t in toks)


# ── 撤回名单（审查 2026-11-26：读不出就拒绝；写前留 .bak）───────────────
def load_registry(wpath):
    """→ ({"subjects": [...]}, 错误说明)。不存在 → 空名单、""；存在却读不出 / 格式不对 → (None, 说明)。"""
    if not os.path.exists(wpath):
        return {"subjects": []}, ""
    try:
        with open(wpath, encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"读不出：{e}"
    if isinstance(raw, list):
        raw = {"subjects": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("subjects"), list):
        return None, '格式不对：应为 {"subjects": [...]} 或列表'
    for i, it in enumerate(raw["subjects"]):
        sid = it if isinstance(it, str) else (str(it.get("subject_id") or it.get("subject") or "")
                                              if isinstance(it, dict) else "")
        if not sid.strip():
            return None, f"第 {i + 1} 条没有 subject_id"
    return raw, ""


def write_registry(wpath, cur):
    """写名单：先把现有的（能解析的）名单复制成 <name>.bak，再原子写。失败抛 OSError。"""
    if os.path.exists(wpath):
        _cur, err = load_registry(wpath)
        if not err:
            bak = wpath + ".bak"
            shutil.copy2(wpath, bak + ".tmp")
            os.replace(bak + ".tmp", bak)
    write_json_atomic(wpath, cur)


def find_entry(cur, subject):
    """名单里该受试者（不分大小写）最近的一条 dict 条目；没有为 None。"""
    items = (cur or {}).get("subjects") or []
    hits = [it for it in items if isinstance(it, dict)
            and str(it.get("subject_id") or "").lower() == subject.lower()]
    return hits[-1] if hits else None


def string_entry(cur, subject):
    """旧格式（只有 ID 字符串）的条目里有该受试者。"""
    return any(isinstance(it, str) and it.strip().lower() == subject.lower() for it in (cur or {}).get("subjects") or [])


def group_entries(cur, primary):
    """主条目 + 同一次撤回一并撤回的近似 ID 条目（alias_of == 主 ID 且 ts_ms 相同）。"""
    sid, ts = str(primary.get("subject_id") or ""), primary.get("ts_ms")
    al = [it for it in (cur or {}).get("subjects") or [] if isinstance(it, dict) and it is not primary
          and str(it.get("alias_of") or "") == sid and it.get("ts_ms") == ts]
    return [primary] + al


def update_entries(wpath, changes):
    """changes = [(entry, {字段: 值})]：把名单里与各 entry 同一条（subject_id + ts_ms）的条目改为字段，一次写回
    → 错误说明（成功为 ""）。名单读不出时不写（不能拿内存里的旧版本覆盖别人改过的名单）。"""
    cur, err = load_registry(wpath)
    if err:
        return f"{WITHDRAWN_FILE} {err}"
    items = cur["subjects"]
    found = []
    for entry, fields in changes:
        hit = next((it for it in items if isinstance(it, dict) and it.get("subject_id") == entry.get("subject_id")
                    and it.get("ts_ms") == entry.get("ts_ms")), None)
        if hit is None:
            return f"{WITHDRAWN_FILE} 里找不到 {entry.get('subject_id')} 这一条"
        found.append((hit, entry, fields))
    for hit, _entry, fields in found:
        hit.update(fields)
    try:
        write_registry(wpath, cur)
    except OSError as e:
        return str(e)
    for _hit, entry, fields in found:
        entry.update(fields)
    return ""


def update_entry(wpath, entry, **fields):
    return update_entries(wpath, [(entry, fields)])


# ── Capture / ratings ──────────────────────────────────────────────
def find_subject_dir(root, subject):
    """不分大小写找 Capture/<subject>（NTFS 上 P07 / p07 是同一目录）→ 实际目录名或 None。"""
    try:
        names = os.listdir(root)
    except OSError:
        return None
    hit = [n for n in names if n.lower() == subject.lower() and os.path.isdir(os.path.join(root, n))]
    return hit[0] if hit else None


def _ids_lower(ids):
    return {ids.lower()} if isinstance(ids, str) else {str(i).lower() for i in ids}


def _read_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def filter_ratings(path, ids):
    """ids（一个 ID 或一组 ID，不分大小写）→ (header, kept_rows, removed_rows)；文件不存在返回 (None, [], [])。"""
    if not os.path.exists(path):
        return None, [], []
    rows = _read_rows(path)
    if not rows:
        return [], [], []
    header, body = rows[0], rows[1:]
    try:
        k = header.index("subject_id")
    except ValueError:
        raise SystemExit(f"[错误] {path} 没有 subject_id 列，没法按受试者删行（没有改任何文件以外的东西）")
    low = _ids_lower(ids)
    keep = [r for r in body if not (len(r) > k and r[k].strip().lower() in low)]
    removed = [r for r in body if len(r) > k and r[k].strip().lower() in low]
    return header, keep, removed


def write_rows(path, header, rows):
    def _w(f):
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    _write_tmp_replace(path, _w, newline="")


def locked_reason(path):
    """文件被别的程序以禁止写入的方式打开（典型：Excel）→ 错误说明；能写 / 不存在 → ""。

    只能查出禁止写入的占用；允许写但不允许删除 / 替换的占用（别的脚本开着读）要到替换时才知道（clean_ratings 兜住）。
    """
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r+b"):
            return ""
    except OSError as e:
        return str(e)


def clean_ratings(paths, ids, dest, keep_copy=True):
    """从 ratings.csv / ratings.pending.csv 删掉 ids 的行（第 3 步）。

    每个文件：keep_copy 时原文件备份到 dest/<name>.before_withdraw，删掉的行另存 dest/<name 去 .csv>_removed.csv；
    keep_copy=False（补做时撤回目录已被删除 / 该条 mode=delete）不建 dest、不留任何副本（不把撤回受试者的行写回磁盘）。
    新文件先写 .tmp 再替换，替换后重读核对。→ (删掉的行数, 错误说明)；错误说明非空 = 没做完（.tmp 已删）。
    """
    n = 0
    for p in paths:
        name = os.path.basename(p)
        bak = os.path.join(dest, name + ".before_withdraw")
        try:
            # 现在才读（移动目录期间后端可能又追加了行——正常不会，已确认没有在跑的会话）
            header, keep, removed = filter_ratings(p, ids)
            if header is None or not removed:
                continue
            if keep_copy:
                os.makedirs(dest, exist_ok=True)
                shutil.copy2(p, bak)
                with open(os.path.join(dest, name.replace(".csv", "_removed.csv")), "w", encoding="utf-8",
                          newline="") as f:
                    w = csv.writer(f)
                    w.writerow(header)
                    w.writerows(removed)
            write_rows(p, header, keep)
        except OSError as e:
            return n, f"{p} 改写失败（被 Excel 等占用？），该文件没改：{e}"
        h3, k3, r3 = filter_ratings(p, ids)
        if r3 or len(k3) != len(keep):
            return n, (f"{p} 改写后核对不一致（剩 {len(r3)} 行该受试者 / 行数 {len(k3)} ≠ {len(keep)}）："
                       + (f"原文件在 {bak}，请手工恢复后重试" if keep_copy
                          else "没有留原文件副本（撤回目录已删除 / mode=delete），请人工核对该文件"))
        print(f"      {name}：删掉 {len(removed)} 行，剩 {len(k3)} 行（已核对"
              + ("" if keep_copy else "；没有留原文件与删掉的行的副本") + "）")
        n += len(removed)
    return n, ""


def remove_tree(dest):
    """永久删除 dest（只读文件先改可写）→ 删干净了吗。"""
    def _onerr(func, path, _exc):
        try:
            os.chmod(path, 0o666)
            func(path)
        except OSError:
            pass
    shutil.rmtree(dest, onerror=_onerr)
    return not os.path.exists(dest)


def confirm(args, real):
    """--dry-run / --yes / 交互输入受试者 ID 确认 → None（继续）或返回码。"""
    if args.dry_run:
        print("\n[dry-run] 没有改任何文件")
        return 0
    if args.yes:
        return None
    if not sys.stdin or not sys.stdin.isatty():
        print("[错误] 非交互环境：确认无误后加 --yes", file=sys.stderr)
        return 2
    try:
        answer = input(f"输入受试者 ID「{real}」确认：").strip()
    except EOFError:                  # Windows 上 NUL 也算 tty：读到 EOF 按非交互处理
        print("\n[错误] 读不到确认输入（非交互环境）：确认无误后加 --yes", file=sys.stderr)
        return 2
    if answer != real:
        print("[取消] 没有改任何文件")
        return 1
    return None


# ── 预检（审查 2026-11-26）──────────────────────────────────────────
def running_sessions(root):
    """Capture 下任一受试者 status=running 的会话（「受试者/会话」）：后端可能正在跑实验、正在追加 ratings。"""
    out = []
    for mp in glob.glob(os.path.join(root, "*", "*", "meta.json")):
        subj = os.path.basename(os.path.dirname(os.path.dirname(mp)))
        if subj.startswith("_"):
            continue
        m = read_json(mp, {})
        if isinstance(m, dict) and m.get("status") == "running":
            out.append(f"{subj}/{os.path.basename(os.path.dirname(mp))}")
    return sorted(out)


def check_running(args, root):
    """有在跑的会话（任何受试者）→ 返回码；没有 / --force → None。"""
    running = running_sessions(root)
    if running and not args.force:
        print(f"[错误] 有 status=running 的会话 {running[:5]}{'…' if len(running) > 5 else ''}：实验可能正在进行，"
              "后端会同时追加 ratings.csv（改写时别人的行会丢）。实验结束后再撤回；确认后端没在跑（崩溃遗留的 running）"
              "再加 --force。没有改任何文件", file=sys.stderr)
        return 1
    if running:
        print(f"[警告] --force：忽略 status=running 的会话 {running[:5]}")
    return None


def check_pending_marker(stim_dir):
    """ratings.pending.merged.json 存在 → 返回码；否则 None。

    该旁注 = ratings.pending.csv 的前 N 行已并回 ratings.csv（暂存文件当时被占用删不掉），后端（内存里也有一份）以后只并
    第 N 行之后的行。这时改写 ratings.pending.csv（删掉撤回受试者的行）会让 N 对不上，别的受试者的评分被跳过或重复。
    """
    lib = os.path.join(stim_dir, "lib")
    marker = os.path.join(lib, PENDING_MARKER)
    if not os.path.exists(marker):
        return None
    pend = os.path.join(lib, "ratings.pending.csv")
    if os.path.exists(pend):
        print(f"[错误] {marker} 存在：ratings.pending.csv 的一部分行已并回 ratings.csv 但暂存文件没删掉。现在改写它会让后端"
              "跳过 / 重复别的受试者的评分。先关掉打开 ratings.pending.csv 的程序（Excel 等），等后端下次写评分时自动清理"
              "（或停掉后端后核对：旁注说的前 N 行确实都在 ratings.csv 里，再删掉 ratings.pending.csv 与旁注），然后重跑。"
              "没有改任何文件", file=sys.stderr)
    else:
        print(f"[错误] {marker} 存在但 ratings.pending.csv 已不在：旁注是残留的。确认后删掉旁注再重跑。没有改任何文件",
              file=sys.stderr)
    return 1


# ── 近似 ID（审查 2026-11-26）──────────────────────────────────────
def similar_items(root, affect_dir, rating_paths, subject):
    """与 subject 归一键相同的数据 → {key, capture: [目录名], ratings: {ID: 行数}, affect_exact: [(目录, ID)],
    affect_similar: [(目录, ID)]}。capture / ratings / affect_similar 只收写法不同（不分大小写比较）的 ID。"""
    key, low = norm_subject(subject), subject.lower()
    out = {"key": key, "capture": [], "ratings": {}, "affect_exact": [], "affect_similar": []}
    if not key:
        return out
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    out["capture"] = [n for n in names if not n.startswith("_") and os.path.isdir(os.path.join(root, n))
                      and n.lower() != low and norm_subject(n) == key]
    for p in rating_paths:
        if not os.path.exists(p):
            continue
        rows = _read_rows(p)
        if not rows or "subject_id" not in rows[0]:
            continue
        k = rows[0].index("subject_id")
        for r in rows[1:]:
            v = r[k].strip() if len(r) > k else ""
            if v and v.lower() != low and norm_subject(v) == key:
                out["ratings"][v] = out["ratings"].get(v, 0) + 1
    try:
        adirs = sorted(d for d in os.listdir(affect_dir) if os.path.isdir(os.path.join(affect_dir, d)))
    except OSError:
        adirs = []
    for d in adirs:
        ids = {d}
        try:
            with open(os.path.join(affect_dir, d, "sessions.csv"), encoding="utf-8-sig", newline="") as f:
                ids |= {(r.get("subject_id") or "").strip() for r in csv.DictReader(f)}
        except (OSError, csv.Error):
            pass
        for i in sorted(x for x in ids if x):
            if norm_subject(i) == key:
                (out["affect_exact"] if i.lower() == low else out["affect_similar"]).append((d, i))
    return out


def print_similar(sim, subject, root):
    print(f"\n与 {subject} 归一后相同（键 {sim['key']}）的其他数据：")
    for n in sim["capture"]:
        try:
            k = sum(1 for d in os.listdir(os.path.join(root, n)) if os.path.isdir(os.path.join(root, n, d)))
        except OSError:
            k = "?"
        print(f"  Capture 目录   {n}（{k} 场会话）")
    for v, c in sorted(sim["ratings"].items()):
        print(f"  ratings 行     subject_id={v}（{c} 行）")
    for d, i in sim["affect_similar"]:
        print(f"  AffectData     {d}/" + ("" if d == i else f"（sessions.csv subject_id={i}）"))


def has_similar(sim):
    return bool(sim["capture"] or sim["ratings"] or sim["affect_similar"])


# ── 补做 ─────────────────────────────────────────────────────────────
def resume(args, ctx, cur, ent, paths, sim):
    """Capture/<id> 已不在、名单里有该受试者：补做上次没做完的第 3 步（ratings）与 mode=delete 时的第 4 步。"""
    root, wpath = ctx["root"], ctx["wpath"]
    if ent.get("alias_of"):
        prim = next((it for it in cur["subjects"] if isinstance(it, dict)
                     and str(it.get("subject_id") or "") == str(ent["alias_of"]) and it.get("ts_ms") == ent.get("ts_ms")),
                    None)
        if prim is None:
            print(f"[错误] {ent.get('subject_id')} 是 {ent['alias_of']} 那次撤回的近似 ID，但名单里找不到那一条：请人工核对",
                  file=sys.stderr)
            return 1
        print(f"{ent.get('subject_id')} 是 {prim.get('subject_id')} 那次撤回一并撤回的近似 ID：按那一条补做")
        ent = prim
    group = group_entries(cur, ent)
    sid = str(ent.get("subject_id") or args.subject)
    ids = [str(e.get("subject_id") or "") for e in group]
    ctx["ids"], ctx["entry"] = ids, ent
    ts = ent.get("ts_ms")
    wd_dir = os.path.join(root, "_withdrawn")
    dests = []
    for e in group:
        e_sid = str(e.get("subject_id") or "")
        rel = str(e.get("moved_to") or "") or (os.path.join("_withdrawn", f"{e_sid}_{ts}") if e is ent else "")
        if not rel:
            continue
        d = os.path.abspath(os.path.join(root, rel))
        if not SAFE_ID.match(e_sid) or os.path.normcase(os.path.dirname(d)) != os.path.normcase(wd_dir):
            print(f"[错误] {WITHDRAWN_FILE} 里 {e_sid!r} 这一条的 moved_to={rel!r} 不在 {wd_dir} 下：不补做，请人工核对",
                  file=sys.stderr)
            return 1
        dests.append((e, d))
    dest = dests[0][1] if dests and dests[0][0] is ent else os.path.join(wd_dir, f"{sid}_{ts}")
    ctx["dest_dirs"] = [d for _e, d in dests]
    back = [n for n in sim["capture"] if n.lower() not in {i.lower() for i in ids}]
    if back:
        print(f"[警告] 名单里已有 {sid} 的撤回，但 Capture 下又有归一后相同的目录 {back}（从备份恢复回来 / 用近似 ID 新建的？）。"
              f"数据脚本、备份已按撤回跳过它们；确认是同一人后另行运行 --subject {back[0]} --include-similar 撤回",
              file=sys.stderr)
    n_left = sum(len(filter_ratings(p, ids)[2]) for p in paths)
    is_delete = ent.get("mode") == "delete"
    existing = [(e, d) for e, d in dests if os.path.isdir(d)]
    dest_exists = os.path.isdir(dest)
    pending = ent.get("pending") if isinstance(ent.get("pending"), list) else []
    mv_hint = '、moved_to 改为 ""' if is_delete else ""
    if not n_left and not (is_delete and existing):
        if pending:
            # 上次数据都处理完了、只是最后更新名单失败（或研究者已手工删掉 ratings 行 / 撤回目录）：只更新名单
            changes = [(ent, {"pending": []})]
            if is_delete:
                changes = [(e, {"moved_to": ""} if e is not ent else {"pending": [], "moved_to": ""})
                           for e in group if e is ent or e.get("moved_to")]
            print(f"补做 {sid} 的撤回：数据都已处理完（ratings 里已没有这些 ID 的行{'，撤回目录已不在' if is_delete else ''}），"
                  f"只差更新名单：把 {WITHDRAWN_FILE} 里该条的 pending {pending} 清空"
                  + ('，moved_to 改为 ""' if is_delete else ""))
            # 审查 2026-11-26：以前这里在 confirm() 之前就写名单——--dry-run、取消、非交互被拒时也改了名单、轮换了 .bak
            rc = confirm(args, sid)
            if rc is not None:
                return rc
            ctx["confirmed"] = True
            werr = update_entries(wpath, changes)
            if werr:
                print(f"[错误] {sid}：ratings 里已没有这些 ID 的行{'、撤回目录已不在' if is_delete else ''}，"
                      f"但更新 {WITHDRAWN_FILE} 失败：{werr}\n       关掉占用后再运行同一条命令（或手工把该条的 pending "
                      f"改为 []{mv_hint}）", file=sys.stderr)
                return 1
            print(f"[完成] {sid}：没有要删的数据了（ratings 里已没有这些 ID 的行"
                  f"{'，撤回目录已不在' if is_delete else ''}），已把 {WITHDRAWN_FILE} 里该条的 pending "
                  f"{pending} 清空（ratings_removed 保持 {ent.get('ratings_removed')}）")
            return 0
        print(f"[错误] {os.path.join(root, args.subject)} 不存在：{sid} 已撤回（{ent.get('ts') or ts}，见 {WITHDRAWN_FILE}），"
              f"ratings 里也没有这些 ID 的行，没有要补做的（派生产物清单见下）", file=sys.stderr)
        # 审查 2026-11-26：重新核对派生产物时只有加了 --yes（= 事先确认）才把清单记进名单；否则只打印、不写名单
        if args.yes and not args.dry_run:
            ctx["confirmed"] = True
        return 1
    # 撤回目录已被研究者删掉 / 该条 mode=delete：不建目录、不留 ratings 备份与删掉的行（不把撤回受试者的行写回磁盘）
    keep_copy = dest_exists and not is_delete
    no_copy_why = "该条 mode=delete" if is_delete else f"{dest} 已被删除"
    print(f"补做 {sid} 的撤回（{ent.get('ts') or ts} 已移出并记入 {WITHDRAWN_FILE}；上次没做完：{pending or '?'}）"
          + (f"；一并撤回的近似 ID：{ids[1:]}" if len(ids) > 1 else ""))
    if n_left:
        print(f"  3. 从 ratings.csv / ratings.pending.csv 删掉 {n_left} 行"
              + (f"（原文件备份到 {dest}）" if keep_copy else f"（不留备份与删掉的行的副本：{no_copy_why}）"))
    if is_delete:
        for _e, d in existing:
            print(f"  4. **永久删除** {d}（不可恢复）")
    if args.delete and not is_delete:
        print(f"  [提醒] 这次撤回当初是 mode=move：本脚本不再删除已移出的数据（按伦理审查规定的期限直接删除 {dest}）")
    if n_left:
        rc = check_running(args, root)
        if rc is None:
            rc = check_pending_marker(ctx["stim_dir"])
        if rc is not None:
            return rc
    rc = confirm(args, sid)
    if rc is not None:
        return rc
    ctx["confirmed"] = True              # 审查 2026-11-26：之后才允许写名单（含 report_derived 的 derived_pending）
    n, err = clean_ratings(paths, ids, dest, keep_copy=keep_copy)
    prev = ent.get("ratings_removed")
    removed_total = (prev if isinstance(prev, int) else 0) + n
    if err:
        update_entry(wpath, ent, ratings_removed=removed_total)
        print(f"[错误] {err}\n       关掉占用后再运行同一条命令补做", file=sys.stderr)
        return 1
    if n_left:
        print(f"[3/4] ratings：删掉 {n} 行" + ("" if keep_copy else f"（没有留副本：{no_copy_why}）"))
    changes = [(ent, {"ratings_removed": removed_total, "pending": []})]
    if is_delete:
        for e, d in existing:
            if not remove_tree(d):
                update_entry(wpath, ent, ratings_removed=removed_total, pending=["delete"])
                print(f"[错误] {d} 没删干净（文件被占用？），关掉占用后再运行同一条命令（或手动删除）", file=sys.stderr)
                return 1
            print(f"[4/4] 已永久删除 {d}")
        changes = [(e, {"moved_to": ""} if e is not ent else {"ratings_removed": removed_total, "pending": [],
                                                               "moved_to": ""})
                   for e in group if e is ent or e.get("moved_to")]
    werr = update_entries(wpath, changes)
    if werr:
        print(f"[错误] 数据已处理完（ratings 删掉 {n} 行{'，撤回目录已删除' if is_delete else ''}），但更新 {WITHDRAWN_FILE} "
              f"里该条失败：{werr}\n       撤回本身已生效（名单里有该受试者，读取脚本都会跳过）。关掉占用后再运行同一条命令"
              f"（只更新名单），或手工把该条的 pending 改为 []、ratings_removed 改为 {removed_total}"
              f"{mv_hint}", file=sys.stderr)
        return 1
    print(f"[完成] {sid} 的撤回已补做完")
    return 0


# ── 派生产物清单（审查 2026-11-26：任意深度的数据集、Eval 子目录、模型、链路 A、设备备份、演讲素材、Logs）──
def backup_targets(conf_path):
    """conf.ini [backup] targets（分号分隔）→ 路径列表。只读这一项。"""
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(conf_path, encoding="utf-8-sig")
    except (OSError, configparser.Error):
        return []
    raw = cp.get("backup", "targets", fallback="") if cp.has_section("backup") else ""
    return [t.strip() for t in raw.split(";") if t.strip()]


def subject_regex(ids):
    """匹配这些 ID 及其近似写法（P07 / p-007 / P_7 …）的正则（前后不是字母数字）。只有数字的键只按原 ID 精确匹配
    （否则任何单独的数字都会命中）。"""
    alts = {re.escape(str(i)) for i in ids if str(i)}
    for i in ids:
        k = norm_subject(i)
        if not k or not re.search(r"[a-z]", k):
            continue
        parts = re.findall(r"[a-z]+|\d+", k)
        alts.add(r"[-_. ]?".join(("0*" + p) if p.isdigit() else re.escape(p) for p in parts))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(sorted(alts)) + r")(?![A-Za-z0-9])", re.I)


def _id_match(name, ids):
    low = {str(i).lower() for i in ids}
    keys = {norm_subject(i) for i in ids if norm_subject(i)}
    return str(name).lower() in low or (norm_subject(name) in keys and bool(norm_subject(name)))


def scan_text(root, rx, skip_top=()):
    """root 下（递归）文件名 / 路径或文本内容提到该受试者的文件（相对路径）。"""
    hits = []
    if not os.path.isdir(root):
        return hits
    for dirpath, dirs, files in os.walk(root):
        if os.path.normcase(dirpath) == os.path.normcase(root):
            dirs[:] = [d for d in dirs if d not in skip_top]
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fn in files:
            p = os.path.join(dirpath, fn)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if rx.search(rel):
                hits.append(rel)
                continue
            if not fn.lower().endswith(TEXT_EXTS):
                continue
            try:
                if os.path.getsize(p) > MAX_SCAN_BYTES:
                    continue
                with open(p, encoding="utf-8", errors="ignore") as f:
                    if rx.search(f.read()):
                        hits.append(rel)
            except OSError:
                pass
    return hits


def _nonempty(d):
    for _dp, _ds, fs in os.walk(d):
        if fs:
            return True
    return False


def _fmt_hits(hits, n=6):
    return ", ".join(hits[:n]) + (f" 等 {len(hits)} 个" if len(hits) > n else "")


def dataset_names(m):
    """数据集 meta.json 里的受试者：subjects（列表）、per_subject（键）、splits（{split: [受试者]}，时间轴数据集）。"""
    out = []
    if not isinstance(m, dict):
        return out
    if isinstance(m.get("subjects"), list):
        out += [str(x) for x in m["subjects"]]
    if isinstance(m.get("per_subject"), dict):
        out += [str(x) for x in m["per_subject"]]
    if isinstance(m.get("splits"), dict):
        for v in m["splits"].values():
            if isinstance(v, list):
                out += [str(x) for x in v]
    return out


def derived_artifacts(ids, root, stim_dir, conf_path, affect_dir, dest_dirs=()):
    """需要重建 / 手动处理的派生产物（只列出，不改）→ [{kind, path, action}]。ids 含近似 ID。"""
    out = []
    rx = subject_regex(ids)

    def add(kind, path, action):
        out.append({"kind": kind, "path": path, "action": action})

    # 数据集：MyDataSet 下任意深度的 meta.json（原始数据目录除外）
    for dirpath, dirs, files in os.walk(HERE):
        if os.path.normcase(dirpath) == os.path.normcase(HERE):
            dirs[:] = [d for d in dirs if d not in RAW_TOP]
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        if "meta.json" in files:
            names = dataset_names(read_json(os.path.join(dirpath, "meta.json"), {}))
            hit = sorted({n for n in names if _id_match(n, ids)})
            if hit:
                add("dataset", dirpath, f"数据集含 {', '.join(hit)} → 重跑 prepare_trial_dataset.py / "
                                        "prepare_timeline_dataset.py（或删掉该目录）")
    ev = os.path.join(REPO, "CoreCode", "backend", "Eval")
    hits = scan_text(ev, rx)
    if hits:
        add("eval", ev, f"{_fmt_hits(hits)} 提到该受试者 → 重跑 analyze_yield.py / train_trial.py，删掉旧结果")
    for sub in ("predict_checkpoints", "checkpoints", "Model"):
        d = os.path.join(REPO, "CoreCode", "backend", sub)
        if not os.path.isdir(d) or not _nonempty(d):
            continue
        hits = scan_text(d, rx)
        if hits:
            add("model", d, f"{_fmt_hits(hits)} 提到该受试者 → 用重建后的数据集重新训练，删掉旧权重")
        else:
            add("model", d, "目录里有模型权重（看不出用没用过该受试者）：核对训练记录，用含该受试者的数据训练过的要"
                            "重新训练并删掉旧权重")
    sim = similar_items(root, affect_dir, (), ids[0])
    for d, i in sim["affect_exact"] + sim["affect_similar"]:
        add("affect", os.path.join(affect_dir, d),
            f"链路 A 原始数据（{'目录名' if d == i else 'sessions.csv subject_id=' + i}）→ 手动删除或移到 "
            "Capture/_withdrawn/ 隔离（export_affect_timeline.py 已按撤回名单跳过它）")
    ac = os.path.join(HERE, "AffectCapture")
    for n in (sorted(os.listdir(ac)) if os.path.isdir(ac) else []):
        if os.path.isdir(os.path.join(ac, n)) and _id_match(n, ids):
            add("affect", os.path.join(ac, n), "链路 A 导出的会话 → 删除")
    db = os.path.join(HERE, "DeviceBackup")
    if os.path.isdir(db) and _nonempty(db):
        hits = scan_text(db, rx)
        add("device_backup", db, (f"{_fmt_hits(hits)} 提到该受试者 → 删除" if hits else
                                  "头显 App 数据备份（看不出有没有该受试者）：核对后删掉含该受试者的部分"))
    pres = os.path.join(REPO, "CoreCode", "frontend", "public", "presentation")
    hits = [h for h in scan_text(pres, rx) if h.lower().endswith(".json")]
    if hits:
        add("presentation", pres, f"{_fmt_hits(hits)} 用了该受试者的数据（tools/build_presentation_assets.py 生成）→ "
                                  "换别的受试者重新生成或删掉")
    logs = os.path.join(REPO, "QuestProScene", "Logs")
    hits = scan_text(logs, rx)
    if hits:
        add("logs", logs, f"{_fmt_hits(hits)} 提到该受试者 → 删除或抹掉该受试者 ID")
    norms = os.path.join(stim_dir, "stimulus_norms.csv")
    if os.path.exists(norms):
        add("norms", norms, "重跑 norm_stimuli.py（若该受试者参加过常模评定）")
    for d in dest_dirs:
        if os.path.isdir(d):
            add("quarantine", d, "撤回数据的隔离保存（mode=move）→ 按伦理审查规定的期限直接删除该目录")
    for t in backup_targets(conf_path):
        cap = os.path.join(t, "M1Research", "DataSet", "MyDataSet", "Capture")
        add("backup", t, f"手动删除 {cap} 下 {' / '.join(ids)} 的目录（及 .prev / .conflict-* 副本），并用新的 "
                         f"Stimulus/lib/ratings.csv 覆盖 {os.path.join(t, 'M1Research', 'DataSet', 'MyDataSet', 'Stimulus', 'lib', 'ratings.csv')}"
                         "（备份只增不删；后端备份每次运行都会报告目标端还留着的撤回数据）")
    if not backup_targets(conf_path):
        add("backup", "(conf.ini 没配 [backup] targets)", "如果手动拷过 Capture，记得也删掉那份")
    add("note", "头显", "不存受试者数据（只缓存刺激），无需处理")
    return out


def report_derived(ctx):
    """第 5 步：打印派生产物清单；名单里有该条、且已确认（ctx.confirmed）时记进 derived_pending（每条路径都会调用：
    成功、失败、补做、dry-run）。审查 2026-11-26：以前补做路径在确认之前被拒绝 / 取消（打印「没有改任何文件」）时
    这里照样写名单、轮换 .bak；现在没确认、--dry-run 都只打印。"""
    ids = ctx.get("ids")
    if not ids:
        return
    try:
        items = derived_artifacts(ids, ctx["root"], ctx["stim_dir"], ctx["conf"], ctx["affect_dir"],
                                  ctx.get("dest_dirs") or ())
    except Exception as e:                      # noqa: BLE001 —— 清单出错不能盖掉撤回本身的结果
        print(f"\n[警告] 列派生产物时出错：{type(e).__name__}: {e}（撤回本身不受影响；请按 SOP 手工核对）", file=sys.stderr)
        return
    ent = ctx.get("entry")
    head = "（撤回已生效，照样要处理）" if ent else "（还没撤回 / dry-run：撤回后要处理）"
    print(f"\n需要重建 / 手动处理的派生产物{head}：")
    for it in items:
        print(f"  - [{it['kind']}] {it['path']}：{it['action']}")
    if ent and ctx.get("confirmed") and not ctx.get("dry_run"):
        pend = [it for it in items if it["kind"] != "note"]
        werr = update_entry(ctx["wpath"], ent, derived_pending=pend, derived_checked_ms=int(time.time() * 1000))
        if werr:
            print(f"[警告] 派生产物清单没记进 {WITHDRAWN_FILE}（{werr}）：照上面的清单手工处理", file=sys.stderr)
        else:
            print(f"（已记入 {WITHDRAWN_FILE} 该条的 derived_pending；处理完再运行同一条命令可重新核对）")


# ── 主流程 ───────────────────────────────────────────────────────────
def _move_back(moved):
    """把已移走的目录移回去 → 移不回去的 [(原路径, 现路径, 错误)]。"""
    bad = []
    for src, dst in reversed(moved):
        try:
            os.rename(dst, src)
        except OSError as e:
            bad.append((src, dst, e))
    return bad


def run(args, ctx):
    subject = args.subject.strip()
    if not SAFE_ID.match(subject):
        print(f"[错误] 受试者 ID 只能是字母数字 _ . -，且不以 _ / . 开头：{subject!r}", file=sys.stderr)
        return 2
    root = os.path.abspath(args.root)
    stim_dir = os.path.abspath(args.stimulus_dir)
    wpath = os.path.join(root, WITHDRAWN_FILE)
    ctx.update(root=root, wpath=wpath, stim_dir=stim_dir, conf=args.conf, affect_dir=os.path.abspath(args.affect_dir),
               dry_run=args.dry_run)
    ratings = os.path.join(stim_dir, "lib", "ratings.csv")
    pend = os.path.join(stim_dir, "lib", "ratings.pending.csv")
    paths = (ratings, pend)

    # 名单读不出 → 拒绝（以前会另存 .unreadable_* 后新建空名单 = 以前的撤回全部失效）
    cur, rerr = load_registry(wpath)
    if rerr:
        print(f"[错误] 撤回名单 {wpath} {rerr}\n       先修好它（上一版在 {WITHDRAWN_FILE}.bak，如果有）再运行。"
              "没有改任何文件", file=sys.stderr)
        return 2
    real = find_subject_dir(root, subject)
    sim = similar_items(root, ctx["affect_dir"], paths, real or subject)
    if real is None:
        ent = find_entry(cur, subject)
        if ent is None:
            if string_entry(cur, subject):
                print(f"[错误] {subject} 已在撤回名单里（旧格式条目，没有可补做的步骤）", file=sys.stderr)
                ctx["ids"] = [subject]
                return 1
            print(f"[错误] {os.path.join(root, subject)} 不存在（ID 写错了？已经撤回过？看 {WITHDRAWN_FILE}）",
                  file=sys.stderr)
            if has_similar(sim):
                print_similar(sim, subject, root)
                print("要撤回的是上面的某个 ID？用 --subject <该 ID> 运行", file=sys.stderr)
            return 1
        return resume(args, ctx, cur, ent, paths, sim)      # 上次撤回没做完（ratings 被占用等）：补做
    ctx["ids"] = [real]
    old = find_entry(cur, real)
    if old is not None:
        print(f"[提醒] 名单里已有 {real} 的撤回记录（{old.get('ts') or old.get('ts_ms')}），Capture 下又有该目录"
              "（从备份恢复回来？）：按新的一次撤回处理")

    # 近似 ID：必须明确一并撤回，否则停
    if has_similar(sim):
        print_similar(sim, real, root)
        if not args.include_similar:
            print(f"\n[错误] 有与 {real} 归一后相同的 ID（p7 / P07 / P-007 这类写法）。数据脚本、问卷录入、备份都把它们当同一人，"
                  "只撤回其中一个会留下没撤回的副本。\n       确认是同一人 → 加 --include-similar 一并撤回；"
                  "确实是不同的人 → 先把其中一个改成归一后不相同的 ID 再撤回。没有改任何文件", file=sys.stderr)
            return 1
    group_dirs = [real] + (sim["capture"] if args.include_similar else [])
    lows = {n.lower() for n in group_dirs}
    extra_ids = []
    if args.include_similar:
        for i in list(sim["ratings"]) + [i for _d, i in sim["affect_similar"]]:
            if i.lower() not in lows:
                lows.add(i.lower())
                extra_ids.append(i)
    ids = group_dirs + extra_ids
    ctx["ids"] = ids
    bad = [n for n in group_dirs if not SAFE_ID.match(n)]
    if bad:
        print(f"[错误] 近似 ID 目录名 {bad} 含不允许的字符：请人工处理。没有改任何文件", file=sys.stderr)
        return 1

    rc = check_running(args, root)
    if rc is None:
        rc = check_pending_marker(stim_dir)
    if rc is not None:
        return rc
    ts = int(time.time() * 1000)
    moves = []                       # [(受试者目录名, 源, dest_rel, dest, 会话列表)]
    for n in group_dirs:
        sdir = os.path.join(root, n)
        sessions = sorted(d for d in os.listdir(sdir) if os.path.isdir(os.path.join(sdir, d)))
        dest_rel = os.path.join("_withdrawn", f"{n}_{ts}")
        moves.append((n, sdir, dest_rel, os.path.join(root, dest_rel), sessions))
    dest = moves[0][3]
    ctx["dest_dirs"] = [m[3] for m in moves]
    plan = {p: filter_ratings(p, ids) for p in paths}
    n_removed = sum(len(v[2]) for v in plan.values())

    print(f"撤回受试者 {real}" + (f"（一并撤回近似 ID {ids[1:]}）" if len(ids) > 1 else "") + "：")
    for n, sdir, _rel, d, sessions in moves:
        print(f"  1. 移动 {sdir} → {d}（{len(sessions)} 场会话 {sessions}）")
    print(f"  2. 追加 {wpath}（原因：{args.reason}；写前留 {WITHDRAWN_FILE}.bak）")
    print(f"  3. 从 ratings.csv{' / ratings.pending.csv' if os.path.exists(pend) else ''} 删掉 {n_removed} 行"
          f"（subject_id ∈ {ids}；原文件备份到 {dest}{os.sep}ratings.csv.before_withdraw）")
    if args.delete:
        for _n, _s, _r, d, _ss in moves:
            print(f"  4. **永久删除** {d}（含 ratings 备份；不可恢复）")
    rc = confirm(args, real)
    if rc is not None:
        return rc
    ctx["confirmed"] = True              # 审查 2026-11-26：之后才允许写名单

    # 0. 预检：ratings.csv 被 Excel 等禁止写入地打开着 → 现在就停（不然目录移走后第 3 步才失败）
    for p, (_h, _k, removed) in plan.items():
        why = locked_reason(p) if removed else ""
        if why:
            print(f"[错误] {p} 被占用（Excel 等打开着？关掉后重试）：{why}\n       没有改任何文件", file=sys.stderr)
            return 1

    # 1. 改名移出（原子；被占用时在这里失败，已移的移回去，什么都没改）
    os.makedirs(os.path.join(root, "_withdrawn"), exist_ok=True)
    moved = []
    for n, sdir, _rel, d, _ss in moves:
        try:
            os.rename(sdir, d)
            moved.append((sdir, d))
        except OSError as e:
            left = _move_back(moved)
            print(f"[错误] 移动 {sdir} 失败（文件被占用？关掉 Excel / 资源管理器预览后重试）：{e}\n"
                  + ("       已把先移走的目录移回原处，没有改任何文件" if not left else
                     f"       先移走的目录有的移不回去：{[(a, b) for a, b, _e in left]}——请手工移回"), file=sys.stderr)
            return 1
    print(f"[1/4] 已移到 {', '.join(m[3] for m in moves)}")

    # 2. 撤回名单（紧接着移动：后面的步骤失败也已记下撤回；写不进去就把目录移回去）
    try:
        by = getpass.getuser()
    except Exception:                      # noqa: BLE001
        by = ""
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts / 1000))
    mode = "delete" if args.delete else "move"
    entry = {"subject_id": real, "reason": args.reason, "ts_ms": ts, "ts": when, "mode": mode,
             "moved_to": moves[0][2].replace(os.sep, "/"),           # --delete 删完后清空
             "sessions": moves[0][4], "ratings_removed": 0, "by": by,
             "pending": (["ratings"] if n_removed else []) + (["delete"] if args.delete else [])}
    aliases = []
    for n, _s, rel, _d, ss in moves[1:]:
        aliases.append({"subject_id": n, "alias_of": real, "reason": args.reason, "ts_ms": ts, "ts": when,
                        "mode": mode, "moved_to": rel.replace(os.sep, "/"), "sessions": ss, "by": by})
    for i in extra_ids:
        aliases.append({"subject_id": i, "alias_of": real, "reason": args.reason, "ts_ms": ts, "ts": when,
                        "mode": mode, "moved_to": "", "sessions": [], "by": by,
                        "note": "只出现在 ratings / AffectData 里的近似 ID"})
    if aliases:
        entry["aliases"] = [a["subject_id"] for a in aliases]
    try:
        cur, rerr = load_registry(wpath)                    # 重读：确认之后名单可能被别人改过
        if rerr:
            raise OSError(f"{WITHDRAWN_FILE} {rerr}")
        cur["subjects"] += [entry] + aliases
        write_registry(wpath, cur)
    except OSError as e:
        left = _move_back(moved)
        if not left:
            print(f"[错误] 写 {wpath} 失败（被占用？）：{e}\n       已把目录移回原处，没有改任何文件；关掉占用后重试",
                  file=sys.stderr)
        else:
            print(f"[错误] 写 {wpath} 失败：{e}；把目录移回也失败：{[(a, b, str(x)) for a, b, x in left]}\n"
                  f"       数据在 _withdrawn/ 下（读取脚本不会再读到它，但撤回没记进名单）：关掉占用后手工移回再重跑本脚本",
                  file=sys.stderr)
        return 1
    ctx["entry"] = entry
    print(f"[2/4] 已记入 {wpath}" + (f"（含 {len(aliases)} 个近似 ID）" if aliases else ""))

    # 3. ratings.csv：备份 → 改写 → 核对（失败时撤回已生效，重跑同一条命令补做）
    n_done, err = clean_ratings(paths, ids, dest)
    if err:
        update_entry(wpath, entry, ratings_removed=n_done)
        print(f"[错误] {err}", file=sys.stderr)
        print(f"       撤回已生效：目录已移到 _withdrawn/、已记入 {WITHDRAWN_FILE}（读取脚本都不会再读该受试者）；"
              f"只差 ratings 里该受试者的行没删完{'（--delete 的删除也还没做）' if args.delete else ''}。"
              f"关掉占用后再运行同一条命令补做", file=sys.stderr)
        return 1
    print(f"[3/4] ratings：删掉 {n_done} 行" if n_done else "[3/4] ratings.csv 里没有这些 ID 的行")
    fields = {"ratings_removed": n_done, "pending": ["delete"] if args.delete else []}

    # 4. 永久删除
    changes = [(entry, fields)]
    if args.delete:
        for _n, _s, _r, d, _ss in moves:
            if not remove_tree(d):
                update_entry(wpath, entry, **fields)
                print(f"[错误] {d} 没删干净（文件被占用？），关掉占用后再运行同一条命令（或手动删除）", file=sys.stderr)
                return 1
            print(f"[4/4] 已永久删除 {d}")
        fields.update(pending=[], moved_to="")
        changes += [(a, {"moved_to": ""}) for a in aliases if a.get("moved_to")]
    else:
        print(f"[4/4] 数据保留在 {', '.join(m[3] for m in moves)}（按伦理审查规定的期限删除：再运行本脚本不行，直接删除该目录）")
    werr = update_entries(wpath, changes)
    if werr:
        print(f"[错误] 数据已处理完（ratings 删掉 {n_done} 行{'，已永久删除撤回目录' if args.delete else ''}），但更新 "
              f"{WITHDRAWN_FILE} 里该条失败：{werr}\n       撤回本身已生效（名单里有该受试者，读取脚本都会跳过），"
              f"只是该条仍是 pending={entry.get('pending')}、ratings_removed={entry.get('ratings_removed')}。"
              f"关掉占用后再运行同一条命令（只更新名单），或手工把该条的 pending 改为 []、ratings_removed 改为 {n_done}"
              + ('、moved_to 改为 ""' if args.delete else ""), file=sys.stderr)
        return 1
    return 0


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="受试者撤回同意：移出 / 删除其数据，记进 Capture/_withdrawn.json")
    ap.add_argument("--subject", required=True, help="受试者 ID（= Capture 下的目录名）")
    ap.add_argument("--reason", required=True, help="撤回原因（记进撤回名单；不要写个人信息）")
    ap.add_argument("--delete", action="store_true", help="永久删除（默认移到 Capture/_withdrawn/<id>_<ms>/）")
    ap.add_argument("--include-similar", action="store_true",
                    help="归一后相同的近似 ID（p7 / P07 / P-007）确认是同一人：一并撤回（没有这项时发现近似 ID 就停）")
    ap.add_argument("--root", default=os.path.join(HERE, "Capture"), help="采集根目录（默认本脚本旁的 Capture/）")
    ap.add_argument("--stimulus-dir", default=os.path.join(HERE, "Stimulus"))
    ap.add_argument("--affect-dir", default=os.path.join(HERE, "AffectData"), help="链路 A 数据目录（只列出、不改）")
    ap.add_argument("--conf", default=os.path.join(REPO, "conf.ini"), help="读 [backup] targets 用")
    ap.add_argument("--yes", action="store_true", help="不再交互确认")
    ap.add_argument("--force", action="store_true",
                    help="有 status=running 的会话（任何受试者）也照做（确认后端没在跑：崩溃遗留的 running）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做的事")
    args = ap.parse_args()
    ctx = {}
    try:
        return run(args, ctx)
    finally:
        report_derived(ctx)                   # 审查 2026-11-26：任何退出路径都打印清单


if __name__ == "__main__":
    raise SystemExit(main())
