"""受试者撤回同意（v3 规格 §M）：把该受试者的数据移出（或删除），并记进撤回名单。

    python DataSet/MyDataSet/withdraw_subject.py --subject P07 --reason "本人申请撤回（2026-12-01 撤回书）"
    python DataSet/MyDataSet/withdraw_subject.py --subject P07 --reason "..." --delete      # 永久删除（不可恢复）

步骤（顺序固定，前一步失败就停；撤回一经记入名单就生效，之后的步骤失败可重跑同一条命令补做）：
  0. 预检：要改的 ratings.csv 被别的程序以禁止写入的方式打开（典型：Excel）时在这里停，什么都没改。
  1. 把 Capture/<id>/ 整个改名移到 Capture/_withdrawn/<id>_<ms>/（同盘改名，原子；文件被占用时这一步就失败、什么都没改）。
     以 "_" 开头的目录不是受试者，所有读取脚本与后端都不会再读到它。
  2. 追加 Capture/_withdrawn.json：{"subjects": [{subject_id, reason, ts_ms, mode, moved_to, sessions, ratings_removed,
     by, pending}]}（pending = 还没做完的步骤 "ratings" / "delete"，全部做完后清空）。写不进去时把目录移回原处（什么都没改）。
     capture_io（qc_sessions / analyze_yield / prepare_trial_dataset / norm_stimuli）据此把该受试者按 withdrawn 跳过——
     即使以后从备份里把目录恢复回来也不会再被读进数据集。
  3. Stimulus/lib/ratings.csv（与 ratings.pending.csv，如果有）里删掉该受试者的行（subject_id 不分大小写）：
     先把原文件复制到 _withdrawn/<id>_<ms>/ratings.csv.before_withdraw，删掉的行另存 ratings_removed.csv，
     新文件先写 .tmp 再替换（被占用时重试），替换后重读核对行数。
     这一步失败（ratings.csv 被占用等）：删掉残留的 .tmp 后停下，撤回已生效（目录已移出、已记入名单）；关掉占用后
     **再运行同一条命令**补做——Capture/<id> 已不在、名单里有该受试者时，只补做第 3 步（与该条 mode=delete 时的第 4 步）。
     补做时 _withdrawn/<id>_<ms>/ 已被研究者删掉、或该条是 mode=delete：不重建该目录、不留 ratings 备份与删掉的行
     （不把撤回受试者的行写回磁盘），只从 ratings 里删行并打印删了多少。
     最后更新名单（pending / ratings_removed）失败时返回非 0：撤回已生效，再运行同一条命令只更新名单（或手工改该条）。
  4. --delete：再把 _withdrawn/<id>_<ms>/ 整个删掉（含第 3 步的 ratings 备份）。不加 --delete 时保留在那里，
     由研究者按伦理审查的规定决定何时删除。
  5. 打印需要重建 / 手动处理的派生产物：数据集（trial_dataset 等含该受试者的 meta.json）、Eval 结果、
     Stimulus/stimulus_norms.csv、备份目标（conf.ini [backup] targets）里的副本。

安全：后端正在跑该受试者的实验（有 status=running 的会话）时拒绝（--force 越过）；不加 --yes 时要求输入受试者 ID 确认
（非交互环境必须加 --yes）。--dry-run 只打印将要做的事。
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


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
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


def find_subject_dir(root, subject):
    """不分大小写找 Capture/<subject>（NTFS 上 P07 / p07 是同一目录）→ 实际目录名或 None。"""
    try:
        names = os.listdir(root)
    except OSError:
        return None
    hit = [n for n in names if n.lower() == subject.lower() and os.path.isdir(os.path.join(root, n))]
    return hit[0] if hit else None


def filter_ratings(path, subject):
    """→ (header, kept_rows, removed_rows)；文件不存在返回 (None, [], [])。"""
    if not os.path.exists(path):
        return None, [], []
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return [], [], []
    header, body = rows[0], rows[1:]
    try:
        k = header.index("subject_id")
    except ValueError:
        raise SystemExit(f"[错误] {path} 没有 subject_id 列，没法按受试者删行（没有改任何文件以外的东西）")
    keep = [r for r in body if not (len(r) > k and r[k].strip().lower() == subject.lower())]
    removed = [r for r in body if len(r) > k and r[k].strip().lower() == subject.lower()]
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


def clean_ratings(paths, subject, dest, keep_copy=True):
    """从 ratings.csv / ratings.pending.csv 删掉该受试者的行（第 3 步）。

    每个文件：keep_copy 时原文件备份到 dest/<name>.before_withdraw，删掉的行另存 dest/<name 去 .csv>_removed.csv；
    keep_copy=False（补做时撤回目录已被删除 / 该条 mode=delete）不建 dest、不留任何副本（不把撤回受试者的行写回磁盘）。
    新文件先写 .tmp 再替换，替换后重读核对。→ (删掉的行数, 错误说明)；错误说明非空 = 没做完（.tmp 已删）。
    """
    n = 0
    for p in paths:
        name = os.path.basename(p)
        bak = os.path.join(dest, name + ".before_withdraw")
        try:
            # 现在才读（移动目录期间后端可能又追加了行——正常不会，后端没在跑该受试者）
            header, keep, removed = filter_ratings(p, subject)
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
        h3, k3, r3 = filter_ratings(p, subject)
        if r3 or len(k3) != len(keep):
            return n, (f"{p} 改写后核对不一致（剩 {len(r3)} 行该受试者 / 行数 {len(k3)} ≠ {len(keep)}）："
                       + (f"原文件在 {bak}，请手工恢复后重试" if keep_copy
                          else "没有留原文件副本（撤回目录已删除 / mode=delete），请人工核对该文件"))
        print(f"      {name}：删掉 {len(removed)} 行，剩 {len(k3)} 行（已核对"
              + ("" if keep_copy else "；没有留原文件与删掉的行的副本") + "）")
        n += len(removed)
    return n, ""


def find_entry(wpath, subject):
    """_withdrawn.json 里该受试者（不分大小写）最近的一条 dict 条目；没有 / 读不出为 None。"""
    cur = read_json(wpath, None)
    items = cur.get("subjects") if isinstance(cur, dict) else cur
    hits = [it for it in (items if isinstance(items, list) else [])
            if isinstance(it, dict) and str(it.get("subject_id") or "").lower() == subject.lower()]
    return hits[-1] if hits else None


def update_entry(wpath, entry, **fields):
    """把 _withdrawn.json 里与 entry 同一条（subject_id + ts_ms）的条目改为 fields → 错误说明（成功为 ""）。"""
    cur = read_json(wpath, None)
    items = cur.get("subjects") if isinstance(cur, dict) else None
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and it.get("subject_id") == entry.get("subject_id") \
                and it.get("ts_ms") == entry.get("ts_ms"):
            it.update(fields)
            try:
                write_json_atomic(wpath, cur)
            except OSError as e:
                return str(e)
            entry.update(fields)
            return ""
    return f"{WITHDRAWN_FILE} 里找不到这一条"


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


def resume(args, root, wpath, ent, paths):
    """Capture/<id> 已不在、名单里有该受试者：补做上次没做完的第 3 步（ratings）与 mode=delete 时的第 4 步。"""
    sid = str(ent.get("subject_id") or args.subject)
    ts = ent.get("ts_ms")
    dest_rel = str(ent.get("moved_to") or "") or os.path.join("_withdrawn", f"{sid}_{ts}")
    dest = os.path.abspath(os.path.join(root, dest_rel))
    wd_dir = os.path.join(root, "_withdrawn")
    if not SAFE_ID.match(sid) or os.path.normcase(os.path.dirname(dest)) != os.path.normcase(wd_dir):
        print(f"[错误] {WITHDRAWN_FILE} 里 {sid!r} 这一条的 moved_to={dest_rel!r} 不在 {wd_dir} 下：不补做，请人工核对",
              file=sys.stderr)
        return 1
    n_left = sum(len(filter_ratings(p, sid)[2]) for p in paths)
    is_delete = ent.get("mode") == "delete"
    dest_exists = os.path.isdir(dest)
    pending = ent.get("pending") if isinstance(ent.get("pending"), list) else []
    mv_hint = '、moved_to 改为 ""' if is_delete else ""
    if not n_left and not (is_delete and dest_exists):
        if pending:
            # 上次数据都处理完了、只是最后更新名单失败（或研究者已手工删掉 ratings 行 / 撤回目录）：只更新名单
            fields = {"pending": []}
            if is_delete and not dest_exists:
                fields["moved_to"] = ""
            werr = update_entry(wpath, ent, **fields)
            if werr:
                print(f"[错误] {sid}：ratings 里已没有该受试者的行{'、' + dest + ' 已不在' if is_delete else ''}，"
                      f"但更新 {WITHDRAWN_FILE} 失败：{werr}\n       关掉占用后再运行同一条命令（或手工把该条的 pending "
                      f"改为 []{mv_hint}）", file=sys.stderr)
                return 1
            print(f"[完成] {sid}：没有要删的数据了（ratings 里已没有该受试者的行"
                  f"{'，' + dest + ' 已不在' if is_delete else ''}），已把 {WITHDRAWN_FILE} 里该条的 pending "
                  f"{pending} 清空（ratings_removed 保持 {ent.get('ratings_removed')}）")
            return 0
        print(f"[错误] {os.path.join(root, args.subject)} 不存在：{sid} 已撤回（{ent.get('ts') or ts}，见 {WITHDRAWN_FILE}），"
              f"ratings 里也没有该受试者的行，没有要补做的", file=sys.stderr)
        return 1
    # 撤回目录已被研究者删掉 / 该条 mode=delete：不建目录、不留 ratings 备份与删掉的行（不把撤回受试者的行写回磁盘）
    keep_copy = dest_exists and not is_delete
    no_copy_why = "该条 mode=delete" if is_delete else f"{dest} 已被删除"
    print(f"补做 {sid} 的撤回（{ent.get('ts') or ts} 已移出并记入 {WITHDRAWN_FILE}；上次没做完：{pending or '?'}）")
    if n_left:
        print(f"  3. 从 ratings.csv / ratings.pending.csv 删掉 {n_left} 行"
              + (f"（原文件备份到 {dest}）" if keep_copy else f"（不留备份与删掉的行的副本：{no_copy_why}）"))
    if is_delete and dest_exists:
        print(f"  4. **永久删除** {dest}（不可恢复）")
    if args.delete and not is_delete:
        print(f"  [提醒] 这次撤回当初是 mode=move：本脚本不再删除已移出的数据（按伦理审查规定的期限直接删除 {dest}）")
    rc = confirm(args, sid)
    if rc is not None:
        return rc
    n, err = clean_ratings(paths, sid, dest, keep_copy=keep_copy)
    prev = ent.get("ratings_removed")
    removed_total = (prev if isinstance(prev, int) else 0) + n
    if err:
        update_entry(wpath, ent, ratings_removed=removed_total)
        print(f"[错误] {err}\n       关掉占用后再运行同一条命令补做", file=sys.stderr)
        return 1
    if n_left:
        print(f"[3/4] ratings：删掉 {n} 行" + ("" if keep_copy else f"（没有留副本：{no_copy_why}）"))
    fields = {"ratings_removed": removed_total, "pending": []}
    if is_delete:
        if dest_exists:
            if not remove_tree(dest):
                update_entry(wpath, ent, ratings_removed=removed_total, pending=["delete"])
                print(f"[错误] {dest} 没删干净（文件被占用？），关掉占用后再运行同一条命令（或手动删除）", file=sys.stderr)
                return 1
            print(f"[4/4] 已永久删除 {dest}")
        fields["moved_to"] = ""
    werr = update_entry(wpath, ent, **fields)
    if werr:
        print(f"[错误] 数据已处理完（ratings 删掉 {n} 行{'，撤回目录已删除' if is_delete else ''}），但更新 {WITHDRAWN_FILE} "
              f"里该条失败：{werr}\n       撤回本身已生效（名单里有该受试者，读取脚本都会跳过）。关掉占用后再运行同一条命令"
              f"（只更新名单），或手工把该条的 pending 改为 []、ratings_removed 改为 {removed_total}"
              f"{mv_hint}", file=sys.stderr)
        return 1
    print(f"[完成] {sid} 的撤回已补做完")
    return 0


def backup_targets(conf_path):
    """conf.ini [backup] targets（分号分隔）→ 路径列表。只读这一项。"""
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(conf_path, encoding="utf-8")
    except (OSError, configparser.Error):
        return []
    raw = cp.get("backup", "targets", fallback="") if cp.has_section("backup") else ""
    return [t.strip() for t in raw.split(";") if t.strip()]


def derived_artifacts(subject, root, stim_dir, conf_path):
    """需要重建 / 手动处理的派生产物（只列出，不改）。"""
    out = []
    for mp in sorted(glob.glob(os.path.join(HERE, "*", "meta.json"))):          # trial_dataset 等数据集目录
        m = read_json(mp, {})
        subs = [str(x).lower() for x in (m.get("subjects") or [])] + \
               [str(x).lower() for x in (m.get("per_subject") or {})]
        if subject.lower() in subs:
            out.append(f"{os.path.dirname(mp)}：数据集含该受试者 → 重跑 prepare_trial_dataset.py（或删掉）")
    ev = os.path.join(REPO, "CoreCode", "backend", "Eval")
    hits = []
    for p in sorted(glob.glob(os.path.join(ev, "*.json")) + glob.glob(os.path.join(ev, "*.csv"))):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(subject) + r"(?![A-Za-z0-9])", f.read(), re.I):
                    hits.append(os.path.basename(p))
        except OSError:
            pass
    if hits:
        out.append(f"{ev}：{', '.join(hits)} 含该受试者 → 重跑 analyze_yield.py / train_trial.py")
    norms = os.path.join(stim_dir, "stimulus_norms.csv")
    if os.path.exists(norms):
        out.append(f"{norms} → 重跑 norm_stimuli.py（若该受试者参加过常模评定）")
    for t in backup_targets(conf_path):
        out.append(f"备份目标 {t}：手动删除 {os.path.join(t, 'M1Research', 'DataSet', 'MyDataSet', 'Capture', subject)}，"
                   f"并用新的 Stimulus/lib/ratings.csv 覆盖 {os.path.join(t, 'M1Research', 'DataSet', 'MyDataSet', 'Stimulus', 'lib', 'ratings.csv')}"
                   "（备份脚本只增不删）")
    if not backup_targets(conf_path):
        out.append("备份：conf.ini 没配 [backup] targets；如果手动拷过 Capture，记得也删掉那份")
    out.append("头显：不存受试者数据（只缓存刺激），无需处理")
    return out


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="受试者撤回同意：移出 / 删除其数据，记进 Capture/_withdrawn.json")
    ap.add_argument("--subject", required=True, help="受试者 ID（= Capture 下的目录名）")
    ap.add_argument("--reason", required=True, help="撤回原因（记进撤回名单；不要写个人信息）")
    ap.add_argument("--delete", action="store_true", help="永久删除（默认移到 Capture/_withdrawn/<id>_<ms>/）")
    ap.add_argument("--root", default=os.path.join(HERE, "Capture"), help="采集根目录（默认本脚本旁的 Capture/）")
    ap.add_argument("--stimulus-dir", default=os.path.join(HERE, "Stimulus"))
    ap.add_argument("--conf", default=os.path.join(REPO, "conf.ini"), help="读 [backup] targets 用")
    ap.add_argument("--yes", action="store_true", help="不再交互确认")
    ap.add_argument("--force", action="store_true", help="有 status=running 的会话也照做（确认后端没在跑该受试者）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做的事")
    args = ap.parse_args()

    subject = args.subject.strip()
    if not SAFE_ID.match(subject):
        print(f"[错误] 受试者 ID 只能是字母数字 _ . -，且不以 _ / . 开头：{subject!r}", file=sys.stderr)
        return 2
    root = os.path.abspath(args.root)
    wpath = os.path.join(root, WITHDRAWN_FILE)
    ratings = os.path.join(os.path.abspath(args.stimulus_dir), "lib", "ratings.csv")
    pend = os.path.join(os.path.abspath(args.stimulus_dir), "lib", "ratings.pending.csv")
    real = find_subject_dir(root, subject)
    if real is None:
        ent = find_entry(wpath, subject)
        if ent is None:
            print(f"[错误] {os.path.join(root, subject)} 不存在（ID 写错了？已经撤回过？看 {WITHDRAWN_FILE}）",
                  file=sys.stderr)
            return 1
        return resume(args, root, wpath, ent, (ratings, pend))      # 上次撤回没做完（ratings 被占用等）：补做
    sdir = os.path.join(root, real)
    sessions = sorted(d for d in os.listdir(sdir) if os.path.isdir(os.path.join(sdir, d)))
    running = [d for d in sessions if (read_json(os.path.join(sdir, d, "meta.json"), {}) or {}).get("status") == "running"]
    if running and not args.force:
        print(f"[错误] {real} 有 status=running 的会话 {running}：实验可能正在进行。确认后端没在跑该受试者后加 --force",
              file=sys.stderr)
        return 1
    ts = int(time.time() * 1000)
    dest_rel = os.path.join("_withdrawn", f"{real}_{ts}")
    dest = os.path.join(root, dest_rel)
    plan = {p: filter_ratings(p, real) for p in (ratings, pend)}
    n_removed = sum(len(v[2]) for v in plan.values())

    print(f"撤回受试者 {real}：{len(sessions)} 场会话 {sessions}")
    print(f"  1. 移动 {sdir} → {dest}")
    print(f"  2. 追加 {wpath}（原因：{args.reason}）")
    print(f"  3. 从 ratings.csv{' / ratings.pending.csv' if os.path.exists(pend) else ''} 删掉 {n_removed} 行"
          f"（原文件备份到 {dest}{os.sep}ratings.csv.before_withdraw）")
    if args.delete:
        print(f"  4. **永久删除** {dest}（含 ratings 备份；不可恢复）")
    rc = confirm(args, real)
    if rc is not None:
        return rc

    # 0. 预检：ratings.csv 被 Excel 等禁止写入地打开着 → 现在就停（不然目录移走后第 3 步才失败）
    for p, (_h, _k, removed) in plan.items():
        why = locked_reason(p) if removed else ""
        if why:
            print(f"[错误] {p} 被占用（Excel 等打开着？关掉后重试）：{why}\n       没有改任何文件", file=sys.stderr)
            return 1

    # 1. 改名移出（原子；被占用时在这里失败，什么都没改）
    os.makedirs(os.path.join(root, "_withdrawn"), exist_ok=True)
    try:
        os.rename(sdir, dest)
    except OSError as e:
        print(f"[错误] 移动失败（文件被占用？关掉 Excel / 资源管理器预览后重试）：{e}\n       没有改任何文件", file=sys.stderr)
        return 1
    print(f"[1/4] 已移到 {dest}")

    # 2. 撤回名单（紧接着移动：后面的步骤失败也已记下撤回；写不进去就把目录移回去）
    try:
        by = getpass.getuser()
    except Exception:                      # noqa: BLE001
        by = ""
    entry = {"subject_id": real, "reason": args.reason, "ts_ms": ts,
             "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts / 1000)),
             "mode": "delete" if args.delete else "move",
             "moved_to": dest_rel.replace(os.sep, "/"),           # --delete 删完后清空
             "sessions": sessions, "ratings_removed": 0, "by": by,
             "pending": (["ratings"] if n_removed else []) + (["delete"] if args.delete else [])}
    try:
        cur = read_json(wpath, None)
        if cur is None and os.path.exists(wpath):
            bad = wpath + f".unreadable_{ts}"
            shutil.copy2(wpath, bad)
            print(f"[警告] {WITHDRAWN_FILE} 读不出，原文件另存为 {bad}，新建名单", file=sys.stderr)
        if not isinstance(cur, dict):
            cur = {"subjects": cur if isinstance(cur, list) else []}
        cur.setdefault("subjects", [])
        cur["subjects"].append(entry)
        write_json_atomic(wpath, cur)
    except OSError as e:
        try:
            os.rename(dest, sdir)
            print(f"[错误] 写 {wpath} 失败（被占用？）：{e}\n       已把目录移回 {sdir}，没有改任何文件；关掉占用后重试",
                  file=sys.stderr)
        except OSError as e2:
            print(f"[错误] 写 {wpath} 失败：{e}；把目录移回也失败：{e2}\n       数据在 {dest}（读取脚本不会再读到它，"
                  f"但撤回没记进名单）：关掉占用后手工把它移回 {sdir} 再重跑本脚本", file=sys.stderr)
        return 1
    print(f"[2/4] 已记入 {wpath}")

    # 3. ratings.csv：备份 → 改写 → 核对（失败时撤回已生效，重跑同一条命令补做）
    n_done, err = clean_ratings((ratings, pend), real, dest)
    if err:
        update_entry(wpath, entry, ratings_removed=n_done)
        print(f"[错误] {err}", file=sys.stderr)
        print(f"       撤回已生效：目录已移到 {dest}、已记入 {WITHDRAWN_FILE}（读取脚本都不会再读该受试者）；"
              f"只差 ratings 里该受试者的行没删完{'（--delete 的删除也还没做）' if args.delete else ''}。"
              f"关掉占用后再运行同一条命令补做", file=sys.stderr)
        return 1
    print(f"[3/4] ratings：删掉 {n_done} 行" if n_done else "[3/4] ratings.csv 里没有该受试者的行")
    fields = {"ratings_removed": n_done, "pending": ["delete"] if args.delete else []}

    # 4. 永久删除
    if args.delete:
        if not remove_tree(dest):
            update_entry(wpath, entry, **fields)
            print(f"[错误] {dest} 没删干净（文件被占用？），关掉占用后再运行同一条命令（或手动删除）", file=sys.stderr)
            return 1
        fields.update(pending=[], moved_to="")
        print(f"[4/4] 已永久删除 {dest}")
    else:
        print(f"[4/4] 数据保留在 {dest}（按伦理审查规定的期限删除：再运行本脚本不行，直接删除该目录）")
    werr = update_entry(wpath, entry, **fields)
    if werr:
        print(f"[错误] 数据已处理完（ratings 删掉 {n_done} 行{'，已永久删除 ' + dest if args.delete else ''}），但更新 "
              f"{WITHDRAWN_FILE} 里该条失败：{werr}\n       撤回本身已生效（名单里有该受试者，读取脚本都会跳过），"
              f"只是该条仍是 pending={entry.get('pending')}、ratings_removed={entry.get('ratings_removed')}。"
              f"关掉占用后再运行同一条命令（只更新名单），或手工把该条的 pending 改为 []、ratings_removed 改为 {n_done}"
              + ('、moved_to 改为 ""' if args.delete else ""), file=sys.stderr)
        print("\n需要重建 / 手动处理的派生产物（撤回已生效，照样要处理）：")
        for line in derived_artifacts(real, root, os.path.abspath(args.stimulus_dir), args.conf):
            print(f"  - {line}")
        return 1

    print("\n需要重建 / 手动处理的派生产物：")
    for line in derived_artifacts(real, root, os.path.abspath(args.stimulus_dir), args.conf):
        print(f"  - {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
