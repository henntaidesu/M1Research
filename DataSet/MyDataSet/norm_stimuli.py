"""刺激常模（norming）汇总与 go / no-go 判定（v3 规格 §M）。只读会话，写一个 CSV。

    python DataSet/MyDataSet/norm_stimuli.py                          # norming 会话 → Stimulus/stimulus_norms.csv
    python DataSet/MyDataSet/norm_stimuli.py --include-formal --out scratch/norms.csv

纳入：purpose == "norming" 的会话（--include-formal 再加正式会话，--include-pilot 再加 pilot）；
capture_io 的其他跳过规则照旧（withdrawn / meta_unreadable / exclude / compare / no_consent）。
每个试次要：正式试次（不是 practice / closing）、真的呈现过（exposed）、已评分、attempt == 1、
quality 是 ok 或 bad（bad = 只是 blendshape 覆盖率不足，评分照样有效；interrupted / skipped / not_shown / aborted 不要），
且该受试者更早的会话里没看过（prior_exposures == 0，--allow-prior-exposure 放开）。旧数据没有 quality 列时只要求已评分。

每个 (stimulus_id, sha)（同一 id 重新生成过 = 不同的刺激）一行：
    n, n_subjects, v_mean, v_sd, a_mean, a_sd, hit_rate（自评落在条件目标区：高 ≥ 6、低 ≤ 4；NEU 为 V 4–6 且 A ≤ 4）,
    label7 分布（7 类 + 未选）, top_label7 与其比例, go（hit_rate ≥ --min-hit 且 n ≥ --min-n → go；n 不够 → "n<min"）
预设标准（打印 GO / NO-GO）：
    1. 每个刺激命中率 ≥ 50%（--min-hit）
    2. 条件均值（试次级）HV − LV 愉快度 ≥ 2（HV = HVHA + HVLA，LV = LVHA + LVLA）
    3. HA − LA 唤醒度 ≥ 1.5（HA = HVHA + LVHA，LA = HVLA + LVLA）
    4. NEU 愉快度均值在 4–6
"""
import argparse
import csv
import os
import sys
from collections import Counter, defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture_io as cio                                                      # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OK_QUALITIES = ("ok", "bad")


def _mean(xs):
    return float(np.mean(xs)) if xs else None


def _sd(xs):
    return float(np.std(xs, ddof=1)) if len(xs) > 1 else None


def wilson(k, n, z=1.96):
    """命中率的 Wilson 95% 区间 → (下限, 上限)；n = 0 返回 (None, None)。"""
    if not n:
        return None, None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return max(0.0, c - h), min(1.0, c + h)


def part_hits(cond, v, a):
    """命中拆成效价 / 唤醒两部分（cond_hit 是两者同时成立）→ (效价命中, 唤醒命中)；条件未知为 (None, None)。
    NEU：效价 4–6、唤醒 ≤ 4。唤醒中点 5（「ふつう」）对高 / 低唤醒都算没命中，单独报出来便于诊断。"""
    if cond not in cio.CONDITION_KEYS or v is None or a is None:
        return None, None
    if cond == "NEU":
        return 4 <= v <= 6, a <= 4
    return (v >= 6 if cond[0] == "H" else v <= 4), (a >= 6 if cond[2] == "H" else a <= 4)


def subject_contrast(trials, hi, lo, key, n_boot=2000, seed=0):
    """以受试者为单位的条件对比：每名受试者 mean(hi 条件) − mean(lo 条件)，再对受试者取均值 + bootstrap 95% CI。
    → (均值, 下限, 上限, 受试者数)；没有同时评过两组的受试者时全 None。"""
    per = defaultdict(lambda: ([], []))
    for t in trials:
        if t[key] is None:
            continue
        if t["condition"] in hi:
            per[t["subject"]][0].append(t[key])
        elif t["condition"] in lo:
            per[t["subject"]][1].append(t[key])
    d = np.array([np.mean(a) - np.mean(b) for a, b in per.values() if a and b])
    if not len(d):
        return None, None, None, 0
    rng = np.random.default_rng(seed)
    bs = rng.choice(d, size=(n_boot, len(d)), replace=True).mean(axis=1)
    return float(d.mean()), float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5)), len(d)


def _r(v, nd=3):
    return "" if v is None else round(v, nd)


def collect(args):
    sessions = cio.list_sessions(args.root, include_pilot=True, include_norming=True)
    prior = cio.prior_exposure_index(sessions)
    want = {"norming"} | ({"formal"} if args.include_formal else set()) | ({"pilot"} if args.include_pilot else set())
    used, skipped, trials, dropped = [], Counter(), [], Counter()
    for s in sessions:
        if s["skip"]:
            skipped[s["skip"]] += 1
            continue
        if s["purpose"] not in want:
            skipped[f"purpose:{s['purpose']}"] += 1
            continue
        used.append(s)
        stim = cio.read_csv(os.path.join(s["dir"], "stimulus.csv"))
        if not stim or "trial" not in stim[0]:
            continue
        reports = cio.reports_by_trial(cio.read_csv(os.path.join(s["dir"], "selfreport.csv")))
        has_q = "quality" in stim[0]
        seen = prior.get((s["subject"], s["session"]), {})
        pl_sha = cio.playlist_sha_by_trial(s["meta"])
        for r in stim:
            sid = r.get("image_id") or ""
            rep = reports.get(str(r.get("trial") or ""))
            why = ""
            if not cio.is_main_trial(r):
                why = cio.trial_class_of(r)
            elif not cio.was_exposed(r):
                why = "not_exposed"
            elif rep is None:
                why = "no_rating"
            elif (cio.to_int(r.get("attempt"), 1) or 1) > 1:
                why = "repeat"
            elif has_q and (r.get("quality") or "").strip() not in OK_QUALITIES:
                why = f"quality:{(r.get('quality') or '').strip() or '?'}"
            elif seen.get(sid, 0) and not args.allow_prior_exposure:
                why = "prior_exposure"
            if why:
                dropped[why] += 1
                continue
            v, a = cio.to_int(rep.get("valence")), cio.to_int(rep.get("arousal"))
            cond = cio.row_condition(r)
            trials.append({"subject": s["subject"], "session": s["session"], "purpose": s["purpose"],
                           "stimulus_id": sid, "sha": cio.stim_sha(r, pl_sha), "scene_id": r.get("scene_id") or "",
                           "line": r.get("line") or "", "condition": cond, "valence": v, "arousal": a,
                           "label7": rep.get("label7") if rep.get("label7") in cio.CLASS_NAMES else "",
                           "hit": cio.cond_hit(cond, v, a)})
    return used, skipped, trials, dropped


def summarize(trials, min_n, min_hit):
    g = defaultdict(list)
    for t in trials:
        g[(t["stimulus_id"], t["sha"])].append(t)
    rows = []
    for (sid, sha), ts in sorted(g.items(), key=lambda kv: (kv[1][0]["condition"], kv[0])):
        vs = [t["valence"] for t in ts if t["valence"] is not None]
        as_ = [t["arousal"] for t in ts if t["arousal"] is not None]
        hits = [t["hit"] for t in ts if t["hit"] is not None]
        l7 = Counter(t["label7"] or "(未选)" for t in ts)
        top, top_n = (l7.most_common(1)[0] if l7 else ("", 0))
        hit_rate = (sum(hits) / len(hits)) if hits else None
        lo95, hi95 = wilson(sum(hits), len(hits))
        parts = [part_hits(t["condition"], t["valence"], t["arousal"]) for t in ts]
        vh = [p[0] for p in parts if p[0] is not None]
        ah = [p[1] for p in parts if p[1] is not None]
        conds = Counter(t["condition"] for t in ts)
        row = {"stimulus_id": sid, "sha": sha, "pair_id": sid.partition(":")[0] if ":" in sid else sid,
               "line": ts[0]["line"], "scene_id": ts[0]["scene_id"], "condition": conds.most_common(1)[0][0],
               "n": len(ts), "n_subjects": len({t["subject"] for t in ts}),
               "v_mean": _mean(vs), "v_sd": _sd(vs), "a_mean": _mean(as_), "a_sd": _sd(as_),
               "hit_rate": hit_rate, "hit_lo95": lo95, "hit_hi95": hi95,
               "v_hit_rate": (sum(vh) / len(vh)) if vh else None, "a_hit_rate": (sum(ah) / len(ah)) if ah else None,
               "a_mid_frac": (sum(1 for t in ts if t["arousal"] == 5) / len(ts)) if ts else None,
               "top_label7": top, "top_label7_frac": top_n / len(ts) if ts else None,
               "purposes": ";".join(f"{k}:{v}" for k, v in sorted(Counter(t["purpose"] for t in ts).items()))}
        for c in cio.CLASS_NAMES + ["(未选)"]:
            row[f"label7_{c if c != '(未选)' else 'none'}"] = l7.get(c, 0)
        if len(ts) < min_n:
            row["go"] = f"n<{min_n}"
        else:
            row["go"] = "go" if hit_rate is not None and hit_rate >= min_hit else "no-go"
            if row["go"] == "go" and lo95 is not None and lo95 < min_hit:
                row["go"] = "go?"           # 点估计达标、但 95% 区间下限低于标准：样本太少，不确定
        rows.append(row)
    return rows


def criteria(trials, rows, min_hit, min_n):
    def vals(conds, key):
        return [t[key] for t in trials if t["condition"] in conds and t[key] is not None]
    hv, lv = vals(("HVHA", "HVLA"), "valence"), vals(("LVHA", "LVLA"), "valence")
    ha, la = vals(("HVHA", "LVHA"), "arousal"), vals(("HVLA", "LVLA"), "arousal")
    neu = vals(("NEU",), "valence")
    elig = [r for r in rows if r["n"] >= min_n]

    def passed(r):
        return r["hit_rate"] is not None and r["hit_rate"] >= min_hit

    def label(r):
        return f"{r['stimulus_id']}@{r['sha'][:8]}" if r.get("sha") else r["stimulus_id"]
    bad = [label(r) for r in elig if not passed(r)]
    # 审查 2026-11-26：达标集合按 (stimulus_id, sha) 记，与逐刺激的行一致——以前只按 stimulus_id，同一 id 旧 sha 不达标、
    # 重新生成的新 sha 达标时，替代判据把旧 sha 那行也算成达标，受试者层面对比也把旧 sha 的试次算进「达标刺激」
    go_keys = {(r["stimulus_id"], r["sha"]) for r in elig if passed(r)}
    out = []
    out.append(("每个刺激命中率 ≥ {:.0%}（n ≥ {}）".format(min_hit, min_n),
                bool(elig) and not bad,
                f"{len(elig) - len(bad)}/{len(elig)} 个达标" + (f"；不达标：{', '.join(bad[:8])}"
                                                               f"{'…' if len(bad) > 8 else ''}" if bad else "")))
    # 替代判据（审查 2026-11-26）：「所有刺激都达标」在 8 名评定者下过严（真实命中率都是 70% 时全部达标的概率约 0.3），
    # 另报「每个条件至少 3/4（75%）的刺激达标」；用哪条作 go / no-go 由研究者在预注册里定
    by_c = defaultdict(list)
    for r in elig:
        by_c[r["condition"]].append((r["stimulus_id"], r["sha"]) in go_keys)
    frac = {c: sum(v) / len(v) for c, v in by_c.items() if v}
    out.append(("（替代判据）每个条件 ≥ 75% 的刺激达标", bool(frac) and all(f >= 0.75 for f in frac.values()),
                "；".join(f"{c} {sum(by_c[c])}/{len(by_c[c])}" for c in sorted(by_c)) or "–"))
    d_v = (_mean(hv) - _mean(lv)) if hv and lv else None
    out.append(("HV − LV 愉快度 ≥ 2", d_v is not None and d_v >= 2,
                "–" if d_v is None else f"{_mean(hv):.2f} − {_mean(lv):.2f} = {d_v:.2f}（n {len(hv)} / {len(lv)}）"))
    d_a = (_mean(ha) - _mean(la)) if ha and la else None
    out.append(("HA − LA 唤醒度 ≥ 1.5", d_a is not None and d_a >= 1.5,
                "–" if d_a is None else f"{_mean(ha):.2f} − {_mean(la):.2f} = {d_a:.2f}（n {len(ha)} / {len(la)}）"))
    # 审查 2026-11-26：只用达标刺激（按 (id, sha)）；没有达标刺激时报「–」，不再悄悄退回用全部试次（以前的 `or trials`）
    go_trials = [t for t in trials if (t["stimulus_id"], t["sha"]) in go_keys]
    for name, hi, lo, key in (("HV − LV 愉快度（受试者层面）", ("HVHA", "HVLA"), ("LVHA", "LVLA"), "valence"),
                              ("HA − LA 唤醒度（受试者层面）", ("HVHA", "LVHA"), ("HVLA", "LVLA"), "arousal")):
        m, lo95, hi95, n_s = subject_contrast(go_trials, hi, lo, key)
        out.append((name + "：bootstrap 95% CI 下限 > 0（只用达标刺激；参考，不进总判定）", None,
                    ("–（没有达标的刺激）" if not go_keys else "–") if m is None
                    else f"{m:.2f} [{lo95:.2f}, {hi95:.2f}]（{n_s} 名受试者）"))
    m_n = _mean(neu)
    out.append(("NEU 愉快度均值 4–6", m_n is not None and 4 <= m_n <= 6,
                "–" if m_n is None else f"{m_n:.2f}（n {len(neu)}）"))
    return out


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="刺激常模汇总：每个刺激的 V/A 均值、命中率、label7 分布 + go / no-go")
    ap.add_argument("--root", default=os.path.join(HERE, "Capture"))
    ap.add_argument("--out", default=os.path.join(HERE, "Stimulus", "stimulus_norms.csv"))
    ap.add_argument("--include-formal", action="store_true", help="正式会话也算进常模")
    ap.add_argument("--include-pilot", action="store_true", help="pilot 会话也算进常模")
    ap.add_argument("--allow-prior-exposure", action="store_true", help="以前看过的刺激的评分也算")
    ap.add_argument("--min-n", type=int, default=8,
                    help="刺激至少几次评分才判 go / no-go（默认 8 = SOP 的最少评定人数；以前默认 1，一个人就能定 go）")
    ap.add_argument("--min-hit", type=float, default=0.5, help="单个刺激命中率下限")
    args = ap.parse_args()

    if not os.path.isdir(args.root):
        print(f"[错误] 找不到采集根目录：{args.root}", file=sys.stderr)
        return 2
    used, skipped, trials, dropped = collect(args)
    print(f"常模会话 {len(used)} 场（{len({s['subject'] for s in used})} 名受试者），纳入评分 {len(trials)} 个；"
          f"跳过的会话：{dict(skipped) or '无'}；不纳入的试次：{dict(dropped) or '无'}")
    if not trials:
        print("[无数据] 没有可用的常模评分（norming 会话；正式会话加 --include-formal）", file=sys.stderr)
        return 1
    rows = summarize(trials, args.min_n, args.min_hit)
    print("\n| stimulus | sha | cond | n | subj | V | A | hit [95% CI] | V-hit / A-hit | A=5 | top label7 | go |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        v = "–" if r["v_mean"] is None else f"{r['v_mean']:.1f}±{r['v_sd'] if r['v_sd'] is not None else 0:.1f}"
        a = "–" if r["a_mean"] is None else f"{r['a_mean']:.1f}±{r['a_sd'] if r['a_sd'] is not None else 0:.1f}"
        hr = "–" if r["hit_rate"] is None else f"{r['hit_rate']:.0%} [{r['hit_lo95']:.0%}, {r['hit_hi95']:.0%}]"
        ph = "–" if r["v_hit_rate"] is None else f"{r['v_hit_rate']:.0%} / {r['a_hit_rate']:.0%}"
        mid = "–" if r["a_mid_frac"] is None else f"{r['a_mid_frac']:.0%}"
        print(f"| {r['stimulus_id']} | {r['sha'][:8] or '–'} | {r['condition'] or '–'} | {r['n']} | {r['n_subjects']} "
              f"| {v} | {a} | {hr} | {ph} | {mid} | {r['top_label7'] or '–'} {r['top_label7_frac']:.0%} | "
              f"{r['go'] if r['go'] == 'go' else '**' + r['go'] + '**'} |")
    print("\n## 预设标准")
    crit = criteria(trials, rows, args.min_hit, args.min_n)
    for name, ok, detail in crit:
        tag = "参考" if ok is None else ("GO" if ok else "NO-GO")
        print(f"- [{tag}] {name}：{detail}")
    overall = all(ok for n_, ok, _d in crit if ok is not None and not n_.startswith("（替代判据）"))
    alt = [ok for n_, ok, _d in crit if n_.startswith("（替代判据）")]
    print(f"\n总判定（原判据：所有刺激达标 + 三项条件对比）：{'GO' if overall else 'NO-GO'}")
    if alt:
        alt_ok = alt[0] and all(ok for n_, ok, _d in crit[1:] if ok is not None and not n_.startswith("（替代判据）"))
        print(f"总判定（替代判据：每条件 ≥ 75% 刺激达标 + 三项条件对比）：{'GO' if alt_ok else 'NO-GO'}"
              "（用哪一条由预注册决定；go? = 点估计达标但 95% 区间下限低于标准）")
    for w in cio.sha_warnings([(t["stimulus_id"], t["sha"], f"{t['subject']}/{t['session']}") for t in trials]):
        print(f"[警告] {w}")
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    cols = ["stimulus_id", "sha", "pair_id", "line", "scene_id", "condition", "n", "n_subjects", "v_mean", "v_sd",
            "a_mean", "a_sd", "hit_rate", "hit_lo95", "hit_hi95", "v_hit_rate", "a_hit_rate", "a_mid_frac",
            "top_label7", "top_label7_frac"] + \
           [f"label7_{c}" for c in cio.CLASS_NAMES + ["none"]] + ["purposes", "go"]
    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([_r(r[c]) if isinstance(r.get(c), float) else ("" if r.get(c) is None else r.get(c))
                        for c in cols])
    print(f"[已保存] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
