"""视频循环构造：在 I2V 片段里找最佳切点，用光流对齐的过渡把尾接回头（取代 crossfade_loop(12)）。

输入是已去补边（postprocess.unwrap）的 RGB uint8 帧列表，输出一个循环周期：
period[0..P-1] 播完再接 period[0] 无跳变。只依赖 numpy + OpenCV（DIS 光流），
光流与 warp 全部按等距全景左右相连处理（水平环绕补边）。

为什么不用旧的 crossfade_loop(frames, 12)：固定切点 (0, n-12) 两端内容差很多，12 帧线性淡化
就是两张错位画面叠在一起 —— 每 4.5 秒出现一次半透明的「双影」（船体、栏杆）。
这里做两件事（2026-11-23 视频实验，两者缺一不可）：
  1. find_loop：在 64x32 纬度加权缩略图上找代价最小的切点 (i, j)，j-i >= 72 帧；
     代价 = 过渡中要混合的 k+2 对帧的平均距离（结构层面：水 / 火花纹理被平均掉，船体 / 地平线说了算）。
  2. loop_from_cut(method="flow_vp")：过渡的两端沿门控的双向 DIS 光流相向 warp 再混合，
     边缘重合而不是叠成两条；混合用保方差版本（不发灰），alpha 用 smoothstep。
周期 72-95 帧（3-4 s）。编码时写整数个周期（frames_for_duration），文件自身循环也无跳变。

_DIS 是模块级缓存的 OpenCV 对象，非线程安全；生成器只有一个工作线程，不要在请求处理里并发调用。
来源：scratchpad vidlab/loop/looplib.py（实验专用的 pingpong / 分段拼接 / 首尾帧固定闭合已删）。
"""
import cv2
import numpy as np

# ----------------------------------------------------------------------------- helpers


def _latw(h):
    lat = (np.arange(h) + 0.5) / h * np.pi - np.pi / 2
    w = np.cos(lat)
    return (w / w.sum()).astype(np.float32)


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def _small(frames, width=256):
    h = width // 2
    return np.stack([cv2.resize(f, (width, h), interpolation=cv2.INTER_AREA) for f in frames]).astype(np.float32) / 255.0


def _blend(a, b, alpha):
    return np.clip((1 - alpha) * a.astype(np.float32) + alpha * b.astype(np.float32) + 0.5, 0, 255).astype(np.uint8)


def vp_blend(a, b, alpha, hf_sigma=3.0, stat_sigma=8.0, max_gain=1.45):
    """Variance-preserving crossfade. A plain blend of two UNcorrelated textures (water, foliage, sparks)
    loses high-frequency contrast (std x sqrt((1-a)^2+a^2), 0.71 at a=0.5): the washed-out, semi-
    transparent look of a crossfade. Split into low/high band; blend the low band normally; rescale the
    blended high band so its LOCAL variance equals the interpolated variance of the two inputs. Where the
    inputs are correlated (aligned structures) the gain stays ~1, so nothing is over-sharpened."""
    af, bf = a.astype(np.float32), b.astype(np.float32)
    la, lb = cv2.GaussianBlur(af, (0, 0), hf_sigma), cv2.GaussianBlur(bf, (0, 0), hf_sigma)
    ha, hb = af - la, bf - lb
    hm = (1 - alpha) * ha + alpha * hb
    ya, yb, ym = ha.mean(2), hb.mean(2), hm.mean(2)
    va = cv2.GaussianBlur(ya * ya, (0, 0), stat_sigma)
    vb = cv2.GaussianBlur(yb * yb, (0, 0), stat_sigma)
    vm = cv2.GaussianBlur(ym * ym, (0, 0), stat_sigma)
    target = (1 - alpha) * va + alpha * vb
    gain = np.clip(np.sqrt((target + 1e-3) / (vm + 1e-3)), 1.0, max_gain)[..., None]
    out = (1 - alpha) * la + alpha * lb + gain * hm
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------- loop-point search


def distance_matrix(frames, width=256, static_weight=False):
    """D[i, j] = latitude-weighted RMS RGB difference (0..1) between frames i and j at width x width/2.

    static_weight=True restricts the distance to the half of the pixels with the lowest temporal std
    (structures that should not move: boat, horizon, buildings)."""
    s = _small(frames, width)
    n, h = s.shape[0], s.shape[1]
    w = np.repeat(_latw(h)[:, None], s.shape[2], 1)
    if static_weight:
        std = s.mean(3).std(0)
        w = w * (std <= np.quantile(std, 0.5))
    w = w / w.sum()
    wr = np.sqrt(w)[None, :, :, None]                               # so that sum(w * d^2) is a weighted mean
    x = (s * wr).reshape(n, -1).astype(np.float64)
    sq = (x * x).sum(1)
    d2 = sq[:, None] + sq[None, :] - 2.0 * x @ x.T
    return np.sqrt(np.maximum(d2 / 3.0, 0.0))


def find_loop(frames, min_period=72, k=12, D=None, max_period=None, start_max=None, prefer_long=0.0):
    """Best cut for a loop that plays frames[i:j] and transitions over frames j..j+k-1 -> i..i+k-1.

    cost(i, j) = mean over t = -1..k of D[i+t, j+t]: exactly the frame pairs that get blended (plus one
    frame of context each side so the motion phase also matches). Constraint: j - i >= min_period,
    i >= 1, j + k <= n - 1. Returns dict(i, j, k, period, cost, cost_rel) where cost_rel = cost / median
    consecutive-frame distance (1 ~ a normal frame step; the baseline cut is typically 4-8).

    prefer_long > 0: among all cuts whose cost is within (1 + prefer_long) x the best cost, take the one
    with the LONGEST period (fewer repeats in 30 s); ties -> lower cost.
    """
    n = len(frames)
    if D is None:
        D = distance_matrix(frames)
    consec = np.median(np.diag(D, 1))
    cands = []
    i_hi = n if start_max is None else min(n, start_max + 1)
    ts = np.arange(-1, k + 1)
    for i in range(1, i_hi):
        j_lo = i + min_period
        j_hi = n - 1 - k if max_period is None else min(n - 1 - k, i + max_period)
        for j in range(j_lo, j_hi + 1):
            cands.append((float(D[i + ts, j + ts].mean()), i, j))
    if not cands:
        raise ValueError(f"clip too short: n={n}, min_period={min_period}, k={k}")
    best = min(cands)
    if prefer_long > 0:
        ok = [c for c in cands if c[0] <= best[0] * (1 + prefer_long)]
        best = max(ok, key=lambda c: (c[2] - c[1], -c[0]))
    c, i, j = best
    return {"i": i, "j": j, "k": k, "period": j - i, "cost": c, "cost_rel": c / consec if consec > 0 else None}


def baseline_cut_cost(frames, k=12, D=None):
    """cost_rel of the old fixed cut (i=0, j=n-k) for comparison."""
    n = len(frames)
    if D is None:
        D = distance_matrix(frames)
    consec = np.median(np.diag(D, 1))
    ts = np.arange(0, k)
    return float(D[ts, n - k + ts].mean() / consec) if consec > 0 else None


# ----------------------------------------------------------------------------- flow-warped transition

_DIS = {}


def _dis():
    if "d" not in _DIS:
        _DIS["d"] = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    return _DIS["d"]


def _wrap_blur(x, sigma):
    p = int(3 * sigma) + 1
    big = np.concatenate([x[:, -p:], x, x[:, :p]], 1)
    return cv2.GaussianBlur(big, (0, 0), sigma)[:, p:-p]


def _padded_flow(ga, gb, p):
    """DIS on horizontally wrap-padded grey images; returned flow is seamless at 0/360 (the left p
    columns are cross-faded with the flow computed on their copy at the right, like unwrap())."""
    W = ga.shape[1]
    big_a = np.concatenate([ga[:, -p:], ga, ga[:, :p]], 1)
    big_b = np.concatenate([gb[:, -p:], gb, gb[:, :p]], 1)
    f = _dis().calc(big_a, big_b, None)
    c = f[:, p:p + W].copy()
    a = np.linspace(0.0, 1.0, p, dtype=np.float32)[None, :, None]
    c[:, :p] = (1 - a) * f[:, p + W:p + W + p] + a * c[:, :p]
    return c


def flow_pair(a, b, work_width=640, wrap_pad=64, smooth_sigma=2.0, fb_rel=0.02, fb_abs=1.5, max_mag=64.0,
              gate=True):
    """Gated bidirectional DIS flow at full resolution: (f_ab, f_ba) with a(x) ~= b(x + f_ab(x)).

    Gate: a vector is kept only where it is forward/backward consistent, soft weight
    exp(-e^2 / (fb_rel*(|f_ab|^2+|f_ba'|^2) + fb_abs^2)) with e = |f_ab(x) + f_ba(x + f_ab(x))|
    (px at work_width), and shorter than max_mag. Between two unrelated states of water / fireworks the
    flow is noise and is dropped, so those areas fall back to a plain (variance-preserving) blend instead
    of being smeared; a pitching bow or drifting railings pass and get aligned."""
    H, W = a.shape[:2]
    wh = work_width // 2
    ga = cv2.cvtColor(cv2.resize(a, (work_width, wh), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
    gb = cv2.cvtColor(cv2.resize(b, (work_width, wh), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
    fab = _padded_flow(ga, gb, wrap_pad)
    fba = _padded_flow(gb, ga, wrap_pad)
    if smooth_sigma > 0:
        fab, fba = _wrap_blur(fab, smooth_sigma), _wrap_blur(fba, smooth_sigma)
    if gate:
        def conf(f1, f2):
            f2w = warp(f2, f1, pad=32)
            e2 = ((f1 + f2w) ** 2).sum(2)
            m1, m2 = (f1 ** 2).sum(2), (f2w ** 2).sum(2)
            c = np.exp(-e2 / (fb_rel * (m1 + m2) + fb_abs ** 2)) * (np.sqrt(m1) < max_mag)
            return _wrap_blur(c.astype(np.float32), 3.0)[..., None]
        fab, fba = fab * conf(fab, fba), fba * conf(fba, fab)
    s = W / work_width
    up = lambda f: cv2.resize(f, (W, H), interpolation=cv2.INTER_LINEAR) * s  # noqa: E731
    return up(fab), up(fba)


def flow(a, b, **kw):
    """Gated DIS flow a->b at full resolution (see flow_pair)."""
    return flow_pair(a, b, **kw)[0]


def warp(img, fl, pad=96):
    """Backward warp: out(x) = img(x + fl(x)), horizontally wrapping. Works for images and flow fields."""
    H, W = img.shape[:2]
    big = np.concatenate([img[:, -pad:], img, img[:, :pad]], 1)
    gx, gy = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
    mx = gx + fl[..., 0] + pad
    my = gy + fl[..., 1]
    interp = cv2.INTER_CUBIC if img.dtype == np.uint8 else cv2.INTER_LINEAR
    return cv2.remap(big, mx, my, interp, borderMode=cv2.BORDER_REPLICATE)


def flow_morph(a, b, alpha, f_ab=None, f_ba=None, vp=False, gate=True):
    """Intermediate image between a (alpha=0) and b (alpha=1): both endpoints are warped toward the
    intermediate geometry along DIS flow, then blended, so edges coincide instead of doubling.
    vp=True uses the variance-preserving blend for the final mix; gate=False uses the raw flow."""
    if f_ab is None or f_ba is None:
        f_ab, f_ba = flow_pair(a, b, gate=gate)
    ma = warp(a, alpha * f_ba)            # alpha=1 -> a(x + F_ba) ~= b(x)
    mb = warp(b, (1 - alpha) * f_ab)      # alpha=0 -> b(x + F_ab) ~= a(x)
    return vp_blend(ma, mb, alpha) if vp else _blend(ma, mb, alpha)


def transition(A, B, alpha, method):
    """method: 'linear' | 'vp' (variance-preserving, no warp) | 'flow_raw' (ungated DIS morph) |
    'flow' (gated DIS morph) | 'flow_vp' (gated DIS morph + variance-preserving blend)."""
    if method == "linear":
        return _blend(A, B, alpha)
    if method == "vp":
        return vp_blend(A, B, alpha)
    if method == "flow_raw":
        return flow_morph(A, B, alpha, gate=False)
    if method == "flow":
        return flow_morph(A, B, alpha)
    if method == "flow_vp":
        return flow_morph(A, B, alpha, vp=True)
    raise ValueError(method)


def transition_alpha(t, k, ease=True):
    """Blend weight of transition frame t (0..k-1): (t+1)/(k+1), smoothstep-eased. Neither end is a
    pure copy, so the wrap out[P-1] -> out[0] is a normal frame step."""
    a = (t + 1) / (k + 1)
    return float(smoothstep(a)) if ease else a


def loop_from_cut(frames, i, j, k, method="flow_vp", ease=True):
    """Period of length j - i. out[t] = frames[i+t] except the first k frames, which go from the
    natural continuation of frames[j-1] (= frames[j+t]) to frames[i+t]."""
    n = len(frames)
    if not (0 <= i < j and j + k <= n):
        raise ValueError("bad cut")
    out = [frames[i + t] for t in range(j - i)]
    for t in range(k):
        out[t] = transition(frames[j + t], frames[i + t], transition_alpha(t, k, ease), method)
    return out


# ----------------------------------------------------------------------------- entry points


def frames_for_duration(period_len, fps=24, duration_s=30.0):
    """A WHOLE number of periods closest to duration_s, so that a player that loops the file itself
    (VideoCore isLooping fallback) is seamless too."""
    reps = max(1, int(round(duration_s * fps / period_len)))
    return reps * period_len


def make_loop(frames, min_period=72, k=16, method="flow_vp", ease=True, D_width=64, prefer_long=0.0,
              return_info=False):
    """Production default for ONE free I2V clip (121 unwrapped frames):
      1. cut search on D_width x D_width/2 thumbnails, j - i >= min_period, cost = mean distance of the
         k+2 blended pairs;
      2. transition over k frames: both endpoints DIS-flow-warped toward each other (gated bidirectional
         flow, wrap-aware), variance-preserving blend, smoothstep alpha.
    ~2 s CPU per clip at 1280x640. Returns the period (len j - i); with return_info also the cut dict
    (i, j, k, period, cost, cost_rel, baseline_cost_rel)."""
    D = distance_matrix(frames, width=D_width)
    cut = find_loop(frames, min_period=min_period, k=k, D=D, prefer_long=prefer_long)
    loop = loop_from_cut(frames, cut["i"], cut["j"], k, method=method, ease=ease)
    if return_info:
        cut["baseline_cost_rel"] = baseline_cut_cost(frames, k, D)
        return loop, cut
    return loop


def repeat_to_duration(period, fps=24, duration_s=30.0):
    """Frame list for the stimulus file: a WHOLE number of periods closest to duration_s."""
    total = frames_for_duration(len(period), fps, duration_s)
    return [period[t % len(period)] for t in range(total)]


# ----------------------------------------------------------------------------- QC


def ghost_offset_px(A, B, alpha, method="flow_vp", width=512):
    """Residual misalignment (px at `width`) of STRUCTURE edges between the two layers that a
    transition frame mixes, weighted by how visible a double image is at this alpha (max at 0.5).
    linear/vp: layers are A and B themselves; flow*: the two warped layers. Edge mask = strong edges of
    a blurred thumbnail, so water/spark texture is mostly ignored. ~0-1 px = single image; > 4 px is a
    visible double image."""
    if method.startswith("flow"):
        f_ab, f_ba = flow_pair(A, B, gate=(method != "flow_raw"))
        la, lb = warp(A, alpha * f_ba), warp(B, (1 - alpha) * f_ab)
    else:
        la, lb = A, B
    h = width // 2
    g1 = cv2.cvtColor(cv2.resize(la, (width, h), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
    g2 = cv2.cvtColor(cv2.resize(lb, (width, h), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
    e = 0
    for g in (g1, g2):
        b = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 3.0)
        e = np.maximum(e, np.abs(cv2.Sobel(b, cv2.CV_32F, 1, 0)) + np.abs(cv2.Sobel(b, cv2.CV_32F, 0, 1)))
    mask = e >= np.quantile(e, 0.92)
    fl = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM).calc(g1, g2, None)
    off = float(np.median(np.linalg.norm(fl, axis=2)[mask]))
    return off * (1 - abs(2 * alpha - 1))
