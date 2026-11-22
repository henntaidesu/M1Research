"""分类评测指标（纯 Python，不依赖 sklearn / numpy；train_trial.py 与 train_predict.py 共用）。

macro-F1 与 balanced accuracy **只对 y_true 里出现过的类别取平均**（审查 D11）：
LOSO 的一名留出受试者只有十几个试次，往往只覆盖 7 类中的几类；把没出现的类按 F1=0 算进分母，
3 类全对也只有 3/7 = 0.43，而且分数取决于这名受试者碰巧报了几类。
没出现在 y_true、却被预测出来的类别，误报照样计入出现类别的 precision，所以不会白占便宜。
"""


def confusion(y_true, y_pred, n_classes):
    """cm[t][p]（list of list）。"""
    cm = [[0] * n_classes for _ in range(n_classes)]
    for t, p in zip(y_true, y_pred):
        cm[int(t)][int(p)] += 1
    return cm


def per_class(cm):
    """每类 {precision, recall, f1, support}；support = 该类真值个数。"""
    c = len(cm)
    out = []
    for k in range(c):
        tp = cm[k][k]
        support = sum(cm[k])
        pred_n = sum(cm[t][k] for t in range(c))
        prec = tp / pred_n if pred_n else 0.0
        rec = tp / support if support else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        out.append({"precision": prec, "recall": rec, "f1": f1, "support": support})
    return out


def present_classes(cm):
    return [k for k in range(len(cm)) if sum(cm[k]) > 0]


def macro_f1(cm):
    """出现在真值里的类别的 F1 均值；真值为空返回 0。"""
    pcs = per_class(cm)
    ks = present_classes(cm)
    return sum(pcs[k]["f1"] for k in ks) / len(ks) if ks else 0.0


def balanced_accuracy(cm):
    """出现在真值里的类别的召回率均值。"""
    pcs = per_class(cm)
    ks = present_classes(cm)
    return sum(pcs[k]["recall"] for k in ks) / len(ks) if ks else 0.0


def accuracy(cm):
    total = sum(sum(r) for r in cm)
    return sum(cm[k][k] for k in range(len(cm))) / total if total else 0.0


def evaluate(y_true, y_pred, n_classes, digits=4):
    """→ {n, acc, bacc, macro_f1, present, support}。"""
    cm = confusion(y_true, y_pred, n_classes)
    return {"n": int(sum(sum(r) for r in cm)), "acc": round(accuracy(cm), digits),
            "bacc": round(balanced_accuracy(cm), digits), "macro_f1": round(macro_f1(cm), digits),
            "present": present_classes(cm), "support": [sum(r) for r in cm]}
