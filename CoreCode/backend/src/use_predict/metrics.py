"""分类评测指标（纯 Python，不依赖 sklearn / numpy；train_trial.py 与 train_predict.py 共用）。

balanced accuracy **只对 y_true 里出现过的类别取召回率均值**（审查 D11；与 sklearn 的 balanced_accuracy_score
相同）：没出现的类别没有召回率可言。

macro-F1（2026-11-26 修正）：
  macro_f1          标准定义——对 **y_true ∪ y_pred** 里出现过的类别取 F1 均值（同 sklearn f1_score(average="macro")
                    的默认 labels）。预测成留出受试者没报过的类别时，该类 F1 = 0 计入分母。
  macro_f1_present  旧口径（D11）：只对 y_true 里出现过的类别取均值。旧文档说「误报照样计入出现类别的
                    precision」不成立——误报落在没出现的那一类的列里，只扣真值类别的召回率，不扣任何出现类别的
                    precision；所以它 = 标准值 × |真值 ∪ 预测| / |真值|，受试者只报 3–4 类时会明显偏高，各折也
                    不在同一尺度。只作次要参考，与文献比较用 macro_f1。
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


def used_classes(cm):
    """真值或预测里出现过的类别（标准 macro-F1 的平均范围）。"""
    c = len(cm)
    return [k for k in range(c) if sum(cm[k]) > 0 or sum(cm[t][k] for t in range(c)) > 0]


def macro_f1(cm):
    """标准 macro-F1：真值 ∪ 预测里出现过的类别的 F1 均值；都为空返回 0。"""
    pcs = per_class(cm)
    ks = used_classes(cm)
    return sum(pcs[k]["f1"] for k in ks) / len(ks) if ks else 0.0


def macro_f1_present(cm):
    """旧口径：只对真值里出现过的类别取 F1 均值（偏高，见模块说明）。"""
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
    """→ {n, acc, bacc, macro_f1, macro_f1_present, present, support}。"""
    cm = confusion(y_true, y_pred, n_classes)
    return {"n": int(sum(sum(r) for r in cm)), "acc": round(accuracy(cm), digits),
            "bacc": round(balanced_accuracy(cm), digits), "macro_f1": round(macro_f1(cm), digits),
            "macro_f1_present": round(macro_f1_present(cm), digits),
            "present": present_classes(cm), "support": [sum(r) for r in cm]}
