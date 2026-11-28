"""逐场会话质控（只读，正式链路第 1 步；约定 §4.2，审查 D12；v3 规格 §M / §H / §H2）。

正式链路（Docs/采集链路真机化_接口约定_2026-11-22.md §4.1）：
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --out CoreCode/backend/Eval/yield.json
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso

表 1（采集质量）每场一行：
    hz          实测帧率：相邻 headset_ms（没有该列时用 timestamp_ms）差的中位数换算；hz_meta = meta.fea_rate_measured
    sensor_hz   sdk_ms 去重后的帧率（面部追踪真正的更新率；头显照常发行但 sdk_ms 不变 = 传感器冻结）
    freeze_s    sdk_ms 连续不变、行却还在来的最长时长（秒，按 headset_ms，没有时按 timestamp_ms）
    gaps        相邻帧间隔 > --gap-s（默认 0.5 s）的缺口数，max_gap_s 最大缺口（只算 ft_src ≠ 2 的帧）
    dup         重复帧比例：有 sdk_ms 时按 sdk_ms 与上一帧相同判断，否则按 70 维整行与上一帧相同判断
    offset      timestamp_ms − headset_ms 的范围（头显批量行），span 过大说明时钟偏移在漂
    ft_src      面部数据来源构成 v(视觉)/a(音频)/u(未知)/-(旧数据无该列)，音频行不计入覆盖率
    onset_src   各试次 onset 来源计数；quality 各质量取值计数（ok / bad / not_shown / skipped / interrupted / aborted）
    usable      可用试次 / 正式试次数（capture_io.trial_usable：quality == ok 且 attempt == 1 且已评分且不是
                practice / closing 且以前没看过；旧数据沿用 quality != bad）；practice / closing 另计
    posed       可用表演段 / posed.csv 总段数（capture_io.posed_usable）；int = 判为 posed_interrupted 的段数，
                retry = 后端补做（posed_retry 事件）次数，short / long = 截断 / 异常长的段数
    auto_pause  events.csv 里 auto_pause 事件数（括号里是开始暂停时的原因，↑ 后是暂停中的原因升级）
                （另计 app_restart / transport / ack_late）；focus = App 失焦次数
                （focus 事件 lost / paused：受试者按 Meta 键进系统菜单等），herr = 头显报错（headset_error）次数
表 2（完整性与结论，spec §M / §H2）每场一行：
    status / stop   meta.status（非 done 加粗）、stop_reason（+ note）
    verdict         ok / resume_recommended / below_min_trials / posed_incomplete / check_data（规则同后端 _session_qc，
                    按此顺序取第一个成立的；reasons 列出全部成立的）。below_min_trials 只对正式会话判
    leftovers       会话目录残留的 *.pending.csv / *.tmp / *.merged.json（暂存行没并回 / 写到一半）
    manifest        manifest.json 校验：ok / changed:<文件>（会话结束后被改过）/ missing / 无
    sr/stim         selfreport.csv 与 stimulus.csv 不一致（有自评无试次行、刺激对不上、重复提交）
    counts          meta.json 计数与文件不符（n_rated、fea_rows、playlist 已记录试次数 vs stimulus.csv 行数）
    ack_no_row      有 ack 事件但 stimulus.csv 没有行的曝光（后端崩溃；重启后会补 aborted 行）
    gap_s           暂停 / 休息以外最长的 blendshape 空档（秒；> 2 s 判 check_data）
    dropped         meta.headset.dropped_total（头显丢弃的 blendshape 行）/ fea_dropped 事件数
    forced          强制开始时没通过的检查（meta.forced_checks）
    backup          backup.json：已备份 n/m（verified 目标数 / 目标数）或「未备份」
    sha             同一 stimulus_id 在纳入的会话里有多个版本 → 警告：重新生成过的刺激，统计 / 训练时别混在一起
默认与其他读取脚本一样跳过 withdrawn / meta_unreadable / review exclude / kind=compare / pilot / norming / no_consent
会话（只在开头列出），--all 时全部列出并标注。

用法：
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
    python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture --all --json qc.json
    python DataSet/MyDataSet/qc_sessions.py --json            # JSON 打到标准输出（不打表格）
"""
import argparse
import json
import os
import sys
import time
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture_io as cio                                                      # noqa: E402

VERDICTS = ("resume_recommended", "below_min_trials", "posed_incomplete", "check_data")
RESUME_WINDOW_MS = 2 * 3600 * 1000       # 结束 ≤ 2 h 才建议续跑（spec H2）
GAP_CHECK_S = 2.0                        # 暂停以外 blendshape 空档 > 2 s → check_data
RESUMABLE_STOP = ("technical", "operator")


def fea_qc(path, gap_s):
    """fea.csv → 帧率 / 缺口 / 重复帧 / 时钟偏移 / ft_src 构成 / sdk_ms 冻结。没有 fea.csv 返回 None。

    另返回 "_ts"（排序后的服务器时间戳，只给本脚本算暂停以外的空档，不进 JSON）。
    """
    fd = cio.load_fea(path, drop_audio=False, dedupe_api=False, dedupe_sdk=False)
    if fd is None:
        return None
    out = {"rows": len(fd), "rows_raw": fd.stats["n_raw"], "bad_rows": fd.stats["n_bad_row"],
           "bad_len": fd.stats.get("n_bad_len", 0)}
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
    out["_ts"] = t
    if len(t) >= 2:
        d = np.diff(t) / 1000.0
        big = d[d > gap_s]
        out.update(gaps=int(len(big)), max_gap_s=round(float(d.max()), 3),
                   dur_min=round((t[-1] - t[0]) / 60000.0, 2))
    else:
        out.update(gaps=0, max_gap_s=None, dur_min=0.0)
    sdk = fd.cols.get("sdk_ms")
    out["sensor_hz"] = out["sdk_freeze_s"] = None
    if sdk is not None and np.isfinite(sdk).sum() >= 2:
        okm = np.isfinite(sdk)
        s = sdk[okm]
        out["dup_ratio"] = round(float((np.diff(s) == 0).sum()) / len(s), 4)
        out["dup_by"] = "sdk_ms"
        out["sensor_hz"] = cio.measured_rate_hz(np.unique(s))
        # 冻结：sdk_ms 连续相同的一段行，首行到末行的时长（行照常到达、传感器值没更新）
        clock = hms[okm] if hms is not None and np.isfinite(hms[okm]).all() else fd.ts[okm].astype("float64")
        change = np.r_[True, s[1:] != s[:-1]]
        starts = np.where(change)[0]
        ends = np.r_[starts[1:] - 1, len(s) - 1]
        dur = clock[ends] - clock[starts]
        out["sdk_freeze_s"] = round(float(dur.max()) / 1000.0, 3) if len(dur) else 0.0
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
    usable_emos = Counter(r.get("emotion") for r, ok, _ in rows if ok)
    return {
        "n_posed": len(rows),
        "n_posed_usable": sum(1 for _, ok, _ in rows if ok),
        "n_posed_interrupted": sum(1 for _, _, why in rows if why == "posed_interrupted"),
        "posed_dropped": dict(Counter(why for _, ok, why in rows if not ok)),
        "posed_missing": [c for c in cio.CLASS_NAMES if c not in usable_emos] if rows else [],
        "posed_by_class": {c: usable_emos.get(c, 0) for c in cio.CLASS_NAMES},
        "posed_classes_ok": sum(1 for c in cio.CLASS_NAMES if usable_emos.get(c, 0) > 0),
        "n_posed_retry": cio.count_events(events, "posed_retry"),
    }


def _sr_issues(stim, sr_rows, reports):
    """selfreport.csv 与 stimulus.csv 的一致性：有自评没有试次行、自评的刺激与试次行不同、同一 trial 多次提交。"""
    by_trial = {}
    for r in stim:
        by_trial.setdefault(str(r.get("trial") or ""), []).append(r)
    out = []
    dup = Counter(str(r.get("trial") or "") for r in sr_rows)
    for t, n in sorted(dup.items(), key=lambda kv: cio.to_int(kv[0], 0) or 0):
        if t and n > 1:
            out.append(f"trial {t} 自评提交了 {n} 次（读取取最后一次）")
    for t, rep in sorted(reports.items(), key=lambda kv: cio.to_int(kv[0], 0) or 0):
        rows = by_trial.get(t)
        img = rep.get("image_id") or ""
        if not rows:
            out.append(f"trial {t} 有自评（{img}），stimulus.csv 没有该试次")
        elif img and all((r.get("image_id") or "") != img for r in rows):
            out.append(f"trial {t} 自评的刺激 {img} ≠ stimulus.csv 的 {rows[0].get('image_id') or '?'}")
    return out


def _count_issues(meta, status, stim, reports, fq):
    """meta.json 计数与文件不符。只在会话已正常收尾（done / stopped / error）时按「相等」核对；
    running / aborted 的 meta 只在试次结束时写，落后于文件是正常的，此时只查文件比 meta 少的情况。"""
    out = []
    closed = status in ("done", "stopped", "error")
    n_rated = cio.to_int(meta.get("n_rated"))
    if n_rated is not None and (n_rated != len(reports) if closed else len(reports) < n_rated):
        out.append(f"meta.n_rated={n_rated}，selfreport.csv 有 {len(reports)} 个试次")
    fea_rows = cio.to_int(meta.get("fea_rows"))
    have = (fq or {}).get("rows_raw", 0)
    if fea_rows is not None and (fea_rows != have if closed else have < fea_rows):
        out.append(f"meta.fea_rows={fea_rows}，fea.csv 有 {have} 行")
    pl = meta.get("playlist")
    if isinstance(pl, list) and pl:
        logged = sum(1 for p in pl if isinstance(p, dict) and p.get("quality") and p.get("quality") != "aborted")
        rows = sum(1 for r in stim if (r.get("quality") or "") != "aborted")
        if logged != rows if closed else rows < logged:
            out.append(f"meta.playlist 里已结束的试次 {logged} 个，stimulus.csv 有 {rows} 行（不含 aborted 补行）")
    return out


AUTO_PAUSE_LEAD_MS = 5000    # 自动暂停要停传约 4 s 才判出（fea_stalled / headset_offline）：暂停前这段空档算暂停的


def _max_gap_outside_pauses(events, fq):
    """暂停 / 休息 / App 失焦以外最长的 blendshape 空档（秒）。会话范围 = 第一条阶段事件 → 最后一条事件。

    自动暂停（auto_pause）的区间往前多算 AUTO_PAUSE_LEAD_MS：停传到判出自动暂停之间的空档是同一次掉线，
    不另算成「暂停以外的空档」。
    """
    t = (fq or {}).get("_ts")
    prows = cio.phase_rows(events)
    all_ts = [x for x in (cio.to_int(e.get("ts_ms")) for e in events) if x is not None]
    if not prows or not all_ts:
        return None
    lo, hi = prows[0][0], max(all_ts)
    lead = [(t0 - AUTO_PAUSE_LEAD_MS, t0) for t0 in (cio.to_float(e.get("ts_ms")) for e in events
                                                     if e.get("event") == "auto_pause") if t0 is not None]
    excl = sorted(cio.excluded_intervals(events) + cio.phase_spans(events, "break")
                  + cio.phase_spans(events, "done") + lead)
    gap, _at = cio.max_gap_outside(t, lo, hi, excl)
    return round(gap / 1000.0, 3)


def session_qc(s, gap_s, prior=None):
    sdir = s["dir"]
    meta, review = s["meta"], s["review"]
    stim = cio.read_csv(os.path.join(sdir, "stimulus.csv"))
    sr_rows = cio.read_csv(os.path.join(sdir, "selfreport.csv"))
    reports = cio.reports_by_trial(sr_rows)
    events = cio.read_csv(os.path.join(sdir, "events.csv"))
    new_fmt = cio.is_new_stimulus_format(stim)
    has_trial = bool(stim) and "trial" in stim[0]
    seen_before = (prior or {}).get((s["subject"], s["session"]), {})
    main = [r for r in stim if cio.is_main_trial(r)]
    usable = sum(1 for r in main if has_trial and cio.trial_usable(
        r, str(r.get("trial") or "") in reports, new_fmt, prior=seen_before.get(r.get("image_id") or "", 0))[0])
    pl_sha = cio.playlist_sha_by_trial(meta)
    settings = meta.get("settings") or {}
    expect = ["meta.json", "fea.csv", "events.csv"]
    if meta.get("n_trials") or meta.get("playlist"):
        expect += ["stimulus.csv", "selfreport.csv"]
    if int(cio.to_int(settings.get("posed_reps"), 0) or 0) > 0 and s.get("purpose") != "norming" \
            and s["status"] == "done":                # 表演校准默认在最后：中途停止 / 崩溃的会话没有 posed.csv 是正常的
        expect.append("posed.csv")
    hs = meta.get("headset") or {}
    usable_by_cond = Counter()
    for r in main:
        if has_trial and cio.trial_usable(r, str(r.get("trial") or "") in reports, new_fmt,
                                          prior=seen_before.get(r.get("image_id") or "", 0))[0]:
            usable_by_cond[cio.row_condition(r) or "?"] += 1
    playlist = [p for p in (meta.get("playlist") or []) if isinstance(p, dict)]
    pl_main = [p for p in playlist if (p.get("trial_class") or "") not in cio.NON_MAIN_CLASSES]
    done_main = {p.get("stimulus_id") for p in pl_main if p.get("status") == "rated" and p.get("quality") == "ok"}
    done_main |= {r.get("image_id") for r in main if (r.get("quality") or "") == "ok"
                  and str(r.get("trial") or "") in reports}
    planned_main = sorted({p.get("stimulus_id") for p in pl_main if p.get("stimulus_id")})
    row = {
        "subject": s["subject"], "session": s["session"], "kind": s["kind"], "status": s["status"],
        "purpose": s.get("purpose", ""), "pilot": s["pilot"], "skip": s["skip"], "resumed_from": s["resumed_from"],
        "meta_src": s.get("meta_src", ""),
        "review": {k: review[k] for k in ("exclude", "exclude_reason", "pilot", "notes", "withdrawn",
                                          "withdrawn_reason") if k in review},
        "missing": [f for f in expect if not os.path.exists(os.path.join(sdir, f))],
        "format": "new" if new_fmt else ("legacy" if stim else ""),
        "n_trials": len(main), "n_practice": sum(1 for r in stim if cio.trial_class_of(r) == "practice"),
        "n_closing": sum(1 for r in stim if cio.trial_class_of(r) == "closing"),
        "n_rated": sum(1 for r in main if str(r.get("trial") or "") in reports),
        "usable_trials": usable, "usable_by_condition": dict(usable_by_cond),
        "planned_main": len(planned_main),
        "unfinished_main": [sid for sid in planned_main if sid not in done_main],
        "n_prior_exposed": sum(1 for r in main if seen_before.get(r.get("image_id") or "", 0)),
        "quality": dict(Counter((r.get("quality") or "?") for r in stim)),
        "onset_src": dict(Counter((r.get("onset_src") or "?") for r in stim)),
        "exposed": sum(1 for r in stim if cio.was_exposed(r)),
        "ack_no_row": [f"{t}:{sid}" for t, sid, _ in cio.ack_without_row(stim, events)],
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
        "n_fea_dropped_events": cio.count_events(events, "fea_dropped"),
        "n_foreign_instance": cio.count_events(events, "foreign_instance"),
        "n_op_note": cio.count_events(events, "op_note"),
        "n_reconstructed": cio.count_events(events, "reconstructed"),
        "stim_sha": [[r.get("image_id") or "", cio.stim_sha(r, pl_sha)] for r in stim if r.get("image_id")],
        "hz_meta": meta.get("fea_rate_measured", meta.get("fea_rate_hz")),
        "sensor_hz_meta": hs.get("sensor_hz", meta.get("fea_sensor_hz")),
        "forced_checks": meta.get("forced_checks") or [],
        "stop_reason": str(meta.get("stop_reason") or ""), "stop_note": str(meta.get("stop_note") or ""),
        "error": str(meta.get("error") or ""),
        "dropped_total": hs.get("dropped_total"), "backlog_at_close": hs.get("backlog_at_close"),
        "unmerged_files": list(meta.get("unmerged_files") or []),
        "write_warnings": list(meta.get("write_warnings") or []),
        "ended_ms": cio.to_int(meta.get("ended_ms") or meta.get("aborted_ms") or meta.get("updated_ms")),
        "leftovers": cio.session_leftovers(sdir),
        "manifest": cio.manifest_check(sdir),
        "backup": cio.backup_status(sdir),
        "sr_issues": _sr_issues(stim, sr_rows, reports),
        "warnings": list(s["errors"]) + cio.contract_warnings(s),
    }
    row["manifest"].pop("ok", None)
    fq = fea_qc(os.path.join(sdir, "fea.csv"), gap_s)
    row["count_issues"] = _count_issues(meta, s["status"], stim, reports, fq)
    row["max_fea_gap_s"] = _max_gap_outside_pauses(events, fq)
    if fq is not None:
        fq.pop("_ts", None)
    row["fea"] = fq
    row["posed_planned"] = (int(cio.to_int(settings.get("posed_reps"), 0) or 0) > 0
                            and s.get("purpose") != "norming")
    # 结尾部分（add_verdicts 判 end_only 续跑用，同后端 _session_qc_base / _resume_plan；add_verdicts 之后去掉）
    row["_has_snapshot"] = isinstance(meta.get("protocol"), dict)
    row["_closing_planned"] = sorted({str(p.get("stimulus_id") or "") for p in playlist
                                      if (p.get("trial_class") or "") == "closing" and p.get("stimulus_id")})
    row["_shown"] = sorted(cio.session_exposures(sdir, stim, events))
    row["_rest_end_planned"] = (cio.to_float(settings.get("rest_end_s"), 0.0) or 0.0) > 0
    row["_rest_end_done"] = _rest_end_completed(events)
    return row


def _rest_end_completed(events):
    """同后端 playback._rest_end_completed：phase=rest、detail=end 的 phase 事件之后（按 ts_ms 稳定排序），在
    stop / stopped / error 之前又有 phase 事件或 done 事件 = 结束静息做完（跳过也算）；被停止 / 崩溃打断的不算。"""
    started = False
    for e in sorted(events, key=lambda e: cio.to_float(e.get("ts_ms"), 0.0) or 0.0):
        ev = e.get("event") or ""
        if ev == "phase" and e.get("phase") == "rest" and (e.get("detail") or "") == "end":
            started = True
            continue
        if not started:
            continue
        if ev in ("phase", "done"):
            return True
        if ev in ("stop", "stopped", "error"):
            started = False
    return False


def add_verdicts(rows, now_ms=None):
    """spec H2 的结论（与后端 _session_qc 同一规则；只读文件，不调后端）：
      resume_recommended  status 为 error / aborted，或 stopped 且 stop_reason ∈ {technical, operator}（旧会话没记原因
                          按 operator），结束 ≤ 2 h，还没有被续跑过，且还有没完成的正式试次——或正式试次都已完成、
                          结尾部分没做完（后端 _resume_plan end_only 有事可做：计划了表演校准、不是 norming 且续跑链上
                          7 类没齐；有没曝光过的结束刺激；计划了结束静息且链上没做完；要有流程快照 meta.protocol）
      below_min_trials    （只对正式会话）该受试者所有正式会话的可用试次之和 < MIN_TRIALS
      posed_incomplete    计划了表演校准（posed_reps > 0、不是 norming）但可用的类别 < 7（按整条续跑链合计：
                          原会话中途停止、续跑那场做完了表演，两场都不算 incomplete）
      check_data          有 unmerged_files / write_warnings / 残留暂存文件 / manifest 校验不过 /
                          暂停以外 blendshape 空档 > 2 s
    """
    now_ms = now_ms or int(time.time() * 1000)
    resumed = {(r["subject"].lower(), r["resumed_from"]) for r in rows if r["resumed_from"]}
    # 续跑链：表演校准可能在链上的另一场做完（原会话中途停止、续跑那场做了表演）→ 按整条链的可用类别判 posed_incomplete
    by_key = {(r["subject"].lower(), r["session"]): r for r in rows}

    def _root(r):
        seen = set()
        while r["resumed_from"] and (r["subject"].lower(), r["resumed_from"]) in by_key and r["session"] not in seen:
            seen.add(r["session"])
            r = by_key[(r["subject"].lower(), r["resumed_from"])]
        return (r["subject"].lower(), r["session"])
    chain_posed = {}
    for r in rows:
        acc = chain_posed.setdefault(_root(r), Counter())
        acc.update({c: n for c, n in r["posed_by_class"].items() if n})
    for r in rows:
        r["posed_classes_ok_chain"] = sum(1 for c in cio.CLASS_NAMES if chain_posed[_root(r)].get(c))

    def _end_left(r):
        """正式试次都已完成时续跑还要补的结尾部分（同后端 _add_verdicts / _resume_plan end_only，按本场及其前序会话）。"""
        if not r.get("_has_snapshot"):
            return []
        anc, k, seen = [], (r["subject"].lower(), r["session"]), set()
        while k in by_key and k[1] not in seen:
            seen.add(k[1])
            anc.append(by_key[k])
            k = (k[0], by_key[k]["resumed_from"] or "")
        left = []
        if r["posed_planned"]:
            posed = Counter()
            for a in anc:
                posed.update({c: n for c, n in a["posed_by_class"].items() if n})
            n_ok = sum(1 for c in cio.CLASS_NAMES if posed.get(c))
            if n_ok < len(cio.CLASS_NAMES):
                left.append(f"表演校准 {n_ok}/{len(cio.CLASS_NAMES)} 类")
        shown = {x for a in anc for x in a.get("_shown") or []}
        closing = {x for a in anc for x in a.get("_closing_planned") or []} - shown
        if closing:
            left.append(f"结束刺激 {len(closing)} 个没放")
        if r.get("_rest_end_planned") and not any(a.get("_rest_end_done") for a in anc):
            left.append("结束静息没做完")
        return left
    subj_total = Counter()
    for r in rows:
        if r["purpose"] == "formal" and not r["skip"]:
            subj_total[r["subject"].lower()] += r["usable_trials"]
    for r in rows:
        reasons = {}
        st, why = r["status"], r["stop_reason"] or "operator"
        if ((st in ("error", "aborted") or (st == "stopped" and why in RESUMABLE_STOP))
                and r["ended_ms"] and now_ms - r["ended_ms"] <= RESUME_WINDOW_MS
                and (r["subject"].lower(), r["session"]) not in resumed):
            label = f"{st}{'（' + why + '）' if st == 'stopped' else ''}"
            left = [] if r["unfinished_main"] else _end_left(r)
            if r["unfinished_main"]:
                reasons["resume_recommended"] = (f"{label}，还有 {len(r['unfinished_main'])} 个正式刺激没完成，"
                                                 "结束不到 2 小时：建议续跑")
            elif left:
                reasons["resume_recommended"] = (f"{label}，正式试次都已完成、结尾部分没做完（{'、'.join(left)}），"
                                                 "结束不到 2 小时：建议续跑（只补结尾）")
        r["subject_usable_total"] = subj_total.get(r["subject"].lower(), 0)
        if r["purpose"] == "formal" and r["subject_usable_total"] < cio.MIN_TRIALS:
            reasons["below_min_trials"] = (f"该受试者正式会话可用试次合计 {r['subject_usable_total']} < "
                                           f"{cio.MIN_TRIALS}")
        if r["posed_planned"] and r["posed_classes_ok_chain"] < len(cio.CLASS_NAMES):
            reasons["posed_incomplete"] = (f"表演校准只有 {r['posed_classes_ok_chain']}/7 类可用"
                                           f"{'（含续跑链）' if r['posed_classes_ok_chain'] != r['posed_classes_ok'] else ''}"
                                           f"（本场缺 {', '.join(r['posed_missing']) or '全部'}）")
        cd = []
        if r["unmerged_files"]:
            cd.append(f"未并回的暂存文件 {r['unmerged_files']}")
        if r["write_warnings"]:
            cd.append(f"写盘警告 {len(r['write_warnings'])} 条")
        if any(x.endswith(".pending.csv") for x in r["leftovers"]):
            cd.append(f"残留 {[x for x in r['leftovers'] if x.endswith('.pending.csv')]}")
        if r["manifest"].get("changed") or r["manifest"].get("missing") or r["manifest"].get("error"):
            cd.append("manifest 校验不过（" + ", ".join(
                [f"改过 {x}" for x in r["manifest"].get("changed", [])]
                + [f"缺 {x}" for x in r["manifest"].get("missing", [])]
                + ([r["manifest"]["error"]] if r["manifest"].get("error") else [])) + "）")
        if r["max_fea_gap_s"] is not None and r["max_fea_gap_s"] > GAP_CHECK_S:
            cd.append(f"暂停以外 blendshape 空档 {r['max_fea_gap_s']:.1f} s > {GAP_CHECK_S:g} s")
        if cd:
            reasons["check_data"] = "；".join(cd)
        r["verdict"] = next((v for v in VERDICTS if v in reasons), "ok")
        r["verdict_reasons"] = [reasons[v] for v in VERDICTS if v in reasons]
        if r["skip"]:                     # --all 列出的被跳过会话：不进数据集，结论没有意义
            r["verdict"], r["verdict_reasons"] = "", [f"跳过（{r['skip']}），不判结论"]
    for r in rows:                        # 内部键（_end_left 要读前序会话的，全部判完再去掉）
        for k in [k for k in r if k.startswith("_")]:
            r.pop(k, None)


def _fmt_counts(d, order=None):
    if not d:
        return "–"
    keys = [k for k in (order or []) if k in d] + sorted(k for k in d if k not in (order or []))
    return " ".join(f"{k}:{d[k]}" for k in keys)


def _short_q(d):
    ab = {"ok": "ok", "bad": "bad", "not_shown": "ns", "skipped": "sk", "interrupted": "int", "aborted": "abt"}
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


def _hz(v, warn_below=None):
    if v is None:
        return "–"
    return f"**{v:.1f}**" if warn_below is not None and v < warn_below else f"{v:.1f}"


def print_table(rows, min_hz):
    cols = ["subject", "session", "kind", "purpose", "flags", "dur_min", "rows", "hz", "hz_meta", "sensor_hz",
            "freeze_s", "gaps", "max_gap_s", "dup", "offset_span", "ft_src v/a/u", "onset_src", "quality", "usable",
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
        if r["meta_src"] == "bak":
            flags.append("meta.bak")
        usable = f"{r['usable_trials']}/{r['n_trials']}"
        if r["n_practice"] or r["n_closing"]:
            usable += f" (+p{r['n_practice']} c{r['n_closing']})"
        cells = [r["subject"], r["session"], r["kind"] or "–", r["purpose"] or "–",
                 " ".join(flags) or "", f"{fq.get('dur_min', 0):.1f}" if fq else "–",
                 str(fq.get("rows", 0)) if fq else "0",
                 _hz(fq.get("hz"), min_hz),
                 "–" if r["hz_meta"] in (None, "") else str(r["hz_meta"]),
                 _hz(fq.get("sensor_hz"), 20.0),
                 "–" if fq.get("sdk_freeze_s") is None else f"{fq['sdk_freeze_s']:.2f}",
                 str(fq.get("gaps", "–")) if fq else "–",
                 "–" if not fq or fq.get("max_gap_s") is None else f"{fq['max_gap_s']:.2f}",
                 "–" if not fq or fq.get("dup_ratio") is None else f"{fq['dup_ratio']:.1%}({fq['dup_by']})",
                 "–" if not fq or not fq.get("offset_ms") else str(fq["offset_ms"]["span"]),
                 "-" if not ft else f"{ft['visual']}/{ft['audio']}/{ft['unknown']}",
                 _fmt_counts(r["onset_src"], ["headset", "server", "timeout"]), _short_q(r["quality"]),
                 usable, _posed_cell(r),
                 str(r["n_auto_pause"]) + (f" ({_fmt_counts(r['auto_pause_reasons'])})" if r["n_auto_pause"] else "")
                 + (f" ↑{_fmt_counts(r['auto_pause_upgrades'])}" if r["auto_pause_upgrades"] else "")
                 + (f" focus:{r['n_focus_lost']}" if r["n_focus_lost"] else "")
                 + (f" herr:{r['n_headset_error']}" if r["n_headset_error"] else ""),
                 ",".join(r["missing"]) or ""]
        print("| " + " | ".join(cells) + " |")


def _manifest_cell(m):
    if not m.get("has"):
        return "无"
    if m.get("error"):
        return "**读不出**"
    bad = [f"changed:{x}" for x in m.get("changed", [])] + [f"missing:{x}" for x in m.get("missing", [])]
    return ("**" + " ".join(bad) + "**") if bad else "ok"


def _backup_cell(b):
    if not b.get("has"):
        return "未备份"
    ts = time.strftime("%m-%d %H:%M", time.localtime(b["ts_ms"] / 1000)) if b.get("ts_ms") else "?"
    return f"{b['n_verified']}/{b['n_targets']} @{ts}"


def print_integrity(rows):
    cols = ["subject", "session", "status", "stop", "verdict", "leftovers", "manifest", "sr/stim", "counts",
            "ack_no_row", "gap_s", "dropped", "forced", "backup"]
    print("| " + " | ".join(cols) + " |")
    print("|" + "---|" * len(cols))
    for r in rows:
        stop = r["stop_reason"] + (f"（{r['stop_note'][:30]}）" if r["stop_note"] else "")
        drop = "–" if r["dropped_total"] is None else str(r["dropped_total"])
        if r["n_fea_dropped_events"]:
            drop += f" ev:{r['n_fea_dropped_events']}"
        cells = [r["subject"], r["session"], r["status"] if r["status"] == "done" else f"**{r['status'] or '?'}**",
                 stop or "–", r["verdict"] if r["verdict"] in ("ok", "") else f"**{r['verdict']}**",
                 " ".join(r["leftovers"]) or "–", _manifest_cell(r["manifest"]),
                 str(len(r["sr_issues"])) if r["sr_issues"] else "–",
                 str(len(r["count_issues"])) if r["count_issues"] else "–",
                 str(len(r["ack_no_row"])) if r["ack_no_row"] else "–",
                 "–" if r["max_fea_gap_s"] is None else f"{r['max_fea_gap_s']:.1f}",
                 drop, ",".join(map(str, r["forced_checks"])) or "–", _backup_cell(r["backup"])]
        print("| " + " | ".join(cells) + " |")


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="逐场会话质控（只读）：帧率 / 缺口 / 重复帧 / 时钟偏移 / 质量构成 / 缺失文件 / "
                                             "完整性与结论")
    ap.add_argument("--root", default="DataSet/MyDataSet/Capture")
    ap.add_argument("--subjects", nargs="*", help="只看这些受试者")
    ap.add_argument("--include-pilot", action="store_true", help="保留 pilot 会话（默认跳过）")
    ap.add_argument("--include-norming", action="store_true", help="保留 norming（常模评定）会话（默认跳过）")
    ap.add_argument("--all", action="store_true", help="列出全部会话（含被跳过的，标 SKIP）")
    ap.add_argument("--gap-s", type=float, default=0.5, help="缺口阈值（秒）")
    ap.add_argument("--min-hz", type=float, default=25.0, help="实测帧率低于此值加粗提示（与开始前检查 fea_hz 一致）")
    ap.add_argument("--json", nargs="?", const="-", default=None,
                    help="输出 JSON：给路径则另存文件，不给路径则打到标准输出（代替表格）")
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        print(f"[错误] 找不到采集根目录：{args.root}", file=sys.stderr)
        raise SystemExit(2)
    sessions = cio.list_sessions(args.root, include_pilot=args.include_pilot, subjects=args.subjects,
                                 include_norming=args.include_norming)
    # 以前的曝光：全部会话都算（含被跳过的）；--subjects 只看部分受试者时也按该受试者的全部会话算
    prior = cio.prior_exposure_index(cio.list_sessions(args.root, include_pilot=True, include_norming=True,
                                                       subjects=args.subjects))
    to_stdout_json = args.json == "-"
    if not to_stdout_json and not args.all:
        cio.report_skipped(sessions)
    shown = [s for s in sessions if args.all or not s["skip"]]
    rows = [session_qc(s, args.gap_s, prior) for s in shown]
    add_verdicts(rows)
    warns = cio.subject_id_warnings(sessions)
    for r in rows:
        fq = r["fea"] or {}
        tag = f"{r['subject']}/{r['session']}"
        warns += [f"{tag}：{w}" for w in r["warnings"]]
        if fq.get("hz") is not None and fq["hz"] < args.min_hz:
            warns.append(f"{tag}：实测帧率 {fq['hz']:.1f} Hz < {args.min_hz:g}")
        if fq.get("sensor_hz") is not None and fq["sensor_hz"] < 20:
            warns.append(f"{tag}：sdk_ms 去重后的面部追踪更新率 {fq['sensor_hz']:.1f} Hz < 20")
        if fq.get("sdk_freeze_s") is not None and fq["sdk_freeze_s"] > 1.0:
            warns.append(f"{tag}：sdk_ms 最长冻结 {fq['sdk_freeze_s']:.1f} s（行照常到达但面部数据没更新）")
        if fq.get("bad_len"):
            warns.append(f"{tag}：fea.csv 有 {fq['bad_len']} 行列数与表头不符（截断 / 拼行），读取时丢弃")
        if fq.get("ft_src") and fq["ft_src"]["audio"]:
            warns.append(f"{tag}：{fq['ft_src']['audio']} 行 ft_src=2（音频驱动），读取时丢弃")
        if r["missing"]:
            warns.append(f"{tag}：缺少 {', '.join(r['missing'])}")
        if r["status"] != "done":
            warns.append(f"{tag}：status={r['status'] or '?'}"
                         + (f"，停止原因 {r['stop_reason']}" if r["stop_reason"] else "")
                         + (f"（{r['stop_note']}）" if r["stop_note"] else "")
                         + (f"，错误 {r['error']}" if r["error"] else ""))
        if r["meta_src"] == "bak":
            warns.append(f"{tag}：meta.json 读不出，用的是 meta.json.bak")
        if r["leftovers"]:
            warns.append(f"{tag}：残留文件 {', '.join(r['leftovers'])}（*.pending.csv = 暂存行没并回主文件；"
                         "*.tmp = 原子写到一半；*.merged.json = 暂存已并回但文件没删）")
        m = r["manifest"]
        if m.get("error"):
            warns.append(f"{tag}：manifest.json {m['error']}")
        if m.get("changed") or m.get("missing"):
            warns.append(f"{tag}：manifest 校验不过：会话结束后被改过 {m.get('changed') or '—'}，"
                         f"缺 {m.get('missing') or '—'}")
        warns += [f"{tag}：{x}" for x in r["sr_issues"] + r["count_issues"]]
        if r["ack_no_row"]:
            warns.append(f"{tag}：{len(r['ack_no_row'])} 个曝光有 ack 事件但 stimulus.csv 没有行"
                         f"（{', '.join(r['ack_no_row'][:5])}）：后端崩溃，重启后端会补 aborted 行；已计入以前的曝光")
        if r["n_prior_exposed"]:
            warns.append(f"{tag}：{r['n_prior_exposed']} 个试次的刺激在该受试者更早的会话里看过（不可用：prior_exposure）")
        if r["forced_checks"]:
            warns.append(f"{tag}：强制开始，未通过的检查 {r['forced_checks']}")
        if r["dropped_total"]:
            warns.append(f"{tag}：头显丢弃 blendshape {r['dropped_total']} 行（meta.headset.dropped_total）")
        if r["n_app_restart"]:
            warns.append(f"{tag}：头显 App 中途重启 {r['n_app_restart']} 次")
        if r["n_foreign_instance"]:
            warns.append(f"{tag}：收到其他头显 App 实例的数据 {r['n_foreign_instance']} 次（foreign_instance，已拒收）")
        if r["n_focus_lost"]:
            warns.append(f"{tag}：头显 App 失焦 {r['n_focus_lost']} 次（Meta 键 / 系统弹窗；重叠的试次已记 interrupted）")
        if r["n_headset_error"]:
            warns.append(f"{tag}：头显报错 {r['n_headset_error']} 次（events.csv 的 headset_error）")
        if r["posed_dropped"]:
            warns.append(f"{tag}：表演段 {r['n_posed'] - r['n_posed_usable']}/{r['n_posed']} 段不可用（"
                         + "，".join(f"{k}={v}" for k, v in sorted(r["posed_dropped"].items())) + "）"
                         + (f"，缺可用表演：{', '.join(r['posed_missing'])}" if r["posed_missing"] else ""))
        if not r["backup"]["has"] and r["status"] in ("done", "stopped", "aborted", "error"):
            warns.append(f"{tag}：还没有备份记录（backup.json）")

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
    print("\n## 完整性与结论\n")
    print_integrity(rows)
    for r in rows:
        if r["verdict_reasons"] and r["verdict"]:
            print(f"- {r['subject']}/{r['session']}：{r['verdict']} — " + "；".join(r["verdict_reasons"]))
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
