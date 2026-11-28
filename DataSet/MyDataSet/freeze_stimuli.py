"""冻结刺激集（release，v3 规格 §J）：把当前流程要用的刺激文件复制成一份不再变的版本，正式采集只用它。

    python DataSet/MyDataSet/freeze_stimuli.py --release r2026_11_25 [--set-protocol] [--allow-unreviewed]

按 Stimulus/protocol.json 收集刺激：
    main      场景刺激：scene_ids（空 = scenes.json 里全部场景，按列表顺序）每个场景选定的那一对，按 protocol.line
              （image / video，缺省 image）拼成 "<pair_id>:<line>"
    practice  practice_ids；closing = closing_ids；extra = extra_ids
              （id 带 ":" 的是刺激库的 "<pair_id>:<line>"，否则是 catalog/<id>.json 的条目）
复制到 Stimulus/releases/<release>/<pair_id>/：刺激库的对复制 meta.json、still.jpg，视频线再加 video.mp4；
catalog 条目复制 <id>.json（存成 meta.json）与素材文件。写 releases/<release>/manifest.json 与 manifest.csv：
    stimulus_id, pair_id, scene_id, scene_name, condition, role(main/practice/closing/extra), line,
    sha（头显缓存用的版本号：刺激库 = meta.sha.video / sha.still（md5）；catalog 素材 = sha1）, sha256（复制后的文件）,
    duration_s, fps, width, height, video_params_version, video_qc_pass, review_verdict,
    luminance, contrast, colorfulness, motion（meta.features[line]）
manifest.json = {release_id, created_ms, allow_unreviewed, line, protocol（protocol.json 快照）, n_stimuli,
                 unreviewed, stimuli: [上面的行 + files: {文件名: {sha256, bytes}}]}。
后端开始前检查 stimulus_release 按 (stimulus_id, sha) 在 stimuli 里查；prepare_trial_dataset 按同一键取低层特征。

拒绝冻结（返回 1，不写任何文件）：
    - releases/<release> 已存在（冻结的版本不可改：换一个 id）；release id 只能是字母数字 _ . -
    - 场景不存在 / 没有选定 / 选定的对没有 meta.json 或该线的文件、qc=reject；catalog 条目不存在 / 已剔除 / 已停用 / 缺素材
    - 刺激库文件的 md5 与 meta.sha 对不上（meta 落后于文件：生成到一半，或文件被替换过）
    - 视频线：matched 不为 true、没有 video_qc（旧流水线）、结构漂移未通过且没有有效的人工「视频可用」、人工剔除；
      有效复核 = meta.video_review.sha == meta.sha.video（重新生成后自动失效，同 protocol.review_valid）
    - 视频线有**没有有效人工复核**的视频（除非 --allow-unreviewed，manifest 里记 allow_unreviewed: true 与 unreviewed 列表）
    - practice / closing 刺激与正式刺激相同（看过的刺激再做正式试次就不可用了）
--set-protocol：冻结成功后把 protocol.json 的 stimulus_release 设为该 id（只改这一个键，原子写）。
--stimulus-dir 默认是本脚本旁边的 Stimulus/（测试时指向临时副本）。只读其他文件，不改 lib/ 与 catalog/。

审查 2026-11-26：
  - 复制后除了 sha256(副本) == sha256(源)，还核对每个刺激的素材副本与该行的 sha（刺激库 md5 / catalog sha1；
    头显缓存与开始前检查都按这个 sha 认版本）——计划阶段之后、复制之前文件被替换（生成器又写了一版）时拒绝冻结；
  - 冻结完成后把 release 里的文件设为只读（防手滑改动；备份也按 manifest 校验）；
  - --verify <release>：按 manifest.json 重新核对一个已冻结的版本（文件齐全、sha256 / 字节数、素材的 sha、
    没有 manifest 之外的文件、是否只读），不改任何文件；不通过返回 1。
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SAFE_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
ROLES = ("main", "practice", "closing", "extra")
CSV_COLS = ["stimulus_id", "pair_id", "scene_id", "scene_name", "condition", "role", "line", "sha", "sha256",
            "duration_s", "fps", "width", "height", "video_params_version", "video_qc_pass", "review_verdict",
            "luminance", "contrast", "colorfulness", "motion", "file"]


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


def digest(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def review_valid(meta):
    """meta.video_review 只在 sha == meta.sha.video 时有效（同后端 protocol.review_valid）；无效返回 None。"""
    rev = meta.get("video_review")
    sha = (meta.get("sha") or {}).get("video") or ""
    if isinstance(rev, dict) and rev.get("verdict") in ("ok", "reject") and sha and rev.get("sha") == sha:
        return rev
    return None


def probe_media(path, is_video):
    """→ {duration_s, fps, width, height}（读不出的为 None）。视频用 OpenCV，图片用 PIL。"""
    out = {"duration_s": None, "fps": None, "width": None, "height": None}
    try:
        if is_video:
            import cv2
            cap = cv2.VideoCapture(path)
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS) or None
                n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
                out.update(fps=round(fps, 3) if fps else None, width=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or None,
                           height=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or None,
                           duration_s=round(n / fps, 3) if fps and n else None)
            cap.release()
        else:
            from PIL import Image
            with Image.open(path) as im:
                out.update(width=im.width, height=im.height)
    except Exception:                     # noqa: BLE001 —— 只是补充信息，读不出就空着
        pass
    return out


def collect(stim_dir, proto):
    """protocol → [(role, stimulus_id, scene)]（scene 只有 main 有）与 problems。"""
    problems, items = [], []
    scenes = read_json(os.path.join(stim_dir, "scenes.json"), [])
    if not isinstance(scenes, list):
        problems.append("scenes.json 读不出来")
        scenes = []
    by_id = {s.get("id"): s for s in scenes if isinstance(s, dict)}
    line = proto.get("line") or "image"
    if line not in ("image", "video"):
        problems.append(f"protocol.line={line!r} 不是 image / video")
        line = "image"
    wanted = proto.get("scene_ids") or [s.get("id") for s in scenes if isinstance(s, dict)]
    for sid in wanted:
        s = by_id.get(sid)
        if not s:
            problems.append(f"流程里的场景 {sid} 不在 scenes.json")
            continue
        if not s.get("selected_pair"):
            problems.append(f"场景 {sid}「{s.get('name', '')}」还没有选定图片")
            continue
        items.append(("main", f"{s['selected_pair']}:{line}", s))
    for role, key in (("practice", "practice_ids"), ("closing", "closing_ids"), ("extra", "extra_ids")):
        for cid in proto.get(key) or []:
            items.append((role, str(cid), None))
    main_ids = {i for r, i, _ in items if r == "main"}
    for r, i, _ in items:
        if r in ("practice", "closing") and i in main_ids:
            problems.append(f"{r} 刺激 {i} 同时是正式刺激：受试者先看过，正式试次就不可用了")
    seen = set()
    for r, i, _ in items:
        if (r, i) in seen:
            problems.append(f"{r} 里 {i} 重复")
        seen.add((r, i))
    return items, line, scenes, problems


def plan_library(stim_dir, role, stim_id, scene, scenes_by_pair):
    """刺激库刺激 "<pair>:<line>" → (row, files {发布名: 源路径}, problems, unreviewed?)。"""
    pid, _, line = stim_id.partition(":")
    probs = []
    if not SAFE_ID.match(pid) or line not in ("image", "video"):
        return None, {}, [f"{role} 刺激 {stim_id} 不是合法的 <pair_id>:<image|video>"], False
    pdir = os.path.join(stim_dir, "lib", pid)
    meta = read_json(os.path.join(pdir, "meta.json"))
    if not isinstance(meta, dict):
        return None, {}, [f"{role} 刺激 {stim_id}：lib/{pid}/meta.json 不存在或读不出"], False
    if meta.get("replacing"):                         # 生成器替换文件中断，文件与 meta 可能不一致（审查 2026-11-26）
        return None, {}, [f"{role} 刺激 {stim_id}：lib/{pid} 处在「替换文件」的中断状态（meta.replacing），"
                          "先让后端收尾（打开 ③ 生成状态）再冻结"], False
    label = f"{role} {stim_id}"
    if meta.get("qc") == "reject":
        probs.append(f"{label}：该对已被质检剔除（qc=reject）")
    files_meta = meta.get("files") or {}
    key = "still" if line == "image" else "video"
    fname = files_meta.get(key) or ("still.jpg" if line == "image" else "")
    src = os.path.join(pdir, fname) if fname else ""
    if not fname or not os.path.isfile(src):
        probs.append(f"{label}：没有{'图片' if line == 'image' else '视频'}文件")
        return None, {}, probs, False
    sha = str((meta.get("sha") or {}).get(key) or "")
    real = digest(src, "md5")
    if sha != real:
        probs.append(f"{label}：meta.sha.{key}={sha or '(空)'} 与文件 md5 {real} 对不上（生成到一半 / 文件被替换）")
    unreviewed = False
    rev = review_valid(meta)
    vqc = meta.get("video_qc") if isinstance(meta.get("video_qc"), dict) else None
    if line == "video":
        if meta.get("matched") is not True:
            probs.append(f"{label}：视频与静帧不匹配（matched 不为 true）")
        elif vqc is None:
            probs.append(f"{label}：视频由旧流水线生成（没有 video_qc）")
        elif vqc.get("pass") is False and not (rev and rev.get("verdict") == "ok"):
            probs.append(f"{label}：结构漂移自动检测未通过，且没有有效的人工「视频可用」")
        elif rev and rev.get("verdict") == "reject":
            probs.append(f"{label}：视频已被人工剔除")
        unreviewed = rev is None
    files = {"meta.json": os.path.join(pdir, "meta.json")}
    still = files_meta.get("still") or "still.jpg"
    if os.path.isfile(os.path.join(pdir, still)):
        files[os.path.basename(still)] = os.path.join(pdir, still)
    files[os.path.basename(fname)] = src
    sc = scene or scenes_by_pair.get(pid) or {}
    feats = ((meta.get("features") or {}).get(line)) or {}
    info = meta.get("video_info") if isinstance(meta.get("video_info"), dict) else {}
    if line == "video":
        dims = {"duration_s": info.get("duration_s"), "fps": info.get("fps"), "width": info.get("width"),
                "height": info.get("height")}
        if any(v is None for v in dims.values()):
            pr = probe_media(src, True)
            dims = {k: (dims[k] if dims[k] is not None else pr[k]) for k in dims}
    else:
        dims = probe_media(src, False)
    vp = meta.get("video_params") if isinstance(meta.get("video_params"), dict) else {}
    row = {"stimulus_id": stim_id, "pair_id": pid, "scene_id": meta.get("scene_id") or sc.get("id") or "",
           "scene_name": sc.get("name") or meta.get("scene") or "", "condition": meta.get("condition") or
           sc.get("condition") or "", "role": role, "line": line, "sha": sha,
           "duration_s": dims["duration_s"], "fps": dims["fps"], "width": dims["width"], "height": dims["height"],
           "video_params_version": vp.get("version") if line == "video" else None,
           "video_qc_pass": vqc.get("pass") if (vqc and line == "video") else None,
           "review_verdict": (rev.get("verdict") if rev else ("" if line == "video" else None)),
           "luminance": feats.get("luminance"), "contrast": feats.get("contrast"),
           "colorfulness": feats.get("colorfulness"), "motion": feats.get("motion"),
           "file": f"{pid}/{os.path.basename(fname)}"}
    return row, files, probs, unreviewed and line == "video"


def plan_catalog(stim_dir, role, cid):
    """catalog 条目 → (row, files, problems, unreviewed=False)。"""
    if not SAFE_ID.match(cid):
        return None, {}, [f"{role} 刺激 {cid} 不是合法的 catalog id"], False
    p = os.path.join(stim_dir, "catalog", f"{cid}.json")
    it = read_json(p)
    if not isinstance(it, dict):
        return None, {}, [f"{role} 刺激 {cid}：catalog/{cid}.json 不存在或读不出"], False
    probs = []
    if it.get("qc") == "reject":
        probs.append(f"{role} 刺激 {cid} 已被质检剔除")
    if it.get("enabled") is False:
        probs.append(f"{role} 刺激 {cid} 已停用")
    files = {"meta.json": p}
    sha, fname = "", ""
    kind = it.get("kind") or ""
    if kind != "scene":
        fname = str(it.get("file") or "")
        src = os.path.normpath(os.path.join(stim_dir, "catalog", "assets", fname)) if fname else ""
        if not fname or not os.path.isfile(src) or \
                not os.path.abspath(src).startswith(os.path.abspath(os.path.join(stim_dir, "catalog", "assets"))):
            probs.append(f"{role} 刺激 {cid} 的素材 {fname or '(未填)'} 不在 catalog/assets/")
        else:
            files[os.path.basename(fname)] = src
            sha = digest(src, "sha1")                    # 同后端 catalog._sha1（头显缓存键）
    dims = probe_media(files[os.path.basename(fname)], kind in ("skybox_video", "mimicry")) \
        if fname and os.path.basename(fname) in files else {"duration_s": None, "fps": None, "width": None, "height": None}
    row = {"stimulus_id": cid, "pair_id": cid, "scene_id": "", "scene_name": it.get("name") or cid,
           "condition": it.get("condition") or "", "role": role, "line": "catalog", "sha": sha,
           "duration_s": it.get("duration_s") or dims["duration_s"], "fps": dims["fps"], "width": dims["width"],
           "height": dims["height"], "video_params_version": None, "video_qc_pass": None, "review_verdict": None,
           "luminance": None, "contrast": None, "colorfulness": None, "motion": None,
           "file": f"{cid}/{os.path.basename(fname)}" if fname else ""}
    return row, files, probs, False


def write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class FreezeError(Exception):
    """复制后的核对不通过（审查 2026-11-26）：删掉临时目录、什么都不留，返回 1。"""


def sha_algo(row):
    """该行 sha 的算法：catalog 素材 = sha1（同后端 catalog._sha1），刺激库 = md5（meta.sha）。"""
    return "sha1" if row.get("line") == "catalog" else "md5"


def check_row_sha(row, pdir):
    """素材副本（pdir/<file 的文件名>）的 md5 / sha1 必须等于该行的 sha → 错误说明（通过为 ""）。"""
    media = os.path.basename(row.get("file") or "")
    want = str(row.get("sha") or "")
    if not media or not want:
        return ""
    p = os.path.join(pdir, media)
    if not os.path.isfile(p):
        return f"{row['stimulus_id']}：素材副本 {media} 不存在"
    algo = sha_algo(row)
    got = digest(p, algo)
    if got != want:
        return (f"{row['stimulus_id']}：素材副本 {media} 的 {algo} {got} 与该行 sha {want} 对不上"
                "（文件被替换 / 改过；冻结时出现 = 检查之后、复制之前生成器又写了一版，重新冻结）")
    return ""


def mark_read_only(root):
    """release 里的文件设为只读（目录不动）→ (设好的个数, 失败的路径)。"""
    n, bad = 0, []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            p = os.path.join(dirpath, fn)
            try:
                os.chmod(p, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
                n += 1
            except OSError:
                bad.append(p)
    return n, bad


def verify_release(stim_dir, rel):
    """--verify：按 releases/<rel>/manifest.json 重新核对 → 返回码（0 通过 / 1 有问题 / 2 读不出）。"""
    dest = os.path.join(stim_dir, "releases", rel)
    man = read_json(os.path.join(dest, "manifest.json"))
    if not isinstance(man, dict) or not isinstance(man.get("stimuli"), list):
        print(f"[错误] 读不出 {os.path.join(dest, 'manifest.json')}", file=sys.stderr)
        return 2
    problems, listed, n_files = [], {"manifest.json", "manifest.csv"}, 0
    for r in man["stimuli"]:
        pid = str(r.get("pair_id") or "")
        files = r.get("files") if isinstance(r.get("files"), dict) else {}
        if not pid or not files:
            problems.append(f"{r.get('stimulus_id')}：manifest 行没有 pair_id / files")
            continue
        for name, info in files.items():
            rp = f"{pid}/{name}"
            if rp in listed:
                continue
            listed.add(rp)
            p = os.path.join(dest, pid, name)
            if not os.path.isfile(p):
                problems.append(f"{rp}：文件不在")
                continue
            n_files += 1
            want = (info or {}).get("sha256") if isinstance(info, dict) else None
            if not want or digest(p, "sha256") != want:
                problems.append(f"{rp}：sha256 与 manifest 不符")
            elif isinstance(info, dict) and info.get("bytes") is not None and os.path.getsize(p) != info["bytes"]:
                problems.append(f"{rp}：字节数与 manifest 不符")
        err = check_row_sha(r, os.path.join(dest, pid))
        if err:
            problems.append(err)
    extra, writable = [], []
    for dirpath, _dirs, fns in os.walk(dest):
        for fn in fns:
            p = os.path.join(dirpath, fn)
            rp = os.path.relpath(p, dest).replace(os.sep, "/")
            if rp not in listed:
                extra.append(rp)
            if os.access(p, os.W_OK):
                writable.append(rp)
    if extra:
        problems.append(f"manifest 之外的文件 {len(extra)} 个：{', '.join(extra[:6])}{'…' if len(extra) > 6 else ''}")
    print(f"刺激集 {rel}：manifest {len(man['stimuli'])} 个刺激、{n_files} 个文件")
    if writable:
        print(f"  [提醒] {len(writable)} 个文件不是只读（{', '.join(writable[:4])}{'…' if len(writable) > 4 else ''}）"
              "——2026-11-26 以前冻结的版本没设只读，内容核对通过就没问题")
    if problems:
        print("\n[核对不通过]", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("[核对通过] 文件齐全，sha256 / 字节数 / 素材 sha 都与 manifest 一致")
    return 0


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="冻结刺激集：按当前 protocol 复制刺激文件到 Stimulus/releases/<id>/ 并写 manifest")
    ap.add_argument("--release", help="版本 id（字母数字 _ . -，如 r2026_11_25）")
    ap.add_argument("--verify", metavar="RELEASE",
                    help="不冻结，只按 manifest 重新核对已冻结的 releases/<RELEASE>/（审查 2026-11-26）")
    ap.add_argument("--set-protocol", action="store_true", help="成功后把 protocol.json 的 stimulus_release 设为该 id")
    ap.add_argument("--allow-unreviewed", action="store_true",
                    help="视频线有没人工复核的视频也冻结（manifest 记 allow_unreviewed: true）")
    ap.add_argument("--stimulus-dir", default=os.path.join(HERE, "Stimulus"), help="刺激库目录（默认本脚本旁的 Stimulus/）")
    ap.add_argument("--dry-run", action="store_true", help="只检查、列出将要冻结的刺激，不复制")
    args = ap.parse_args()

    stim_dir = os.path.abspath(args.stimulus_dir)
    if args.verify:
        if not SAFE_ID.match(args.verify) or args.verify.startswith("."):
            print(f"[错误] release id 不合法：{args.verify!r}", file=sys.stderr)
            return 2
        return verify_release(stim_dir, args.verify)
    rel = args.release
    if not rel:
        print("[错误] 要给 --release <id>（冻结）或 --verify <id>（核对已冻结的版本）", file=sys.stderr)
        return 2
    if not SAFE_ID.match(rel) or rel.startswith("."):
        print(f"[错误] release id 只能是字母数字 _ . -（1–64 字符，不以 . 开头）：{rel!r}", file=sys.stderr)
        return 2
    proto_path = os.path.join(stim_dir, "protocol.json")
    proto = read_json(proto_path)
    if not isinstance(proto, dict):
        print(f"[错误] 读不出 {proto_path}", file=sys.stderr)
        return 2
    dest = os.path.join(stim_dir, "releases", rel)
    if os.path.exists(dest):
        print(f"[错误] {dest} 已存在：冻结的刺激集不可修改，换一个 --release id", file=sys.stderr)
        return 1

    items, line, scenes, problems = collect(stim_dir, proto)
    by_pair = {s.get("selected_pair"): s for s in scenes if isinstance(s, dict) and s.get("selected_pair")}
    rows, copies, unreviewed = [], [], []
    for role, sid, scene in items:
        if ":" in sid:
            row, files, probs, unrev = plan_library(stim_dir, role, sid, scene, by_pair)
        else:
            row, files, probs, unrev = plan_catalog(stim_dir, role, sid)
        problems += probs
        if row is None:
            continue
        rows.append(row)
        copies.append((row["pair_id"], files))
        if unrev:
            unreviewed.append(sid)
    print(f"刺激集 {rel}：{len(rows)} 个刺激（" + "，".join(
        f"{r}={sum(1 for x in rows if x['role'] == r)}" for r in ROLES if any(x["role"] == r for x in rows))
          + f"），线 {line}，来源 {stim_dir}")
    for r in rows:
        print(f"  {r['role']:<8} {r['stimulus_id']:<36} {r['condition']:<5} sha {r['sha'][:8] or '-':<8} "
              f"复核 {'-' if r['review_verdict'] is None else (r['review_verdict'] or '未复核')}")
    if unreviewed and not args.allow_unreviewed:
        problems.append(f"视频线有 {len(unreviewed)} 个视频没有有效的人工复核（{', '.join(unreviewed[:6])}"
                        f"{'…' if len(unreviewed) > 6 else ''}）：在 ③ 逐个看过后点「视频可用」，"
                        "或确认后加 --allow-unreviewed")
    if not rows:
        problems.append("没有可冻结的刺激")
    if problems:
        print("\n[拒绝冻结]", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if args.dry_run:
        print("\n[dry-run] 检查通过，没有复制任何文件")
        return 0

    os.makedirs(os.path.join(stim_dir, "releases"), exist_ok=True)
    tmp = os.path.join(stim_dir, "releases", f".{rel}.tmp-{int(time.time() * 1000)}")
    file_info = {}
    try:
        for pid, files in copies:
            d = os.path.join(tmp, pid)
            os.makedirs(d, exist_ok=True)
            for name, src in files.items():
                dst = os.path.join(d, name)
                if not os.path.exists(dst):
                    shutil.copy2(src, dst)
                    s256 = digest(dst, "sha256")
                    if s256 != digest(src, "sha256"):
                        raise OSError(f"复制后校验不一致：{src}")
                    file_info[(pid, name)] = {"sha256": s256, "bytes": os.path.getsize(dst)}
        sha_errs = []
        for r, (pid, files) in zip(rows, copies):
            r["files"] = {name: file_info[(pid, name)] for name in files}
            media = os.path.basename(r["file"]) if r["file"] else ""
            r["sha256"] = r["files"][media]["sha256"] if media in r["files"] else ""
            err = check_row_sha(r, os.path.join(tmp, pid))      # 审查 2026-11-26：副本 md5 / sha1 == 该行 sha
            if err:
                sha_errs.append(err)
        if sha_errs:
            raise FreezeError("\n".join(f"  - {e}" for e in sha_errs))
        manifest = {"release_id": rel, "created_ms": int(time.time() * 1000), "created_by": "freeze_stimuli.py",
                    "allow_unreviewed": bool(args.allow_unreviewed and unreviewed), "unreviewed": unreviewed,
                    "line": line, "protocol": proto, "n_stimuli": len(rows), "stimuli": rows}
        write_json_atomic(os.path.join(tmp, "manifest.json"), manifest)
        with open(os.path.join(tmp, "manifest.csv"), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(CSV_COLS)
            for r in rows:
                w.writerow(["" if r.get(c) is None else r.get(c) for c in CSV_COLS])
        os.replace(tmp, dest)
    except FreezeError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"\n[拒绝冻结] 复制后的核对不通过（没有留下任何文件）：\n{e}", file=sys.stderr)
        return 1
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    total = sum(v["bytes"] for v in file_info.values())
    n_ro, ro_bad = mark_read_only(dest)                       # 审查 2026-11-26：冻结后只读
    print(f"\n[已冻结] {dest}（{len(file_info)} 个文件，{total / 1e6:.1f} MB；{n_ro} 个文件已设为只读）")
    if ro_bad:
        print(f"  [警告] {len(ro_bad)} 个文件没能设为只读：{', '.join(ro_bad[:4])}", file=sys.stderr)
    print(f"  以后可随时核对：python DataSet/MyDataSet/freeze_stimuli.py --verify {rel}")
    if manifest["allow_unreviewed"]:
        print(f"  [注意] 含 {len(unreviewed)} 个没有人工复核的视频（manifest allow_unreviewed: true）")
    if args.set_protocol:
        cur = read_json(proto_path)
        if not isinstance(cur, dict):
            print(f"[错误] 冻结已完成，但重读 {proto_path} 失败，stimulus_release 没设", file=sys.stderr)
            return 1
        cur["stimulus_release"] = rel
        write_json_atomic(proto_path, cur)
        print(f"  protocol.json 的 stimulus_release = {rel}")
    else:
        print(f"  正式采集前在 ④ 或用 --set-protocol 把 stimulus_release 设为 {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
