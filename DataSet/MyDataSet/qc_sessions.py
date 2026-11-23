"""逐场会话质控（只读，正式链路第 1 步；约定 §4.2，审查 D12）。

正式链路（Docs/采集链路真机化_接口约定_2026-11-22.md §4.1）：
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --out CoreCode/backend/Eval/yield.json
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso

每场一行：
    hz          实测帧率：相邻 headset_ms（没有该列时用 timestamp_ms）差的中位数换算；hz_meta = meta.fea_rate_measured
    gaps        相邻帧间隔 > --gap-s（默认 0.5 s）的缺口数，max_gap_s 最大缺口（只算 ft_src ≠ 2 的帧）
    dup         重复帧比例：有 sdk_ms 时按 sdk_ms 与上一帧相同判断，否则按 70 维整行与上一帧相同判断
    offset      timestamp_ms − headset_ms 的范围（头显批量行），span 过大说明时钟偏移在漂
    ft_src      面部数据来源构成 v(视觉)/a(音频)/u(未知)/-(旧数据无该列)，音频行不计入覆盖率
    onset_src   各试次 onset 来源计数；quality 各质量取值计数（ok / bad / not_shown / skipped / interrupted）
    usable      可用试次 / 试次数（quality == ok 且 attempt == 1 且已评分；旧数据沿用 quality != bad）
    posed       可用表演段 / posed.csv 总段数（capture_io.posed_usable）；int = 判为 posed_interrupted 的段数，
                retry = 后端补做（posed_retry 事件）次数，short / long = 截断 / 异常长的段数
    auto_pause  events.csv 里 auto_pause 事件数（括号里是开始暂停时的原因，↑ 后是暂停中的原因升级）
                （另计 app_restart / transport / ack_late）；focus = App 失焦次数
                （focus 事件 lost / paused：受试者按 Meta 键进系统菜单等），herr = 头显报错（headset_error）次数
    sha         同一 stimulus_id 在纳入的会话里有多个版本（stimulus.csv 的 sha 列；旧会话按 meta.playlist 补）
                → 警告：重新生成过的刺激，统计 / 训练时别混在一起
    missing     缺失的会话文件；review / kind / status / pilot 标记
默认与其他读取脚本一样跳过 review exclude、kind=compare、pilot 会话（只在开头列出），--all 时全部列出并标注。

用法：
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture --all --json qc.json
    python DataSet/MyDataSet/qc_sessions.py --json            # JSON 打到标准输出（不打表格）
"""
import argparse
import json
import os
import sys
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture_io as cio                                                      # noqa: E402


def fea_qc(path, gap_s):
    """fea.csv → 帧率 / 缺口 / 重复帧 / 时钟偏移 / ft_src 构成。没有 fea.csv 返回 None。"""
    fd = cio.load_fea(path, drop_audio=False, dedupe_api=False)
    if fd is None:
        return None
    out = {"rows": len(fd), "rows_raw": fd.stats["n_raw"], "bad_rows": fd.stats["n_bad_row"]}
    ft = fd.cols.get("ft_src")
    if ft is not None:
        out["ft_src"] = {"visual": int((ft == 1).sum()), "audio": int((ft == 2).sum()),
                         "unknown": int((~np.isin(ft, [1, 2])).sum())}
        vis = ft != cio.FT_SRC_AUDIO
    else:
        out["ft_src"] = None
        vis = np.ones(len(fd), dtype=bool)
    src = fd.source
    batch = (src == "headset_batch") if src is not None else np.ones(len(fd), dtype=bool)
    if src is not None:
        out["source"] = dict(Counter(src.tolist()))
    hms = fd.cols.get("headset_ms")
    # 实测帧率：头显时钟（采样时钟）优先；服务器时钟 = 头显 + 偏移，偏移一变就会抖
    if hms is not None and np.isfinite(hms[batch]).sum() >= 2:
        h = np.sort(hms[batch & np.isfinite(hms)])
        out["hz"] = cio.measured_rate_hz(h)
    else:
        out["hz"] = cio.measured_rate_hz(fd.ts)
    t = fd.ts[vis]
    if len(t) >= 2:
        d = np.diff(t) / 1000.0
        big = d[d > gap_s]
        out.update(gaps=int(len(big)), max_gap_s=round(float(d.max()), 3),
                   dur_min=round((t[-1] - t[0]) / 60000.0, 2))
    else:
        out.update(gaps=0, max_gap_s=None, dur_min=0.0)
    sdk = fd.cols.get("sdk_ms")
    if sdk is not None and np.isfinite(sdk).sum() >= 2:
        s = sdk[np.isfinite(sdk)]
        out["dup_ratio"] = round(float((np.diff(s) == 0).sum()) / len(s), 4)
        out["dup_by"] = "sdk_ms"
    elif len(fd) >= 2:
        same = np.all(fd.feats[1:] == fd.feats[:-1], axis=1)
        out["dup_ratio"] = round(float(same.sum()) / len(fd), 4)
        out["dup_by"] = "row"
    else:
        out["dup_ratio"], out["dup_by"] = None, ""
    if hms is not None:
        ok = batch & np.isfinite(hms)
        if ok.any():
            off = fd.ts[ok] - hms[ok]
            out["offset_ms"] = {"min": int(off.min()), "max": int(off.max()), "span": int(off.max() - off.min())}
    out.setdefault("offset_ms", None)
    out["has_gaze"] = fd.has(*cio.GAZE_COLS)
    if out["has_gaze"]:
        g = fd.cols["gaze_l_yaw"]
        out["gaze_valid"] = round(float(np.isfinite(g).mean()), 3)
    out["has_head"] = fd.has(*cio.HEAD_COLS)
    return out


def posed_qc(sdir, meta, events):
    """posed.csv → 可用段数 / 总段数、被打断段数、不可用原因、缺可用段的类别、补做（posed_retry）次数。

    可用与否按 capture_io.posed_usable；n_posed_interrupted 数的是判为 posed_interrupted 的段（约定 2.8 / 4.2 节，
    与网页 QC 的 _session_qc 一致）：先命中 posed_short 的截断段即使 interrupted=1 也只算 short，各原因不重复计数。
    """
    rows = cio.posed_rows(sdir, meta, events)
    usable_emos = {r.get("emotion") for r, ok, _ in rows if ok}
    return {
        "n_posed": len(rows),
        "n_posed_usable": sum(1 for _, ok, _ in rows if ok),
        "n_posed_interrupted": sum(1 for _, _, why in rows if why == "posed_interrupted"),
        "posed_dropped": dict(Counter(why for _, ok, why in rows if not ok)),
        "posed_missing": [c for c in cio.CLASS_NAMES if c not in usable_emos] if rows else [],
        "n_posed_retry": cio.count_events(events, "posed_retry"),
    }


def session_qc(s, gap_s):
    sdir = s["dir"]
    meta, review = s["meta"], s["review"]
    stim = cio.read_csv(os.path.join(sdir, "stimulus.csv"))
    reports = cio.reports_by_trial(cio.read_csv(os.path.join(sdir, "selfreport.csv")))
    events = cio.read_csv(os.path.join(sdir, "events.csv"))
    new_fmt = cio.is_new_stimulus_format(stim)
    has_trial = bool(stim) and "trial" in stim[0]
    usable = sum(1 for r in stim if has_trial and cio.trial_usable(r, str(r.get("trial") or "") in reports, new_fmt)[0])
    pl_sha = cio.playlist_sha_by_trial(meta)
    settings = meta.get("settings") or {}
    expect = ["meta.json", "fea.csv", "events.csv"]
    if meta.get("n_trials") or meta.get("playlist"):
        expect += ["stimulus.csv", "selfreport.csv"]
    if int(cio.to_int(settings.get("posed_reps"), 0) or 0) > 0:
        expect.append("posed.csv")
    row = {
        "subject": s["subject"], "session": s["session"], "kind": s["kind"], "status": s["status"],
        "pilot": s["pilot"], "skip": s["skip"], "resumed_from": s["resumed_from"],
        "review": {k: review[k] for k in ("exclude", "exclude_reason", "pilot", "notes") if k in review},
        "missing": [f for f in expect if not os.path.exists(os.path.join(sdir, f))],
        "format": "new" if new_fmt else ("legacy" if stim else ""),
        "n_trials": len(stim), "n_rated": sum(1 for r in stim if str(r.get("trial") or "") in reports),
        "usable_trials": usable,
        "quality": dict(Counter((r.get("quality") or "?") for r in stim)),
        "onset_src": dict(Counter((r.get("onset_src") or "?") for r in stim)),
        "exposed": sum(1 for r in stim if cio.was_exposed(r)),
        "paused_ms": sum(cio.to_int(r.get("paused_ms"), 0) or 0 for r in stim),
        "rating_src": dict(Counter((r.get("rating_src") or "?") for r in reports.values())),
        **posed_qc(sdir, meta, events),
        "n_auto_pause": cio.count_events(events, "auto_pause"),
        "auto_pause_reasons": dict(Counter(e.get("detail") or "?" for e in events if e.get("event") == "auto_pause")),
        # 暂停中原因升级（auto_pause_reason 事件 "<旧>-><新>"，如 Meta 键后又摘了头显：app_unfocused->user_absent）
        "auto_pause_upgrades": dict(Counter(e.get("detail") or "?" for e in events if e.get("event") == "auto_pause_reason")),
        "n_app_restart": cio.count_events(events, "app_restart"),
        "n_transport": cio.count_events(events, "transport"),
        "n_ack_late": cio.count_events(events, "ack_late"),
        "n_focus_lost": sum(1 for e in events if e.get("event") == "focus"
                            and (e.get("detail") or "").startswith(("lost", "paused"))),
        "n_headset_error": cio.count_events(events, "headset_error"),
        "stim_sha": [[r.get("image_id") or "", cio.stim_sha(r, pl_sha)] for r in stim if r.get("image_id")],
        "hz_meta": meta.get("fea_rate_measured", meta.get("fea_rate_hz")),
        "forced_checks": meta.get("forced_checks") or [],
        "warnings": list(s["errors"]) + cio.contract_warnings(s),
    }
    fq = fea_qc(os.path.join(sdir, "fea.csv"), gap_s)
    row["fea"] = fq
    return row


def _fmt_counts(d, order=None):
    if not d:
        return "–"
    keys = [k for k in (order or []) if k in d] + sorted(k for k in d if k not in (order or []))
    return " ".join(f"{k}:{d[k]}" for k in keys)


def _short_q(d):
    ab = {"ok": "ok", "bad": "bad", "not_shown": "ns", "skipped": "sk", "interrupted": "int"}
    return " ".join(f"{ab.get(k, k)}:{v}" for k, v in sorted(d.items(), key=lambda kv: (
        cio.QUALITY_VALUES.index(kv[0]) if kv[0] in cio.QUALITY_VALUES else 9, kv[0]))) or "–"


def _posed_cell(r):
    """可用 / 总段数，后跟被打断段数（int）、补做次数（retry）、其余不可用原因（short / long）。"""
    if not r["n_posed"]:
        return "0"
    parts = [f"{r['n_posed_usable']}/{r['n_posed']}"]
    if r["n_posed_interrupted"]:
        parts.append(f"int:{r['n_posed_interrupted']}")
    if r["n_posed_retry"]:
        parts.append(f"retry:{r['n_posed_retry']}")
    for k in ("posed_short", "posed_long"):
        if r["posed_dropped"].get(k):
            parts.append(f"{k[6:]}:{r['posed_dropped'][k]}")
    return " ".join(parts)


def print_table(rows, min_hz):
    cols = ["subject", "session", "kind", "status", "pilot", "flags", "dur_min", "rows", "hz", "hz_meta",
            "gaps", "max_gap_s", "dup", "offset_span", "ft_src v/a/u", "onset_src", "quality", "usable",
            "posed", "auto_pause", "missing"]
    print("| " + " | ".join(cols) + " |")
    print("|" + "---|" * len(cols))
    for r in rows:
        fq = r["fea"] or {}
        ft = fq.get("ft_src")
        flags = []
        if r["skip"]:
            flags.append("SKIP:" + r["skip"])
        if r["review"].get("exclude"):
            flags.append("exclude")
        if r["format"] == "legacy":
            flags.append("legacy")
        if r["forced_checks"]:
            flags.append("forced")
        hz = fq.get("hz")
        cells = [r["subject"], r["session"], r["kind"] or "–", r["status"] or "–", "是" if r["pilot"] else "",
                 " ".join(flags) or "", f"{fq.get('dur_min', 0):.1f}" if fq else "–",
                 str(fq.get("rows", 0)) if fq else "0",
                 ("–" if hz is None else (f"**{hz:.1f}**" if hz < min_hz else f"{hz:.1f}")),
                 "–" if r["hz_meta"] in (None, "") else str(r["hz_meta"]),
                 str(fq.get("gaps", "–")) if fq else "–",
                 "–" if not fq or fq.get("max_gap_s") is None else f"{fq['max_gap_s']:.2f}",
                 "–" if not fq or fq.get("dup_ratio") is None else f"{fq['dup_ratio']:.1%}({fq['dup_by']})",
                 "–" if not fq or not fq.get("offset_ms") else str(fq["offset_ms"]["span"]),
                 "-" if not ft else f"{ft['visual']}/{ft['audio']}/{ft['unknown']}",
                 _fmt_counts(r["onset_src"], ["headset", "server", "timeout"]), _short_q(r["quality"]),
                 f"{r['usable_trials']}/{r['n_trials']}", _posed_cell(r),
                 str(r["n_auto_pause"]) + (f" ({_fmt_counts(r['auto_pause_reasons'])})" if r["n_auto_pause"] else "")
                 + (f" ↑{_fmt_counts(r['auto_pause_upgrades'])}" if r["auto_pause_upgrades"] else "")
                 + (f" focus:{r['n_focus_lost']}" if r["n_focus_lost"] else "")
                 + (f" herr:{r['n_headset_error']}" if r["n_headset_error"] else ""),
                 ",".join(r["missing"]) or ""]
        print("| " + " | ".join(cells) + " |")


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="逐场会话质控（只读）：帧率 / 缺口 / 重复帧 / 时钟偏移 / 质量构成 / 缺失文件")
    ap.add_argument("--root", default="DataSet/MyDataSet/Capture")
    ap.add_argument("--subjects", nargs="*", help="只看这些受试者")
    ap.add_argument("--include-pilot", action="store_true", help="保留 pilot 会话（默认跳过）")
    ap.add_argument("--all", action="store_true", help="列出全部会话（含 exclude / compare / pilot，标 SKIP）")
    ap.add_argument("--gap-s", type=float, default=0.5, help="缺口阈值（秒）")
    ap.add_argument("--min-hz", type=float, default=25.0, help="实测帧率低于此值加粗提示（与开始前检查 fea_hz 一致）")
    ap.add_argument("--json", nargs="?", const="-", default=None,
                    help="输出 JSON：给路径则另存文件，不给路径则打到标准输出（代替表格）")
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        print(f"[错误] 找不到采集根目录：{args.root}", file=sys.stderr)
        raise SystemExit(2)
    sessions = cio.list_sessions(args.root, include_pilot=args.include_pilot, subjects=args.subjects)
    to_stdout_json = args.json == "-"
    if not to_stdout_json and not args.all:
        cio.report_skipped(sessions)
    shown = [s for s in sessions if args.all or not s["skip"]]
    rows = [session_qc(s, args.gap_s) for s in shown]
    warns = cio.subject_id_warnings(sessions)
    for r in rows:
        fq = r["fea"] or {}
        tag = f"{r['subject']}/{r['session']}"
        warns += [f"{tag}：{w}" for w in r["warnings"]]
        if fq.get("hz") is not None and fq["hz"] < args.min_hz:
            warns.append(f"{tag}：实测帧率 {fq['hz']:.1f} Hz < {args.min_hz:g}")
        if fq.get("ft_src") and fq["ft_src"]["audio"]:
            warns.append(f"{tag}：{fq['ft_src']['audio']} 行 ft_src=2（音频驱动），读取时丢弃")
        if r["missing"]:
            warns.append(f"{tag}：缺少 {', '.join(r['missing'])}")
        if r["forced_checks"]:
            warns.append(f"{tag}：强制开始，未通过的检查 {r['forced_checks']}")
        if r["n_app_restart"]:
            warns.append(f"{tag}：头显 App 中途重启 {r['n_app_restart']} 次")
        if r["n_focus_lost"]:
            warns.append(f"{tag}：头显 App 失焦 {r['n_focus_lost']} 次（Meta 键 / 系统弹窗；重叠的试次已记 interrupted）")
        if r["n_headset_error"]:
            warns.append(f"{tag}：头显报错 {r['n_headset_error']} 次（events.csv 的 headset_error）")
        if r["posed_dropped"]:
            warns.append(f"{tag}：表演段 {r['n_posed'] - r['n_posed_usable']}/{r['n_posed']} 段不可用（"
                         + "，".join(f"{k}={v}" for k, v in sorted(r["posed_dropped"].items())) + "）"
                         + (f"，缺可用表演：{', '.join(r['posed_missing'])}" if r["posed_missing"] else ""))

    warns += cio.sha_warnings([(sid, sha, f"{r['subject']}/{r['session']}")
                               for r in rows if not r["skip"] for sid, sha in r["stim_sha"]])

    if to_stdout_json:
        print(json.dumps({"sessions": rows, "warnings": warns}, ensure_ascii=False, indent=1))
        return
    if not rows:
        print(f"[无数据] {args.root} 下没有会话")
        raise SystemExit(1)
    print(f"\n# 会话质控：{args.root}（{len(rows)} 场）\n")
    print_table(rows, args.min_hz)
    tot = Counter()
    for r in rows:
        if not r["skip"]:
            tot["usable"] += r["usable_trials"]
            tot["trials"] += r["n_trials"]
            tot["auto_pause"] += r["n_auto_pause"]
    print(f"\n合计（不含跳过的会话）：可用试次 {tot['usable']} / {tot['trials']}，自动暂停 {tot['auto_pause']} 次")
    print(f"可用试次规则：{cio.USABLE_RULE}")
    if warns:
        print("\n## 警告")
        for w in warns:
            print(f"- {w}")
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"sessions": rows, "warnings": warns}, f, ensure_ascii=False, indent=1)
        print(f"\n[已保存] {args.json}")


if __name__ == "__main__":
    main()
