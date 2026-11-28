"""校准规则式仪器 classify_fea：用自评做金标准，给出试次级混淆矩阵 + macro-F1，并（留一受试者地）评估魔法数 K。

为什么要做（Docs/研究逻辑修复方案_情绪预测线_2026-07-20.md §4）：classify_fea 是在线显示与 train_trial 的
rule 基线所用的规则表，从未用独立真值验证过；它的混淆矩阵给出「规则能做到多少」的参照。

**样本按试次绑定**（2026-11-26 修正）：旧版把每条自评配给「提交时刻」最近的一帧——那时受试者在评分界面
操作手柄，不在刺激期，与 2026-11-19 修过的前向填充是同一种标签错位；也没有排除练习 / 结尾 / bad / 重看试次。
现在直接读 prepare_trial_dataset.py 的输出（trials.npz：标签按 selfreport.trial → stimulus.csv [onset, offset)
绑定，已按 USABLE_RULE 过滤），对每个试次刺激期的有效帧逐帧判类，再按 train_trial.py 的 rule 基线同一规则
汇总成试次标签（非中性规则帧最多的一类占有效帧 ≥ --min-frac 判该类，否则 neutral）。

K（`neutral = 1 − K × max_other`，当前 1.6）：
  - 样本内扫描只作描述；
  - 另做留一受试者选择：每名受试者的 K 只在其余受试者上挑，再在该受试者上评测 → 样本外 macro-F1。
  **不要**按样本内最优 K 改 fea_emotion.py：train_trial.py 的 rule 基线用同一张表，在同一批受试者上调过 K
  的规则就不再是样本外基线。若要改 K，只用于之后新采的受试者，并在报告里写明。

macro-F1 为标准定义（对真值与预测出现过的类别并集取平均，同 sklearn 默认）。

用法：
    python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
    python DataSet/MyDataSet/calibrate_classify_fea.py --dataset DataSet/MyDataSet/trial_dataset [--out calib.json]
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prepare_timeline_dataset as P                              # noqa: E402

CLASS_NAMES = P.CLASS_NAMES
NEU = CLASS_NAMES.index("neutral")
K_GRID = [round(float(k), 2) for k in np.arange(0.4, 4.01, 0.1)]


def rule_frames_with_k(feats, k):
    """逐帧规则（复刻 fea_labels，neutral 的系数 K 为参数）→ (n,) 类别下标。"""
    n = len(feats)
    scores = np.zeros((n, len(CLASS_NAMES)), dtype="float64")
    for ci, c in enumerate(CLASS_NAMES):
        if c == "neutral":
            continue
        cols = [P._IDX[name] for name in P._AU_GROUPS[c]]
        scores[:, ci] = feats[:, cols].astype("float64").mean(axis=1)
    max_other = scores.max(axis=1)
    scores[:, NEU] = np.maximum(0.0, 1.0 - k * max_other)
    return scores.argmax(axis=1)


def trial_label(frame_pred, min_frac):
    """逐帧规则 → 试次标签（与 train_trial.rule_votes 同一汇总规则）。"""
    if not len(frame_pred):
        return NEU
    cnt = np.bincount(frame_pred, minlength=len(CLASS_NAMES)).astype("float64")
    cnt[NEU] = -1.0
    k = int(cnt.argmax())
    return k if cnt[k] >= min_frac * len(frame_pred) else NEU


def predict(frames, k, min_frac):
    return np.asarray([trial_label(rule_frames_with_k(f, k), min_frac) if len(f) else NEU for f in frames],
                      dtype="int64")


def metrics(y_true, y_pred):
    """→ cm, acc, macro-F1（真值 ∪ 预测类别的标准定义）, prec, rec, f1, 参与平均的类别。"""
    c = len(CLASS_NAMES)
    cm = np.zeros((c, c), dtype="int64")
    for t, p in zip(y_true, y_pred):
        cm[t][p] += 1
    tp = cm.diagonal().astype("float64")
    acc = tp.sum() / cm.sum() if cm.sum() else 0.0
    prec = np.divide(tp, cm.sum(axis=0), out=np.zeros(c), where=cm.sum(axis=0) > 0)
    rec = np.divide(tp, cm.sum(axis=1), out=np.zeros(c), where=cm.sum(axis=1) > 0)
    f1 = np.divide(2 * prec * rec, prec + rec, out=np.zeros(c), where=(prec + rec) > 0)
    used = [i for i in range(c) if cm[i].sum() or cm[:, i].sum()]
    mf1 = float(f1[used].mean()) if used else 0.0
    return cm, float(acc), mf1, prec, rec, f1, used


def load(ddir):
    p = os.path.join(ddir, "trials.npz")
    if not os.path.exists(p):
        raise SystemExit(f"[错误] 找不到 {p}；先跑 prepare_trial_dataset.py")
    z = np.load(p, allow_pickle=False)
    y = z["label7"].astype("int64")
    keep = y >= 0
    if "trial_class" in z.files:
        keep &= ~np.isin(z["trial_class"].astype(str), ("practice", "closing"))
    X, M = z["X"][keep], z["mask"][keep].astype(bool)
    frames = [X[i][M[i]] for i in range(len(X))]
    return frames, y[keep], z["subj"][keep].astype(str)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="用自评（试次级）校准 classify_fea 规则")
    ap.add_argument("--dataset", default="DataSet/MyDataSet/trial_dataset",
                    help="prepare_trial_dataset.py 的输出目录（含 trials.npz）")
    ap.add_argument("--min-frac", type=float, default=0.10,
                    help="试次汇总：非中性规则帧占有效帧的下限（与 train_trial.RULE_MIN_FRAC 一致）")
    ap.add_argument("--out", default=None, help="把结果写入该 JSON 文件")
    args = ap.parse_args()

    frames, y, subj = load(args.dataset)
    if len(y) == 0:
        print(f"[错误] {args.dataset} 里没有带 7 类自评的试次。")
        raise SystemExit(1)
    subjects = sorted(set(subj.tolist()))
    print(f"样本：{len(y)} 个试次（{len(subjects)} 名受试者；标签按试次绑定，刺激期 [onset, offset) 的有效帧）")
    dist = np.bincount(y, minlength=len(CLASS_NAMES))
    print("自评类别分布：" + ", ".join(f"{c}={int(dist[i])}" for i, c in enumerate(CLASS_NAMES)))

    pred = predict(frames, 1.6, args.min_frac)
    cm, acc, mf1, prec, rec, f1, _ = metrics(y, pred)
    print(f"\n=== 当前规则（K=1.6，汇总 min_frac={args.min_frac:g}）vs 自评 ===")
    print(f"accuracy={acc:.4f}  macro-F1={mf1:.4f}")
    print(f"{'类别':<10}{'precision':>10}{'recall':>10}{'f1':>10}{'support':>9}")
    for i, c in enumerate(CLASS_NAMES):
        print(f"{c:<10}{prec[i]:>10.3f}{rec[i]:>10.3f}{f1[i]:>10.3f}{int(dist[i]):>9}")
    print("\n混淆矩阵（行=自评真值，列=规则预测）：")
    print("          " + "".join(f"{c[:5]:>7}" for c in CLASS_NAMES))
    for i, c in enumerate(CLASS_NAMES):
        print(f"{c:<10}" + "".join(f"{int(cm[i][j]):>7}" for j in range(len(CLASS_NAMES))))

    # K：样本内扫描（描述）+ 留一受试者选择（样本外）
    preds_k = {k: predict(frames, k, args.min_frac) for k in K_GRID}
    sweep = []
    for k in K_GRID:
        _cm, a, f, *_ = metrics(y, preds_k[k])
        sweep.append({"k": k, "acc": round(a, 4), "macro_f1": round(f, 4)})
    best = max(sweep, key=lambda r: r["macro_f1"])
    loso, oos_pred = [], np.full(len(y), NEU, dtype="int64")
    if len(subjects) >= 2:
        for s in subjects:
            te = subj == s
            tr = ~te
            k_sel = max(K_GRID, key=lambda k: metrics(y[tr], preds_k[k][tr])[2])
            oos_pred[te] = preds_k[k_sel][te]
            loso.append({"held_out": s, "k": k_sel, "macro_f1": round(metrics(y[te], preds_k[k_sel][te])[2], 4)})
    print("\n=== neutral 系数 K（1 − K × max_other）===")
    print(f"当前 K=1.6 → macro-F1={mf1:.4f}")
    print(f"样本内最优 K={best['k']:.1f} → macro-F1={best['macro_f1']:.4f}（在同一批数据上挑的，偏乐观，只作描述）")
    oos = None
    if loso:
        oos = round(metrics(y, oos_pred)[2], 4)
        per_fold = ", ".join(f"{r['held_out']}→{r['k']:.1f}" for r in loso)
        print(f"留一受试者选 K（各折：{per_fold}）→ 样本外 macro-F1={oos:.4f}")
    print("[注意] 不要按这里的 K 改 fea_emotion.py：train_trial.py 的 rule 基线用同一张表，"
          "在本批受试者上调过的规则就不再是样本外基线。")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"dataset": args.dataset, "n": int(len(y)), "acc": acc, "macro_f1": mf1,
                       "min_frac": args.min_frac, "confusion": cm.tolist(), "classes": CLASS_NAMES,
                       "in_sample_best_k": best["k"], "in_sample_best_macro_f1": best["macro_f1"],
                       "loso_k": loso, "loso_macro_f1": oos, "sweep": sweep},
                      f, ensure_ascii=False, indent=1)
        print(f"\n[已写出] {args.out}")


if __name__ == "__main__":
    main()
