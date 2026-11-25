"""试次级 LOSO 训练与评测（正式链路第 4 步；Docs/采集链路真机化_接口约定_2026-11-22.md §4.2，审查 D3 / D11）。

读 DataSet/MyDataSet/prepare_trial_dataset.py 的输出（trials.npz + meta.json + subjects.json），
留一受试者交叉验证（LOSO），超参固定、**绝不在留出受试者上挑参数**。

  特征   每个试次、每个 FEA 维度相对注视基线（fix_mean）的 mean / std / max / p90，只用 mask 为真的帧。
         --channels expr（默认）去掉 Eyes_Look_*（8 维，眼动方向——看哪儿取决于刺激画面，不是表情）与 Tongue_*
         （7 维，Quest Pro 舌头通道基本无信号）→ 55 维 × 4 = 220 维；--channels all 用全部 70 维 → 280 维。
         fix_ok 为假（该试次没算出注视基线）时退回该受试者静息均值（subjects.json），再没有就不减。
         --no-baseline 不减基线（H4 消融）。
  模型   训练折上标准化 → L2 多项逻辑回归（torch LBFGS，float64，类别按频率反比加权），C 固定（默认 1.0，
         与 sklearn 的 C 同义：损失 = Σ 样本权重 × 交叉熵 + ||W||² / (2C)）。不依赖 sklearn。
  基线   majority：训练折多数类；rule：classify_fea 逐帧判 7 类后多数投票（只有 label7 任务有，
         规则表取自 src/use_model/fea_emotion.py，与在线判定同一份）。
  任务   label7（自评 7 类，未选的试次不参与）| valence3 | arousal3（1–3 / 4–6 / 7–9 分三档）|
         valence2 | arousal2（≤ 4 为低、≥ 6 为高，去掉 5 的试次；spec §M）。
         practice / closing 试次（trial_class）不参与（prepare_trial_dataset 已去掉，这里再防一次）。
  指标   每个留出受试者：accuracy、balanced accuracy、macro-F1——后两者**只对该受试者真值里出现过的类别取平均**
         （D11，src/use_predict/metrics.py）；汇总给各折均值 ± 标准差，以及把所有折预测合在一起的 pooled 指标。
  输出   <out-dir>/trial_loso_<task>.json（汇总 + 各折）与 <out-dir>/trial_loso_<task>_pred.csv（逐试次预测）；
         --channels all 时文件名加 _all（trial_loso_<task>_all.json），不覆盖默认通道的结果。
         out-dir 默认 CoreCode/backend/Eval。

用法（在仓库根目录运行）：
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task valence3 --loso --out-dir scratch/eval
"""
import argparse
import csv
import json
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from src.use_model import fea_emotion                                    # noqa: E402
from src.use_predict import metrics                                      # noqa: E402

CLASS_NAMES = list(fea_emotion._EN_ORDER)
BIN3 = ["low(1-3)", "mid(4-6)", "high(7-9)"]
BIN2 = ["low(1-4)", "high(6-9)"]
TASKS = {"label7": CLASS_NAMES, "valence3": BIN3, "arousal3": BIN3, "valence2": BIN2, "arousal2": BIN2}
FEA_NAMES = list(fea_emotion.OVR_FACE_EXPRESSIONS)
EXPR_DROP_PREFIX = ("Eyes_Look_", "Tongue_")             # --channels expr 去掉的通道
CHANNELS = {"all": list(range(len(FEA_NAMES))),
            "expr": [i for i, n in enumerate(FEA_NAMES) if not n.startswith(EXPR_DROP_PREFIX)]}
NON_MAIN_CLASSES = ("practice", "closing")
STATS = ("mean", "std", "max", "p90")
MODELS = ("model", "majority", "rule")


# ── 数据 ────────────────────────────────────────────────────────────
def load_dataset(ddir: Path):
    """读 trials.npz + meta.json + subjects.json，并核对 trials.npz 与 meta.json 是同一次 prepare_trial 生成的。

    prepare_trial 每次都重写 meta.json；trials.npz 若是上一次留下的（例如这次没有受试者达标），
    直接训练会悄悄评测过期数据（可能含已被 exclude / pilot 的会话），所以对不上就拒绝运行。
    """
    p = ddir / "trials.npz"
    mp = ddir / "meta.json"
    if not p.exists():
        raise SystemExit(f"[错误] 找不到 {p}（先跑 DataSet/MyDataSet/prepare_trial_dataset.py；"
                         "它在没有受试者达到 --min-trials 时不生成 trials.npz）")
    if not mp.exists():
        raise SystemExit(f"[错误] 找不到 {mp}，无法核对 trials.npz 是否为最近一次生成；重跑 prepare_trial_dataset.py")
    z = np.load(p, allow_pickle=False)
    d = {k: z[k] for k in z.files}
    meta = json.loads(mp.read_text(encoding="utf-8"))
    subj = json.loads((ddir / "subjects.json").read_text(encoding="utf-8")) if (ddir / "subjects.json").exists() else {}
    classes = meta.get("classes")
    if classes and list(classes) != CLASS_NAMES:
        raise SystemExit(f"[错误] 数据集类别顺序 {classes} 与 fea_emotion._EN_ORDER {CLASS_NAMES} 不一致")
    stale = []
    bid = str(d.pop("build_id")) if "build_id" in d else None
    if meta.get("build_id") and bid != meta["build_id"]:
        stale.append(f"build_id：trials.npz={bid}，meta.json={meta['build_id']}")
    if "n_trials" in meta and len(d["X"]) != int(meta["n_trials"]):
        stale.append(f"试次数：trials.npz={len(d['X'])}，meta.json n_trials={meta['n_trials']}")
    if "subjects" in meta:
        extra = sorted(set(d["subj"].astype(str).tolist()) - set(map(str, meta["subjects"])))
        if extra:
            stale.append(f"trials.npz 含 meta.json subjects 之外的受试者 {extra}")
    if stale:
        raise SystemExit(f"[错误] {p} 与 {mp} 不是同一次生成的（旧文件残留？）：" + "；".join(stale)
                         + "\n       重跑 DataSet/MyDataSet/prepare_trial_dataset.py 后再训练")
    return d, meta, subj


def task_targets(d, task):
    """→ (y, keep)；y 为类别下标，keep 标出参与该任务的试次（practice / closing 试次一律不参与）。"""
    main = np.ones(len(d["X"]), dtype=bool)
    if "trial_class" in d:
        main = ~np.isin(d["trial_class"].astype(str), NON_MAIN_CLASSES)
    if task == "label7":
        y = d["label7"].astype("int64")
        return y, (y >= 0) & main
    v = d["valence" if task.startswith("valence") else "arousal"].astype("int64")
    if task.endswith("2"):                               # ≤ 4 低 / ≥ 6 高，5 不参与
        keep = (v >= 1) & (v <= 9) & (v != 5) & main
        return np.where(keep, (v >= 6).astype("int64"), -1), keep
    keep = (v >= 1) & (v <= 9) & main
    return np.where(keep, (v - 1) // 3, -1), keep


def trial_baselines(d, subj_stats, no_baseline):
    """每个试次的基线向量 (N, 70)。"""
    n = len(d["X"])
    if no_baseline:
        return np.zeros((n, d["X"].shape[2])), Counter({"none": n})
    base = d["fix_mean"].astype("float64").copy()
    ok = d["fix_ok"].astype(bool) if "fix_ok" in d else np.any(base != 0, axis=1)
    src = Counter({"fixation": int(ok.sum())})
    for i in np.where(~ok)[0]:
        st = subj_stats.get(str(d["subj"][i]))
        if st and st.get("mean"):
            base[i] = np.asarray(st["mean"], dtype="float64")
            src["rest"] += 1
        else:
            src["none"] += 1
    return base, src


def trial_features(X, mask, base, chunk=64):
    """(N, T, 70) → (N, 280)：相对基线的 mean / std / max / p90（只用有效帧）。"""
    out = []
    for s in range(0, len(X), chunk):
        D = X[s:s + chunk].astype("float64") - base[s:s + chunk, None, :]
        D = np.where(mask[s:s + chunk, :, None], D, np.nan)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            f = np.concatenate([np.nanmean(D, 1), np.nanstd(D, 1), np.nanmax(D, 1),
                                np.nanpercentile(D, 90, axis=1)], axis=1)
        out.append(f)
    f = np.concatenate(out) if out else np.zeros((0, X.shape[2] * len(STATS)))
    f[~np.isfinite(f)] = 0.0
    return f


# ── 规则投票基线 ─────────────────────────────────────────────────────
def _rule_frames_vec(F):
    """(n, 70) → (n,) 7 类下标：fea_emotion.classify_fea 的向量化版（同一张规则表，结果由 _rule_parity 核对）。"""
    F = F.astype("float64")
    scores = np.zeros((len(F), len(CLASS_NAMES)))
    for ci, c in enumerate(CLASS_NAMES):
        if c in fea_emotion._AU_GROUPS:
            cols = [fea_emotion._IDX[n] for n in fea_emotion._AU_GROUPS[c] if n in fea_emotion._IDX]
            scores[:, ci] = F[:, cols].mean(axis=1)
    max_other = scores.max(axis=1)
    scores[:, CLASS_NAMES.index("neutral")] = np.maximum(0.0, 1.0 - 1.6 * max_other)
    return scores.argmax(axis=1)


def _rule_frames_exact(F):
    return np.asarray([CLASS_NAMES.index(fea_emotion.classify_fea(f.tolist())["dominant_en"]) for f in F])


def _rule_parity(X, mask, n=400, seed=0):
    """抽样核对向量化规则与 classify_fea 逐帧一致；不一致就退回逐帧调用（慢但不会错）。"""
    frames = X[mask]
    if not len(frames):
        return True
    rng = np.random.default_rng(seed)
    pick = frames[rng.choice(len(frames), size=min(n, len(frames)), replace=False)]
    return bool(np.array_equal(_rule_frames_vec(pick), _rule_frames_exact(pick)))


def rule_votes(X, mask):
    fn = _rule_frames_vec if _rule_parity(X, mask) else _rule_frames_exact
    pred = np.zeros(len(X), dtype="int64")
    for i in range(len(X)):
        fr = X[i][mask[i]]
        if len(fr):
            pred[i] = int(np.bincount(fn(fr), minlength=len(CLASS_NAMES)).argmax())
        else:
            pred[i] = CLASS_NAMES.index("neutral")
    return pred, fn is _rule_frames_vec


# ── L2 逻辑回归（torch，不依赖 sklearn）─────────────────────────────────
def fit_logreg(Xtr, ytr, C=1.0, max_iter=300):
    import torch
    import torch.nn.functional as F

    classes = np.unique(ytr)
    if len(classes) == 1:
        return {"classes": classes, "W": None, "b": None}
    yi = np.searchsorted(classes, ytr)
    counts = np.bincount(yi, minlength=len(classes)).astype("float64")
    sw = len(yi) / (len(classes) * counts[yi])                   # 类别频率反比（balanced）
    X = torch.tensor(Xtr, dtype=torch.float64)
    y = torch.tensor(yi, dtype=torch.long)
    w = torch.tensor(sw, dtype=torch.float64)
    W = torch.zeros((X.shape[1], len(classes)), dtype=torch.float64, requires_grad=True)
    b = torch.zeros(len(classes), dtype=torch.float64, requires_grad=True)
    opt = torch.optim.LBFGS([W, b], lr=1.0, max_iter=max_iter, history_size=20, line_search_fn="strong_wolfe",
                            tolerance_grad=1e-8, tolerance_change=1e-12)

    def closure():
        opt.zero_grad()
        loss = (F.cross_entropy(X @ W + b, y, reduction="none") * w).sum() + 0.5 / C * (W * W).sum()
        loss.backward()
        return loss

    opt.step(closure)
    return {"classes": classes, "W": W.detach().numpy(), "b": b.detach().numpy()}


def predict_logreg(m, X):
    if m["W"] is None:
        return np.full(len(X), m["classes"][0]), np.ones(len(X))
    z = X @ m["W"] + m["b"]
    z = z - z.max(axis=1, keepdims=True)
    p = np.exp(z)
    p /= p.sum(axis=1, keepdims=True)
    k = p.argmax(axis=1)
    return m["classes"][k], p[np.arange(len(X)), k]


def standardize(tr, te):
    mu, sd = tr.mean(axis=0), tr.std(axis=0)
    sd = np.where(sd < 1e-8, 1.0, sd)
    return (tr - mu) / sd, (te - mu) / sd


# ── LOSO ────────────────────────────────────────────────────────────
def _agg(folds, name, key):
    vals = [f[name][key] for f in folds if f.get(name)]
    if not vals:
        return None
    return {"mean": round(float(np.mean(vals)), 4), "sd": round(float(np.std(vals, ddof=1)), 4) if len(vals) > 1 else 0.0}


def run(args):
    ddir = Path(args.dataset)
    d, dmeta, subj_stats = load_dataset(ddir)
    labels = TASKS[args.task]
    K = len(labels)
    y_all, keep = task_targets(d, args.task)
    if keep.sum() == 0:
        raise SystemExit(f"[错误] 任务 {args.task} 没有可用试次")
    base, base_src = trial_baselines(d, subj_stats, args.no_baseline)
    idx = np.where(keep)[0]
    X, mask = d["X"][idx], d["mask"][idx].astype(bool)
    ch = CHANNELS[args.channels]
    if X.shape[2] != len(FEA_NAMES):
        raise SystemExit(f"[错误] trials.npz 的 X 是 {X.shape[2]} 维，读取端按 {len(FEA_NAMES)} 维的通道名选通道")
    feats = trial_features(X[:, :, ch], mask, base[idx][:, ch])
    y = y_all[idx]
    subj = d["subj"][idx].astype(str)
    subjects = sorted(set(subj.tolist()))
    if len(subjects) < 2:
        raise SystemExit(f"[错误] LOSO 至少需要 2 名受试者，当前 {len(subjects)} 名")

    rule_pred, rule_vec = (rule_votes(X, mask) if args.task == "label7" else (None, None))   # 规则表用全部 70 维

    preds = {m: np.full(len(y), -1, dtype="int64") for m in MODELS}
    p_model = np.full(len(y), np.nan)
    folds = []
    for held in subjects:
        te = subj == held
        tr = ~te
        if te.sum() == 0 or tr.sum() == 0:
            continue
        ftr, fte = standardize(feats[tr], feats[te])
        m = fit_logreg(ftr, y[tr], C=args.C, max_iter=args.max_iter)
        pm, pp = predict_logreg(m, fte)
        preds["model"][te], p_model[te] = pm, pp
        maj = int(np.bincount(y[tr], minlength=K).argmax())
        preds["majority"][te] = maj
        fold = {"held_out": held, "n_test": int(te.sum()), "n_train": int(tr.sum()),
                "train_classes": [labels[k] for k in np.unique(y[tr])],
                "test_classes": [labels[k] for k in np.unique(y[te])],
                "model": metrics.evaluate(y[te], pm, K), "majority": metrics.evaluate(y[te], preds["majority"][te], K),
                "majority_class": labels[maj]}
        if rule_pred is not None:
            preds["rule"][te] = rule_pred[te]
            fold["rule"] = metrics.evaluate(y[te], rule_pred[te], K)
        folds.append(fold)

    summary = {}
    for name in MODELS:
        if not any(f.get(name) for f in folds):
            continue
        ok = preds[name] >= 0
        summary[name] = {"acc": _agg(folds, name, "acc"), "bacc": _agg(folds, name, "bacc"),
                         "macro_f1": _agg(folds, name, "macro_f1"),
                         "pooled": metrics.evaluate(y[ok], preds[name][ok], K)}
    wins = sum(1 for f in folds if f["model"]["bacc"] > f["majority"]["bacc"])
    res = {
        "task": args.task, "classes": labels, "protocol": "loso", "dataset": str(ddir),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": {"C": args.C, "max_iter": args.max_iter, "features": [f"{s}(FEA−基线)" for s in STATS],
                   "channels": args.channels, "n_channels": len(ch),
                   "dropped_channels": [FEA_NAMES[i] for i in range(len(FEA_NAMES)) if i not in set(ch)],
                   "binning": {"valence2": "≤4 → low, ≥6 → high, 5 去掉", "arousal2": "≤4 → low, ≥6 → high, 5 去掉",
                               "valence3": "1–3 / 4–6 / 7–9", "arousal3": "1–3 / 4–6 / 7–9"}.get(args.task, ""),
                   "baseline": "none" if args.no_baseline else "fixation（缺则静息均值）", "class_weight": "balanced",
                   "standardize": "训练折均值 / 标准差", "hyperparams": "固定，不在留出受试者上选择"},
        "baseline_src": dict(base_src),
        "rule_impl": None if rule_pred is None else ("vectorized(核对一致)" if rule_vec else "classify_fea 逐帧"),
        "n_trials": int(len(y)), "n_subjects": len(subjects), "subjects": subjects,
        "class_counts": {labels[k]: int((y == k).sum()) for k in range(K)},
        "per_subject_counts": {s: int((subj == s).sum()) for s in subjects},
        "chance_bacc": round(1.0 / K, 4),
        "metric_note": "bacc / macro_f1 只对留出受试者真值里出现过的类别取平均（D11）",
        "summary": summary, "model_beats_majority_folds": f"{wins}/{len(folds)}",
        "dataset_meta": {k: dmeta.get(k) for k in ("build_id", "usable_rule", "min_trials", "rate_hz", "max_s",
                                                     "n_trials", "subjects", "excluded_subjects", "include_pilot")},
        "folds": folds,
    }

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"trial_loso_{args.task}" + ("" if args.channels == "expr" else f"_{args.channels}")
    jpath = out_dir / f"{stem}.json"
    jpath.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    cpath = out_dir / f"{stem}_pred.csv"
    cols = ["subj", "session", "trial", "stimulus_id", "condition", "trial_class", "rating_mode", "rating_src",
            "y", "y_name", "pred_model", "pred_model_name", "p_model", "pred_majority", "pred_rule"]
    with open(cpath, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for j, i in enumerate(idx):
            g = (lambda k: str(d[k][i]) if k in d else "")
            w.writerow([g("subj"), g("session"), g("trial"), g("stimulus_id"), g("condition"), g("trial_class"),
                        g("rating_mode"), g("rating_src"), int(y[j]), labels[y[j]], int(preds["model"][j]),
                        labels[preds["model"][j]] if preds["model"][j] >= 0 else "",
                        "" if not np.isfinite(p_model[j]) else round(float(p_model[j]), 4),
                        int(preds["majority"][j]), "" if rule_pred is None else int(preds["rule"][j])])
    return res, jpath, cpath


def print_report(res):
    names = [n for n in MODELS if n in res["summary"]]
    print(f"\n# 试次级 LOSO：task={res['task']}（{res['n_subjects']} 名受试者，{res['n_trials']} 个试次；"
          f"通道 {res['params']['channels']} = {res['params']['n_channels']} 维）")
    print("类别分布：" + ", ".join(f"{k}={v}" for k, v in res["class_counts"].items()))
    print(f"基线来源：{res['baseline_src']}；chance（均匀随机）bacc = {res['chance_bacc']}")
    head = ["held_out", "n", "test classes"] + [f"{n} bacc / F1" for n in names]
    print("\n| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for f in res["folds"]:
        cells = [f["held_out"], str(f["n_test"]), ",".join(f["test_classes"])]
        cells += [f"{f[n]['bacc']:.3f} / {f[n]['macro_f1']:.3f}" if f.get(n) else "–" for n in names]
        print("| " + " | ".join(cells) + " |")
    s = res["summary"]
    cells = ["均值 ± sd", "", ""] + [f"{s[n]['bacc']['mean']:.3f}±{s[n]['bacc']['sd']:.3f} / "
                                     f"{s[n]['macro_f1']['mean']:.3f}±{s[n]['macro_f1']['sd']:.3f}" for n in names]
    print("| " + " | ".join(cells) + " |")
    cells = ["pooled", str(res["n_trials"]), ""] + [f"{s[n]['pooled']['bacc']:.3f} / {s[n]['pooled']['macro_f1']:.3f}"
                                                    for n in names]
    print("| " + " | ".join(cells) + " |")
    print(f"\n模型 bacc 高于多数类基线的折：{res['model_beats_majority_folds']}（{res['metric_note']}）")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="试次级 LOSO：FEA 统计特征 + L2 逻辑回归，对比多数类 / 规则投票基线")
    ap.add_argument("dataset", help="prepare_trial_dataset.py 的输出目录（含 trials.npz）")
    ap.add_argument("--task", choices=sorted(TASKS), default="label7",
                    help="label7=自评 7 类；valence3 / arousal3 = 1–3 / 4–6 / 7–9 三档；"
                         "valence2 / arousal2 = ≤4 vs ≥6 两档（去掉 5）")
    ap.add_argument("--channels", choices=sorted(CHANNELS), default="expr",
                    help="expr（默认）= 去掉 Eyes_Look_* 与 Tongue_* 的 55 维表情通道；all = 全部 70 维")
    ap.add_argument("--loso", action="store_true", help="留一受试者交叉验证（目前唯一的协议，可省略）")
    ap.add_argument("--C", type=float, default=1.0, help="L2 逻辑回归的 C（固定超参，不要在留出受试者上调）")
    ap.add_argument("--max-iter", type=int, default=300, help="LBFGS 最大迭代数")
    ap.add_argument("--no-baseline", action="store_true", help="特征不减注视基线（H4 消融）")
    ap.add_argument("--out-dir", default=str(HERE / "Eval"), help="输出目录（默认 CoreCode/backend/Eval）")
    args = ap.parse_args()
    if not args.loso:
        print("[提示] 试次级评测只做 LOSO（--loso 可省略）")
    res, jpath, cpath = run(args)
    print_report(res)
    print(f"\n[已保存] {jpath}\n[已保存] {cpath}")


if __name__ == "__main__":
    main()
