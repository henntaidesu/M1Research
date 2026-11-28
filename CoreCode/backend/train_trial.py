"""试次级 LOSO 训练与评测（正式链路第 4 步；Docs/采集链路真机化_接口约定_2026-11-22.md §4.2，审查 D3 / D11）。

读 DataSet/MyDataSet/prepare_trial_dataset.py 的输出（trials.npz + meta.json + subjects.json），
留一受试者交叉验证（LOSO），超参固定、**绝不在留出受试者上挑参数**。

  特征   每个试次、每个 blendshape 维度相对注视基线（fix_mean）的 mean / std / max / p90，只用 mask 为真的帧。
         --channels expr（默认）去掉 Eyes_Look_*（8 维，眼动方向——看哪儿取决于刺激画面，不是表情）与 Tongue_*
         （7 维，Quest Pro 舌头通道基本无信号）→ 55 维 × 4 = 220 维；--channels all 用全部 70 维 → 280 维。
         fix_ok 为假（该试次没算出注视基线）时退回该受试者静息均值（subjects.json），再没有就不减。
         --no-baseline 不减基线（H4 消融）。
  模型   训练折上标准化 → L2 多项逻辑回归（torch LBFGS，float64，类别按频率反比加权），C 固定（默认 1.0，
         与 sklearn 的 C 同义：损失 = Σ 样本权重 × 交叉熵 + ||W||² / (2C)）。不依赖 sklearn。
  基线   majority：训练折多数类；
         stimulus：不看表情，只看「放了哪个刺激」——训练折里同一 stimulus_id 的自评众数（该刺激不在训练折时退回
         同一 condition 的众数，再没有退回训练折多数类；平票按训练折整体频率、再按类别下标）。每个刺激所有受试者
         都看，LOSO 不隔离刺激身份，所以 blendshape 模型要比这条基线好，才说明表情带来了刺激身份之外的信息；
         face_stim：刺激先验（训练行按嵌套留一受试者计算，防止自身标签泄漏）+ blendshape 特征的逻辑回归——
         它优于 stimulus 才说明表情在刺激身份之外有信息（H5 的预测版）；
         rule：classify_fea 逐帧判 7 类（只有 label7 任务有，规则表取自 src/use_model/fea_emotion.py，与在线判定
         同一份）后按试次汇总，汇总规则见 RULE_MIN_FRAC。
  任务   valence2（默认，研究设计 T1-V 主任务）| arousal2（≤ 4 为低、≥ 6 为高，去掉 5 的试次；spec §M）|
         label7（自评 7 类，次要任务，未选的试次不参与）| valence3 | arousal3（1–3 / 4–6 / 7–9 分三档）。
         practice / closing 试次（trial_class）不参与（prepare_trial_dataset 已去掉，这里再防一次）。
  划分   --cv loso（默认，留一受试者）| loso_xstim（再留出一组场景：测试场景不在训练里，见 cv_splits）。
  指标   每个留出受试者：accuracy、balanced accuracy（对该受试者真值里出现过的类别取召回率均值）、
         macro-F1（标准定义：真值 ∪ 预测类别；旧口径「只算真值类别」另存 macro_f1_present，偏高）——见
         src/use_predict/metrics.py。均值 ± sd 只计真值类别 ≥ 2 的受试者（scored），pooled 用全部试次。
  检验   --perm B：置换检验（--perm-scheme subject = 受试者内置换，比随机好？；stimulus = 同一刺激内跨受试者置换，
         刺激身份之外还有信息？；both 默认），p = (1 + #{零 ≥ 观测}) / (B + 1)。
  输出   <out-dir>/trial_<cv>_<task>.json（汇总 + 各折）与 trial_<cv>_<task>_pred.csv（逐试次预测）；
         --channels all 加 _all，--no-baseline 加 _nobase，不覆盖默认结果。out-dir 默认 CoreCode/backend/Eval。
  模型   --save-model DIR：评测后在全部可用试次上用同一流程 / 超参拟合最终模型 → DIR/model.npz + model.json
         （附 LOSO 估计；训练数据含 simulated 受试者时 model.json 标 simulated + warning）。
         --apply DIR：不训练，用保存的模型预测另一个 prepare_trial 数据集 → <out-dir>/apply_<DIR 名>_pred.csv。

用法（在仓库根目录运行）：
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task valence3 --loso --out-dir scratch/eval
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --perm 1000 --save-model CoreCode/backend/Model/trial_valence2
    python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset_new --apply CoreCode/backend/Model/trial_valence2
"""
import argparse
import csv
import json
import re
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
# 上半脸 = 头显眼部摄像头看到的眉 / 眼睑 / 颧部；下半脸 = 其余表情通道（口、颌、颊、鼻）。混淆检查用（审查 2026-11-26）：
# 360° 场景里「往哪看」由画面决定（天空 / 地面），抬眼 / 低头会带动眉与眼睑通道，上半脸单独就能认出刺激。
UPPER_FACE = ("Brow_Lowerer_", "Inner_Brow_Raiser_", "Outer_Brow_Raiser_", "Eyes_Closed_", "Lid_Tightener_",
              "Upper_Lid_Raiser_", "Cheek_Raiser_")
_EXPR = [i for i, n in enumerate(FEA_NAMES) if not n.startswith(EXPR_DROP_PREFIX)]
CHANNELS_NONE = "none"          # --channels none --head：只用头动 / 视线
CHANNELS = {"all": list(range(len(FEA_NAMES))),
            "expr": _EXPR,
            "upper": [i for i in _EXPR if FEA_NAMES[i].startswith(UPPER_FACE)],
            "lower": [i for i in _EXPR if not FEA_NAMES[i].startswith(UPPER_FACE)],
            "look": [i for i, n in enumerate(FEA_NAMES) if n.startswith("Eyes_Look_")],   # 只看视线方向（对照）
            "none": []}
NON_MAIN_CLASSES = ("practice", "closing")
STATS = ("mean", "std", "max", "p90")
MODELS = ("model", "majority", "stimulus", "face_stim", "rule")
MIN_FOLD_CLASSES = 2        # 均值 ± sd 只计真值里至少有 2 类的留出受试者
RULE_MIN_FRAC = 0.10        # rule 基线：非中性规则帧占有效帧 ≥ 10% 才判非中性（事先固定，不在留出受试者上调）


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


def head_features(d, idx, mask):
    """头动 / 视线对照特征（--head）：刺激期有效帧上 head pitch、|head yaw|、head roll、双眼 gaze pitch 均值的
    mean / std / max / p90（4 × 4 = 16 维；没有这些列的数据集返回 None）。不减基线：朝向本身就是要检验的混淆。"""
    if "head" not in d:
        return None
    H = d["head"][idx].astype("float64")                               # (N, T, 3) yaw, pitch, roll
    cols = [H[:, :, 1], np.abs(H[:, :, 0]), H[:, :, 2]]
    if "gaze" in d:
        G = d["gaze"][idx].astype("float64")                           # (N, T, 5) l_yaw, l_pitch, r_yaw, r_pitch, conf
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            cols.append(np.nanmean(G[:, :, [1, 3]], axis=2))
    A = np.stack(cols, axis=2)
    A = np.where(mask[:, :, None], A, np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        f = np.concatenate([np.nanmean(A, 1), np.nanstd(A, 1), np.nanmax(A, 1), np.nanpercentile(A, 90, axis=1)], axis=1)
    f[~np.isfinite(f)] = 0.0
    return f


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


def rule_votes(X, mask, min_frac=None):
    """逐帧规则 → 试次标签：非中性帧里最多的一类占有效帧 ≥ min_frac（默认 RULE_MIN_FRAC）时判该类，否则 neutral。

    不用「全部帧多数投票」：自发表情弱且短，绝大多数帧被规则判 neutral，多数投票几乎总是 neutral，
    rule 就退化成 majority（模拟数据上 118/118 判 neutral），「模型优于规则」的比较没有意义。"""
    min_frac = RULE_MIN_FRAC if min_frac is None else min_frac
    fn = _rule_frames_vec if _rule_parity(X, mask) else _rule_frames_exact
    neu = CLASS_NAMES.index("neutral")
    pred = np.full(len(X), neu, dtype="int64")
    for i in range(len(X)):
        fr = X[i][mask[i]]
        if not len(fr):
            continue
        cnt = np.bincount(fn(fr), minlength=len(CLASS_NAMES)).astype("float64")
        cnt[neu] = -1.0
        k = int(cnt.argmax())
        if cnt[k] >= min_frac * len(fr):
            pred[i] = k
    return pred, fn is _rule_frames_vec


def stim_prior(sid_fit, cond_fit, y_fit, sid_q, cond_q, K, alpha=1.0):
    """刺激先验：查询行的刺激在 fit 行里的自评分布（加 alpha 个「整体分布」伪计数平滑）→ (n_q, K)。
    该刺激不在 fit 行里时用同一 condition 的分布，再没有用整体分布。"""
    glob = np.bincount(y_fit, minlength=K).astype("float64") + 1e-3
    glob /= glob.sum()
    by_sid, by_cond = {}, {}
    for k_, c_, yy in zip(sid_fit, cond_fit, y_fit):
        by_sid.setdefault(k_, np.zeros(K))[yy] += 1
        by_cond.setdefault(c_, np.zeros(K))[yy] += 1
    out = np.empty((len(sid_q), K))
    for j, (k_, c_) in enumerate(zip(sid_q, cond_q)):
        cnt = by_sid.get(k_) if k_ in by_sid else by_cond.get(c_)
        cnt = np.zeros(K) if cnt is None else cnt
        out[j] = (cnt + alpha * glob) / (cnt.sum() + alpha)
    return out


def face_stim_features(feats, y, subj, sid, cond, tr, te, K):
    """「刺激先验 + 表情」组合模型的特征（H5：表情在刺激身份之外是否还有信息）。
    训练行的刺激先验按**嵌套留一受试者**算（只用训练折里其他受试者的同一刺激），否则自己的标签进了自己的特征；
    测试行用全部训练行。返回 (训练特征, 测试特征)：[blendshape 特征, log 先验]。"""
    tri = np.where(tr)[0]
    pr_tr = np.empty((len(tri), K))
    for s_ in np.unique(subj[tri]):
        q = subj[tri] == s_
        fit = tri[~q]
        if len(fit) == 0:
            pr_tr[q] = 1.0 / K
            continue
        pr_tr[q] = stim_prior(sid[fit], cond[fit], y[fit], sid[tri[q]], cond[tri[q]], K)
    pr_te = stim_prior(sid[tr], cond[tr], y[tr], sid[te], cond[te], K)
    return (np.concatenate([feats[tr], np.log(pr_tr + 1e-3)], axis=1),
            np.concatenate([feats[te], np.log(pr_te + 1e-3)], axis=1))


def stimulus_baseline(sid_tr, cond_tr, y_tr, sid_te, cond_te, K):
    """不看表情的「刺激身份」基线：→ (预测, Counter(来源 stimulus / condition / majority))。

    训练折里同一 stimulus_id 的自评众数；该刺激不在训练折 → 同一 condition 的众数 → 训练折多数类。
    平票：训练折整体频率高的类优先，再按类别下标（确定性）。"""
    prior = np.bincount(y_tr, minlength=K).astype("float64")
    tie = prior / (prior.sum() + 1.0) * 1e-3 - np.arange(K) * 1e-9

    def mode(ys):
        return int((np.bincount(ys, minlength=K) + tie).argmax())

    by_sid, by_cond = {}, {}
    for key, table in ((sid_tr, by_sid), (cond_tr, by_cond)):
        groups = {}
        for k, yy in zip(key, y_tr):
            if k:
                groups.setdefault(k, []).append(int(yy))
        table.update({k: mode(np.asarray(v)) for k, v in groups.items()})
    maj = mode(y_tr)
    out, src = np.empty(len(sid_te), dtype="int64"), Counter()
    for j, (s, c) in enumerate(zip(sid_te, cond_te)):
        if s in by_sid:
            out[j], how = by_sid[s], "stimulus"
        elif c in by_cond:
            out[j], how = by_cond[c], "condition"
        else:
            out[j], how = maj, "majority"
        src[how] += 1
    return out, src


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
_SCENE_RE = re.compile(r"^(S\d+)_")


def scene_of(stimulus_id: str) -> str:
    """stimulus_id（<pair>:<line>，pair = S03_<时间>_<序号>）→ 场景（S03）；认不出时用去掉 :line 的整个 id。
    同一场景的不同候选全景 / 图片线与视频线归到一起，跨刺激划分时一起留出。"""
    base = str(stimulus_id).split(":")[0]
    m = _SCENE_RE.match(base)
    return m.group(1) if m else base


def scene_groups(scene, cond, G):
    """场景 → 组号 0..G−1：每个 condition 内按场景名排序后轮流分组，使每组各 condition 的场景数尽量均衡。"""
    by_cond = {}
    for sc, c in zip(scene, cond):
        by_cond.setdefault(c, set()).add(sc)
    grp = {}
    for c in sorted(by_cond):
        for i, sc in enumerate(sorted(by_cond[c])):
            grp.setdefault(sc, i % G)
    return grp


def cv_splits(subj, scene, cond, subjects, cv, G):
    """→ [(留出受试者, 训练掩码, 测试掩码)]。
    loso       ：测试 = 该受试者全部试次，训练 = 其余受试者全部试次。
    loso_xstim ：再按场景分 G 组；测试 = 该受试者第 g 组场景的试次，训练 = 其余受试者**不含第 g 组场景**的试次。
                 测试场景在训练折里从未出现，模型无法靠「认出是哪个刺激」得分（审查 2026-11-26）。"""
    out = []
    if cv == "loso":
        for held in subjects:
            te = subj == held
            out.append((held, ~te, te))
        return out
    grp = scene_groups(scene, cond, G)
    g_of = np.asarray([grp[sc] for sc in scene])
    for held in subjects:
        for g in range(G):
            te = (subj == held) & (g_of == g)
            tr = (subj != held) & (g_of != g)
            out.append((held, tr, te))
    return out


def cv_mean_bacc(feats, y, subj, splits, subjects, K, C, max_iter, scored=None):
    """只跑模型 → 各留出受试者 bacc 的均值（置换检验用，与 run() 同一划分与流程）。
    scored：参与平均的受试者（置换检验固定用真实标签下类别 ≥ MIN_FOLD_CLASSES 的那批）；None = 按 y 现算。"""
    pred = np.full(len(y), -1, dtype="int64")
    for _held, tr, te in splits:
        if te.sum() == 0 or tr.sum() == 0:
            continue
        ftr, fte = standardize(feats[tr], feats[te])
        pred[te], _ = predict_logreg(fit_logreg(ftr, y[tr], C=C, max_iter=max_iter), fte)
    vals = []
    for s in subjects:
        m = (subj == s) & (pred >= 0)
        ok = (s in scored) if scored is not None else len(np.unique(y[m])) >= MIN_FOLD_CLASSES
        if m.any() and ok:
            vals.append(metrics.evaluate(y[m], pred[m], K)["bacc"])
    return float(np.mean(vals)) if vals else 0.0


def permutation_test(feats, y, subj, sid, splits, subjects, K, args, scheme):
    """置换检验：重排标签 B 次、重跑同一交叉验证 → 「各留出受试者 bacc 均值」的零分布；
    p = (1 + #{零 ≥ 观测}) / (B + 1)。
    scheme = subject ：受试者内置换（保留每人的类别分布）。零假设：blendshape 与自评无关。
                       它同时打断了刺激身份与标签的联系，显著只说明「比随机好」。
    scheme = stimulus：同一刺激内跨受试者置换（保留「刺激 → 标签」的联系，打断个人层面的联系）。
                       零假设：blendshape 在刺激身份之外没有提供关于自评的信息（H5 的置换版）。"""
    rng = np.random.default_rng(args.perm_seed)
    scored = {s for s in subjects if len(np.unique(y[subj == s])) >= MIN_FOLD_CLASSES}
    observed = cv_mean_bacc(feats, y, subj, splits, subjects, K, args.C, args.max_iter, scored)   # 与零分布同一算法、不取整
    key = subj if scheme == "subject" else sid
    groups = [np.where(key == k)[0] for k in sorted(set(key.tolist()))]
    null = []
    for _ in range(args.perm):
        yp = y.copy()
        for ii in groups:
            yp[ii] = y[rng.permutation(ii)]
        null.append(cv_mean_bacc(feats, yp, subj, splits, subjects, K, args.C, args.max_iter, scored))
    null = np.asarray(null)
    return {"scheme": scheme, "B": int(args.perm), "seed": int(args.perm_seed),
            "stat": "各留出受试者 bacc 的均值（模型）", "observed": round(float(observed), 4),
            "null_mean": round(float(null.mean()), 4), "null_p95": round(float(np.percentile(null, 95)), 4),
            "p": round(float((1 + (null >= observed - 1e-9).sum()) / (len(null) + 1)), 4)}


def _agg(folds, name, key):
    """各留出受试者的均值 ± sd；只计真值类别数 ≥ MIN_FOLD_CLASSES 的受试者（scored）：只报了一类时 bacc 就是
    该类召回率，常数预测也能得 1.0，均值会被抬高。"""
    vals = [f[name][key] for f in folds if f.get(name) and f.get("scored")]
    if not vals:
        return None
    return {"mean": round(float(np.mean(vals)), 4), "n": len(vals),
            "sd": round(float(np.std(vals, ddof=1)), 4) if len(vals) > 1 else 0.0}


def build_features(d, dmeta, subj_stats, idx, channels, head, first_s, no_baseline):
    """试次 idx → (特征, X, mask, 基线来源)。LOSO 评测、--save-model 与 --apply 共用这一条流程。"""
    base, base_src = trial_baselines(d, subj_stats, no_baseline)
    X, mask = d["X"][idx], d["mask"][idx].astype(bool)
    if first_s:
        # 早期预测（RQ2）：只用刺激开始后前 first_s 秒（同一模型 / 基线逐 k 比较；刺激身份基线与 k 无关）
        k = int(round(first_s * float(dmeta.get("rate_hz") or 30.0)))
        mask = mask.copy()
        mask[:, k:] = False
    ch = CHANNELS[channels]
    if not ch and not head:
        raise SystemExit("[错误] --channels none 只能和 --head 一起用")
    if X.shape[2] != len(FEA_NAMES):
        raise SystemExit(f"[错误] trials.npz 的 X 是 {X.shape[2]} 维，读取端按 {len(FEA_NAMES)} 维的通道名选通道")
    feats = trial_features(X[:, :, ch], mask, base[idx][:, ch])
    if head:
        hf = head_features(d, idx, mask)
        if hf is None:
            raise SystemExit("[错误] --head：trials.npz 里没有 head 列（fea.csv 没有头部 / 视线列的旧数据）")
        feats = hf if channels == "none" else np.concatenate([feats, hf], axis=1)
    return feats, X, mask, base_src


def feature_names(channels, head, has_gaze):
    """特征列名，与 build_features 的列顺序一致（写进 model.json，方便看权重）。"""
    names = [f"{s}:{FEA_NAMES[i]}" for s in STATS for i in CHANNELS[channels]]
    if head:
        cols = ("head_pitch", "|head_yaw|", "head_roll") + (("gaze_pitch",) if has_gaze else ())
        hn = [f"{s}:{c}" for s in STATS for c in cols]
        names = hn if channels == "none" else names + hn
    return names


def run(args):
    ddir = Path(args.dataset)
    d, dmeta, subj_stats = load_dataset(ddir)
    labels = TASKS[args.task]
    K = len(labels)
    y_all, keep = task_targets(d, args.task)
    if keep.sum() == 0:
        raise SystemExit(f"[错误] 任务 {args.task} 没有可用试次")
    idx = np.where(keep)[0]
    feats, X, mask, base_src = build_features(d, dmeta, subj_stats, idx, args.channels, args.head,
                                              args.first_s, args.no_baseline)
    ch = CHANNELS[args.channels]
    y = y_all[idx]
    subj = d["subj"][idx].astype(str)
    subjects = sorted(set(subj.tolist()))
    if len(subjects) < 2:
        raise SystemExit(f"[错误] LOSO 至少需要 2 名受试者，当前 {len(subjects)} 名")

    rule_pred, rule_vec = (rule_votes(X, mask) if args.task == "label7" else (None, None))   # 规则表用全部 70 维
    sid = d["stimulus_id"][idx].astype(str) if "stimulus_id" in d else np.full(len(idx), "")
    cond = d["condition"][idx].astype(str) if "condition" in d else np.full(len(idx), "")

    scene = np.asarray([scene_of(x) for x in sid])
    splits = cv_splits(subj, scene, cond, subjects, args.cv, args.stim_groups)

    preds = {m: np.full(len(y), -1, dtype="int64") for m in MODELS}
    p_model = np.full(len(y), np.nan)
    stim_src = Counter()
    n_train = Counter()
    for held, tr, te in splits:
        if te.sum() == 0 or tr.sum() == 0:
            continue
        ftr, fte = standardize(feats[tr], feats[te])
        m = fit_logreg(ftr, y[tr], C=args.C, max_iter=args.max_iter)
        preds["model"][te], p_model[te] = predict_logreg(m, fte)
        preds["majority"][te] = int(np.bincount(y[tr], minlength=K).argmax())
        ps, src = stimulus_baseline(sid[tr], cond[tr], y[tr], sid[te], cond[te], K)
        preds["stimulus"][te] = ps
        stim_src.update(src)
        gtr, gte = face_stim_features(feats, y, subj, sid, cond, tr, te, K)
        gtr, gte = standardize(gtr, gte)
        preds["face_stim"][te], _ = predict_logreg(fit_logreg(gtr, y[tr], C=args.C, max_iter=args.max_iter), gte)
        n_train[held] = max(n_train[held], int(tr.sum()))
        if rule_pred is not None:
            preds["rule"][te] = rule_pred[te]

    folds = []
    for held in subjects:
        te = (subj == held) & (preds["model"] >= 0)
        if not te.any():
            continue
        present = np.unique(y[te])
        fold = {"held_out": held, "n_test": int(te.sum()), "n_train_max": n_train[held],
                "test_classes": [labels[k] for k in present], "scored": bool(len(present) >= MIN_FOLD_CLASSES)}
        for name in MODELS:
            if name == "rule" and rule_pred is None:
                continue
            fold[name] = metrics.evaluate(y[te], preds[name][te], K)
        folds.append(fold)
    scored = [f for f in folds if f["scored"]]

    summary = {}
    for name in MODELS:
        if not any(f.get(name) for f in folds):
            continue
        ok = preds[name] >= 0
        summary[name] = {"acc": _agg(folds, name, "acc"), "bacc": _agg(folds, name, "bacc"),
                         "macro_f1": _agg(folds, name, "macro_f1"),
                         "macro_f1_present": _agg(folds, name, "macro_f1_present"),
                         "pooled": metrics.evaluate(y[ok], preds[name][ok], K)}
    wins = sum(1 for f in scored if f["model"]["bacc"] > f["majority"]["bacc"])
    wins_stim = sum(1 for f in scored if f["model"]["bacc"] > f["stimulus"]["bacc"])
    wins_fs = sum(1 for f in scored if f["face_stim"]["bacc"] > f["stimulus"]["bacc"])
    perm = []
    if args.perm > 0 and summary.get("model", {}).get("bacc"):
        for sch in (("subject", "stimulus") if args.perm_scheme == "both" else (args.perm_scheme,)):
            perm.append(permutation_test(feats, y, subj, sid, splits, subjects, K, args, sch))
    res = {
        "task": args.task, "classes": labels, "protocol": args.cv, "dataset": str(ddir),
        "cv_note": {"loso": "留一受试者；测试刺激在训练折里都出现过（刺激身份可被利用，对照 stimulus 基线）",
                    "loso_xstim": f"留一受试者 × 留 1/{args.stim_groups} 场景（每个 condition 内轮流分组）："
                                  "测试场景在训练折里从未出现"}[args.cv],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": {"C": args.C, "max_iter": args.max_iter, "features": [f"{s}(blendshape−基线)" for s in STATS],
                   "channels": args.channels, "n_channels": len(ch), "head_features": bool(args.head),
                   "first_s": args.first_s or None,
                   "dropped_channels": [FEA_NAMES[i] for i in range(len(FEA_NAMES)) if i not in set(ch)],
                   "binning": {"valence2": "≤4 → low, ≥6 → high, 5 去掉", "arousal2": "≤4 → low, ≥6 → high, 5 去掉",
                               "valence3": "1–3 / 4–6 / 7–9", "arousal3": "1–3 / 4–6 / 7–9"}.get(args.task, ""),
                   "baseline": "none" if args.no_baseline else "fixation（缺则静息均值）", "class_weight": "balanced",
                   "standardize": "训练折均值 / 标准差", "hyperparams": "固定，不在留出受试者上选择"},
        "baseline_src": dict(base_src),
        "rule_impl": None if rule_pred is None else ("vectorized(核对一致)" if rule_vec else "classify_fea 逐帧"),
        "rule_agg": None if rule_pred is None else f"非中性规则帧最多的一类占有效帧 ≥ {RULE_MIN_FRAC:g} 判该类，否则 neutral",
        "stimulus_baseline": {"rule": "训练折同一 stimulus_id 的众数 → 同一 condition 的众数 → 训练折多数类",
                              "src": dict(stim_src)},
        "n_trials": int(len(y)), "n_subjects": len(subjects), "subjects": subjects,
        "class_counts": {labels[k]: int((y == k).sum()) for k in range(K)},
        "per_subject_counts": {s: int((subj == s).sum()) for s in subjects},
        "chance_bacc": round(1.0 / K, 4),
        "chance_note": "1/K = 均匀随机猜的期望 bacc；常数预测（多数类）在只报了 m 类的受试者上得 1/m。"
                       "判断是否高于机会用置换检验（--perm），不要直接和 1/K 比",
        "metric_note": "bacc 对留出受试者真值里出现过的类别取召回率均值；macro_f1 为标准定义（真值 ∪ 预测类别），"
                       "macro_f1_present 为旧口径（只算真值类别，偏高）；均值 ± sd 只计真值类别 ≥ "
                       f"{MIN_FOLD_CLASSES} 的受试者（scored），pooled 用全部试次",
        "n_folds_scored": f"{len(scored)}/{len(folds)}",
        "summary": summary, "model_beats_majority_folds": f"{wins}/{len(scored)}",
        "model_beats_stimulus_folds": f"{wins_stim}/{len(scored)}",
        "face_stim_beats_stimulus_folds": f"{wins_fs}/{len(scored)}",
        "face_stim_note": "face_stim = 刺激先验（训练行按嵌套留一受试者计算）+ blendshape 特征的逻辑回归；"
                          "它优于 stimulus 基线才说明表情在刺激身份之外提供了信息（H5）",
        "permutation": perm,
        "dataset_meta": {k: dmeta.get(k) for k in ("build_id", "usable_rule", "min_trials", "rate_hz", "max_s",
                                                     "n_trials", "subjects", "excluded_subjects", "include_pilot")},
        "folds": folds,
    }

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = (f"trial_{args.cv}_{args.task}" + ("" if args.channels == "expr" else f"_{args.channels}")
            + ("_head" if args.head else "") + (f"_k{args.first_s:g}" if args.first_s else "")
            + ("_nobase" if args.no_baseline else ""))
    jpath = out_dir / f"{stem}.json"
    jpath.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    cpath = out_dir / f"{stem}_pred.csv"
    cols = ["subj", "session", "trial", "stimulus_id", "condition", "trial_class", "rating_mode", "rating_src",
            "y", "y_name", "pred_model", "pred_model_name", "p_model", "pred_majority", "pred_stimulus", "pred_face_stim", "pred_rule"]
    with open(cpath, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for j, i in enumerate(idx):
            g = (lambda k: str(d[k][i]) if k in d else "")
            w.writerow([g("subj"), g("session"), g("trial"), g("stimulus_id"), g("condition"), g("trial_class"),
                        g("rating_mode"), g("rating_src"), int(y[j]), labels[y[j]], int(preds["model"][j]),
                        labels[preds["model"][j]] if preds["model"][j] >= 0 else "",
                        "" if not np.isfinite(p_model[j]) else round(float(p_model[j]), 4),
                        int(preds["majority"][j]), int(preds["stimulus"][j]), int(preds["face_stim"][j]),
                        "" if rule_pred is None else int(preds["rule"][j])])
    mdir = save_model(args, feats, y, labels, dmeta, res, jpath, has_gaze="gaze" in d) if args.save_model else None
    return res, jpath, cpath, mdir


# ── 最终模型：保存 / 应用 ─────────────────────────────────────────────
MODEL_KIND = "trial_logreg"
MODEL_VERSION = 1


def save_model(args, feats, y, labels, dmeta, res, jpath, has_gaze):
    """在全部可用试次上按与 LOSO 相同的特征流程与超参拟合最终模型并保存。LOSO 只用来估计它在新受试者上的表现，
    不在留出受试者上挑任何东西。→ <dir>/model.npz（W, b, classes, mu, sd）+ <dir>/model.json（流程参数、训练来源、
    LOSO 估计、权重最大的特征）。"""
    mdir = Path(args.save_model)
    mu, sd = feats.mean(axis=0), feats.std(axis=0)
    sd = np.where(sd < 1e-8, 1.0, sd)
    Z = (feats - mu) / sd
    m = fit_logreg(Z, y, C=args.C, max_iter=args.max_iter)
    if m["W"] is None:
        raise SystemExit("[错误] --save-model：可用试次只有一个类别，拟合不出模型")
    pred, _ = predict_logreg(m, Z)
    K = len(labels)
    names = feature_names(args.channels, args.head, has_gaze)
    if len(names) != Z.shape[1]:
        raise SystemExit(f"[错误] 特征名 {len(names)} 个，特征 {Z.shape[1]} 维（feature_names 与 build_features 不一致）")
    # 每个类别：权重减去各类别平均（标准化单位），取最大的 10 个（二分类时两类互为相反数）
    Wc = m["W"] - m["W"].mean(axis=1, keepdims=True)
    top = {labels[c]: [[names[i], round(float(Wc[i, j]), 4)] for i in np.argsort(-Wc[:, j])[:10]]
           for j, c in enumerate(m["classes"])}
    sim = list(dmeta.get("simulated_subjects") or [])
    s = res["summary"]
    info = {
        "kind": MODEL_KIND, "version": MODEL_VERSION, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "simulated": bool(sim),
        "warning": (f"训练数据含模拟受试者 {sim}（simulate_sessions.py 合成）：只用来检验训练 / 保存 / 应用流程，"
                    "不能当研究结果，也不要拿去预测真实受试者") if sim else None,
        "task": args.task, "labels": labels, "classes_fitted": [labels[k] for k in m["classes"]],
        "features": {"channels": args.channels, "channel_names": [FEA_NAMES[i] for i in CHANNELS[args.channels]],
                     "head": bool(args.head), "has_gaze": bool(has_gaze), "first_s": args.first_s or None,
                     "no_baseline": bool(args.no_baseline), "stats": list(STATS), "n": int(Z.shape[1]),
                     "names": names, "rate_hz": dmeta.get("rate_hz"), "max_s": dmeta.get("max_s"),
                     "baseline": res["params"]["baseline"], "binning": res["params"]["binning"]},
        "fit": {"C": args.C, "max_iter": args.max_iter, "class_weight": "balanced",
                "standardize": "全部训练试次的均值 / 标准差（model.npz 的 mu / sd）"},
        "trained_on": {"dataset": str(Path(args.dataset)), "root": dmeta.get("root"), "build_id": dmeta.get("build_id"),
                       "subjects": res["subjects"], "simulated_subjects": sim, "n_trials": int(len(y)),
                       "class_counts": res["class_counts"]},
        "train_fit": {**{k: v for k, v in metrics.evaluate(y, pred, K).items() if k in ("acc", "bacc", "macro_f1")},
                      "note": "训练集上的再代入表现，必然偏乐观；新受试者上的预期看 loso_estimate"},
        "loso_estimate": {"report": str(jpath), "protocol": res["protocol"], "n_folds_scored": res["n_folds_scored"],
                          "summary": {n: {"bacc": s[n]["bacc"], "macro_f1": s[n]["macro_f1"]}
                                      for n in ("model", "majority", "stimulus", "face_stim") if n in s},
                          "model_beats_stimulus_folds": res["model_beats_stimulus_folds"],
                          "permutation": res["permutation"]},
        "top_weights": top,
    }
    mdir.mkdir(parents=True, exist_ok=True)
    np.savez(mdir / "model.npz", W=m["W"], b=m["b"], classes=m["classes"], mu=mu, sd=sd)
    (mdir / "model.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return mdir


def load_model(mdir: Path):
    """→ (model.json 内容, {"classes", "W", "b", "mu", "sd"})；核对模型类型与通道表。"""
    jp, zp = mdir / "model.json", mdir / "model.npz"
    if not jp.exists() or not zp.exists():
        raise SystemExit(f"[错误] {mdir} 里没有 model.json / model.npz（用 --save-model 生成）")
    info = json.loads(jp.read_text(encoding="utf-8"))
    if info.get("kind") != MODEL_KIND or int(info.get("version", 0)) > MODEL_VERSION:
        raise SystemExit(f"[错误] {mdir} 不是本脚本能读的模型（kind={info.get('kind')}, version={info.get('version')}）")
    f = info["features"]
    if f["channel_names"] != [FEA_NAMES[i] for i in CHANNELS[f["channels"]]]:
        raise SystemExit("[错误] 模型保存时的通道表与当前 fea_emotion.OVR_FACE_EXPRESSIONS / CHANNELS 不一致，不能直接套用")
    z = np.load(zp, allow_pickle=False)
    return info, {k: z[k] for k in ("classes", "W", "b", "mu", "sd")}


def apply_model(args):
    """--apply：用保存的模型预测数据集里全部正式试次（practice / closing 除外，没评分的也预测）；
    有自评的试次算指标。任务、通道、基线等全部取自 model.json，命令行上的 --task 等不起作用。"""
    mdir = Path(args.apply)
    info, m = load_model(mdir)
    d, dmeta, subj_stats = load_dataset(Path(args.dataset))
    f = info["features"]
    for k in ("rate_hz", "max_s"):
        if dmeta.get(k) != f.get(k):
            print(f"[警告] 数据集 {k}={dmeta.get(k)}，模型训练时 {k}={f.get(k)}：特征分布可能不同")
    labels, task = info["labels"], info["task"]
    K = len(labels)
    main = np.ones(len(d["X"]), dtype=bool)
    if "trial_class" in d:
        main = ~np.isin(d["trial_class"].astype(str), NON_MAIN_CLASSES)
    idx = np.where(main)[0]
    if not len(idx):
        raise SystemExit("[错误] 数据集里没有正式试次")
    feats, _X, _mask, base_src = build_features(d, dmeta, subj_stats, idx, f["channels"], f["head"],
                                                f["first_s"] or 0.0, f["no_baseline"])
    if feats.shape[1] != len(m["mu"]):
        raise SystemExit(f"[错误] 特征 {feats.shape[1]} 维，模型要 {len(m['mu'])} 维（--head 需要数据集有 head / gaze 列）")
    pred, conf = predict_logreg(m, (feats - m["mu"]) / m["sd"])
    y_all, keep = task_targets(d, task)
    y, lab = y_all[idx], keep[idx]
    subj = d["subj"][idx].astype(str)
    seen = sorted(set(subj.tolist()) & set(info["trained_on"]["subjects"]))

    print(f"\n# 应用模型 {mdir}（task={task}，训练于 {info['trained_on']['dataset']}，"
          f"{len(info['trained_on']['subjects'])} 名受试者 / {info['trained_on']['n_trials']} 个试次）")
    if info.get("warning"):
        print(f"[警告] {info['warning']}")
    if seen:
        print(f"[注意] 受试者 {seen} 在训练数据里，这些人的指标是再代入表现（偏乐观），不代表新受试者")
    print(f"数据集 {args.dataset}：{len(idx)} 个正式试次，其中 {int(lab.sum())} 个有该任务的自评；基线来源 {dict(base_src)}")
    rows = []
    for s_ in sorted(set(subj.tolist())) + ["(all)"]:
        sel = lab & ((subj == s_) if s_ != "(all)" else True)
        if sel.any():
            r = metrics.evaluate(y[sel], pred[sel], K)
            rows.append((s_, int(sel.sum()), r["acc"], r["bacc"], r["macro_f1"]))
    if rows:
        print("\n| subject | n | acc | bacc | macro-F1 |\n|---|---|---|---|---|")
        for s_, n, a, b, f1 in rows:
            print(f"| {s_} | {n} | {a:.3f} | {b:.3f} | {f1:.3f} |")
    print("预测分布：" + ", ".join(f"{labels[k]}={int((pred == k).sum())}" for k in range(K)))

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cpath = out_dir / f"apply_{mdir.name}_pred.csv"
    with open(cpath, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["subj", "session", "trial", "stimulus_id", "condition", "y", "y_name", "pred", "pred_name", "p"])
        for j, i in enumerate(idx):
            g = (lambda k: str(d[k][i]) if k in d else "")
            w.writerow([g("subj"), g("session"), g("trial"), g("stimulus_id"), g("condition"),
                        int(y[j]) if lab[j] else "", labels[y[j]] if lab[j] else "",
                        int(pred[j]), labels[pred[j]], round(float(conf[j]), 4)])
    print(f"\n[已保存] {cpath}")


def print_report(res):
    names = [n for n in MODELS if n in res["summary"]]
    print(f"\n# 试次级 {res['protocol']}：task={res['task']}（{res['n_subjects']} 名受试者，{res['n_trials']} 个试次；"
          f"通道 {res['params']['channels']} = {res['params']['n_channels']} 维）")
    print("类别分布：" + ", ".join(f"{k}={v}" for k, v in res["class_counts"].items()))
    print(f"基线来源：{res['baseline_src']}；chance（均匀随机）bacc = {res['chance_bacc']}（{res['chance_note']}）")
    print(f"划分：{res['cv_note']}")
    head = ["held_out", "n", "test classes"] + [f"{n} bacc / F1" for n in names]
    print("\n| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for f in res["folds"]:
        cells = [f["held_out"] + ("" if f.get("scored", True) else "（不计入均值）"), str(f["n_test"]),
                 ",".join(f["test_classes"])]
        cells += [f"{f[n]['bacc']:.3f} / {f[n]['macro_f1']:.3f}" if f.get(n) else "–" for n in names]
        print("| " + " | ".join(cells) + " |")
    s = res["summary"]
    cells = [f"均值 ± sd（{res['n_folds_scored']} 人）", "", ""] + [
        (f"{s[n]['bacc']['mean']:.3f}±{s[n]['bacc']['sd']:.3f} / "
         f"{s[n]['macro_f1']['mean']:.3f}±{s[n]['macro_f1']['sd']:.3f}") if s[n]["bacc"] else "–" for n in names]
    print("| " + " | ".join(cells) + " |")
    cells = ["pooled", str(res["n_trials"]), ""] + [f"{s[n]['pooled']['bacc']:.3f} / {s[n]['pooled']['macro_f1']:.3f}"
                                                    for n in names]
    print("| " + " | ".join(cells) + " |")
    print(f"\n模型 bacc 高于多数类基线的折：{res['model_beats_majority_folds']}；"
          f"高于刺激身份基线（不看表情）的折：{res['model_beats_stimulus_folds']}（{res['metric_note']}）")
    print(f"刺激身份基线来源：{res['stimulus_baseline']['src']}；"
          f"「刺激先验 + 表情」高于刺激基线的折：{res['face_stim_beats_stimulus_folds']}（H5）")
    for pm in res.get("permutation") or []:
        what = {"subject": "受试者内置换：比随机好？", "stimulus": "刺激内置换：刺激身份之外还有信息？"}[pm["scheme"]]
        print(f"置换检验（{what}，B={pm['B']}）：观测 {pm['observed']:.3f}，零分布均值 {pm['null_mean']:.3f}，"
              f"95% 分位 {pm['null_p95']:.3f}，p = {pm['p']:.4f}")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="试次级 LOSO：blendshape 统计特征 + L2 逻辑回归，"
                                             "对比多数类 / 刺激身份 / 规则基线")
    ap.add_argument("dataset", help="prepare_trial_dataset.py 的输出目录（含 trials.npz）")
    ap.add_argument("--task", choices=sorted(TASKS), default="valence2",
                    help="valence2（默认，研究设计 T1-V 主任务）；label7=自评 7 类（次要任务）；valence3 / arousal3 = 1–3 / 4–6 / 7–9 三档；"
                         "valence2 / arousal2 = ≤4 vs ≥6 两档（去掉 5）")
    ap.add_argument("--channels", choices=sorted(CHANNELS), default="expr",
                    help="expr（默认）= 去掉 Eyes_Look_* 与 Tongue_* 的 55 维表情通道；all = 全部 70 维；"
                         "upper / lower = 上 / 下半脸（混淆检查）；look = 只用 Eyes_Look_*；none = 不用 blendshape（配 --head）")
    ap.add_argument("--head", action="store_true",
                    help="加头动 / 视线俯仰特征（--channels none --head = 只看朝向的对照模型：它若与表情模型相当，"
                         "表情模型很可能只是认出了刺激）")
    ap.add_argument("--first-s", type=float, default=0.0,
                    help="只用刺激开始后前多少秒（早期预测 k 曲线；0 = 整段）")
    ap.add_argument("--loso", action="store_true", help="兼容旧命令（划分方式见 --cv，默认 loso）")
    ap.add_argument("--C", type=float, default=1.0, help="L2 逻辑回归的 C（固定超参，不要在留出受试者上调）")
    ap.add_argument("--max-iter", type=int, default=300, help="LBFGS 最大迭代数")
    ap.add_argument("--no-baseline", action="store_true", help="特征不减注视基线（H4 消融）")
    ap.add_argument("--perm", type=int, default=0,
                    help="置换检验的次数（0 = 不做；正式报告建议 ≥ 1000；方案见 --perm-scheme）")
    ap.add_argument("--perm-seed", type=int, default=0, help="置换检验的随机种子")
    ap.add_argument("--perm-scheme", choices=("subject", "stimulus", "both"), default="both",
                    help="subject = 受试者内置换（比随机好？）；stimulus = 同一刺激内跨受试者置换"
                         "（在刺激身份之外还有信息吗？）；both = 两种都做（默认）")
    ap.add_argument("--cv", choices=("loso", "loso_xstim"), default="loso",
                    help="loso = 留一受试者；loso_xstim = 留一受试者 × 留出一组场景（测试场景不在训练折里）")
    ap.add_argument("--stim-groups", type=int, default=4,
                    help="loso_xstim 的场景分组数（每个 condition 内轮流分组；默认 4：5 类条件 × 4 场景时每组 5 个场景）")
    ap.add_argument("--out-dir", default=str(HERE / "Eval"), help="输出目录（默认 CoreCode/backend/Eval）")
    ap.add_argument("--save-model", default=None, metavar="DIR",
                    help="LOSO 评测后，在全部可用试次上用同一流程与超参拟合最终模型，存到 DIR（model.npz + model.json，"
                         "附 LOSO 估计）；建议放 CoreCode/backend/Model/ 下")
    ap.add_argument("--apply", default=None, metavar="MODEL_DIR",
                    help="不训练：用 --save-model 存的模型预测 dataset 的全部正式试次，预测写到 "
                         "<out-dir>/apply_<模型目录名>_pred.csv（任务 / 通道等取自模型，忽略 --task 等）")
    args = ap.parse_args()

    if args.apply:
        apply_model(args)
        return
    res, jpath, cpath, mdir = run(args)
    print_report(res)
    print(f"\n[已保存] {jpath}\n[已保存] {cpath}")
    if mdir:
        print(f"[已保存] 最终模型（全部 {res['n_trials']} 个试次拟合）→ {mdir}")


if __name__ == "__main__":
    main()
