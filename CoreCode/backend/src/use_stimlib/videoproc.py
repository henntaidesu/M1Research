"""视频线后处理管线（纯 CPU，numpy + OpenCV）：结构漂移质检 → 静态区锁定 → 最佳切点光流循环。

GPU 生成与换种子重试在 generator._render_video；这里只处理已去补边（postprocess.unwrap）的帧，
不碰 ComfyUI，可离线单测。顺序（2026-11-23 视频实验裁定）：

  1. qc(frames)           原始帧的结构漂移（stablib.structure_drift_qc，px @512 宽）。生成器按
                          vp["qc_drift_mean_max"]（默认 3 px）决定是否换种子重生成，最多 vp["qc_retries"] 次，
                          留 qc_mean 最小的一次。都不过也照样用最好的那次，只在 meta.video_qc.pass=false
                          并在 qc_note 前加 "auto: structure drift X px"（meta.qc 留给实验员逐对判定）。
  2. stablib.stabilise    门控 yaw（安全网）+ 自适应静态区锁定（参考帧 = 清理过的 frame0：frame0 里与时间中值
                          差得多的小斑块——海鸥、火星——换成中值，免得把一闪而过的东西冻在画面里）。
                          图片线静态图 = 锁定后的第 0 帧（build_loop 的第三个返回值）：静态区与视频每一帧
                          完全相同，动态区是同一次生成的真实第 0 帧。不用原始 frame0——它的小斑块在视频的
                          静态区里从不出现，两条线就不匹配了。
  3. looplib.make_loop    64x32 缩略图找切点（周期 >= 72 帧）+ k=16 帧光流对齐的保方差过渡。
                          片段太短或 loop_mode="crossfade" 时退回 postprocess.crossfade_loop(12)。
  4. 编码整数个周期（postprocess.encode_mp4(whole_periods=True)）。

锁定只修小幅残余漂移，近景甲板的大幅摇晃修不了——那由 1 的门槛标出、由场景提示词规则避免。
"""
from . import looplib, postprocess, stablib

PIPELINE = "wan22_i2v+unwrap+qc_gate+stabilise+best_cut_flow_vp+whole_periods"
VERSION = 2
LOOP_MODES = ("best_cut_flow_vp", "crossfade")
CROSSFADE_K = 12            # 兜底 crossfade_loop 的过渡帧数（= 旧管线）
GHOST_FLAG_PX = 4.0         # 过渡中点残余错位 > 4 px @512 宽：可见双影，记入 meta.video_loop.ghost_flag，
                            # 生成器另在 qc_note 前加 "auto: loop ghost"（审查 2026-11-26；不改 video_qc.pass）


def qc(frames: list, return_info: bool = False) -> tuple:
    """(qc_max, qc_mean)：原始帧结构漂移，px @512 宽。
    return_info=True 时多一项 {samples, measured, measured_frac, offset_absmax}（审查 2026-11-26：
    可信像素太少的采样帧不再记 0 px，measured_frac 低说明这段片段的漂移量不出来，见 generator.QC_MIN_MEASURED）。"""
    qmax, qmean, info = stablib.structure_drift_qc(frames, return_info=True)
    if return_info:
        return float(qmax), float(qmean), info
    return float(qmax), float(qmean)


def _r(x, nd=4):
    return None if x is None else round(float(x), nd)


def build_loop(frames: list, vp: dict) -> tuple:
    """原始帧 → (循环周期帧列表, {"video_stab": {...}, "video_loop": {...}}, 处理链第 0 帧)。

    第三项是锁定（及 yaw）之后的第 0 帧，图片线静态图由它放大得到；不锁定时就是原始第 0 帧。"""
    if vp.get("stabilise", True):
        st, si = stablib.stabilise(frames)
        si.pop("mask", None)
        stab = {"enabled": True, "locked_frac": _r(si.get("locked_frac")),
                "lock_lo": _r(si.get("lock_lo"), 5), "lock_hi": _r(si.get("lock_hi"), 5),
                "keep_lowfreq": bool(si.get("keep_lowfreq", False)), "illum_change": _r(si.get("illum_change")),
                "yaw_px_absmax": _r(si.get("yaw_px_absmax"), 3), "yaw_rejected": int(si.get("yaw_rejected", 0))}
    else:
        st, stab = list(frames), {"enabled": False}

    k, min_p = int(vp["loop_k"]), int(vp["loop_min_period"])
    mode = vp.get("loop_mode", "best_cut_flow_vp")
    if mode == "best_cut_flow_vp" and len(st) >= min_p + k + 2:
        ease = bool(vp.get("loop_ease", True))
        loop, cut = looplib.make_loop(st, min_period=min_p, k=k, method="flow_vp", ease=ease,
                                      D_width=int(vp.get("loop_d_width", 64)), prefer_long=0.0, return_info=True)
        i, j = int(cut["i"]), int(cut["j"])
        # 过渡中点（alpha≈0.5，双影最显眼）的两帧取较大者
        ghost = max(looplib.ghost_offset_px(st[j + t], st[i + t], looplib.transition_alpha(t, k, ease), "flow_vp")
                    for t in sorted({max(0, k // 2 - 1), k // 2}))
        lp = {"mode": "best_cut_flow_vp", "i": i, "j": j, "k": k, "ease": ease, "period_frames": len(loop),
              "cost_rel": _r(cut.get("cost_rel"), 3), "baseline_cost_rel": _r(cut.get("baseline_cost_rel"), 3),
              "ghost_px_mid": _r(ghost, 2), "ghost_flag": bool(ghost > GHOST_FLAG_PX)}
    else:
        loop = postprocess.crossfade_loop(st, CROSSFADE_K)
        kc = min(CROSSFADE_K, len(st) // 3)
        lp = {"mode": "crossfade", "k": kc, "period_frames": len(loop),
              "reason": "loop_mode" if mode == "crossfade" else f"clip too short ({len(st)} < {min_p + k + 2})"}
        # 审查 2026-11-26：兜底的 crossfade 以前不量双影（ghost_flag 缺省 = 永远不报），而它正是已知会出双影的那种过渡。
        # 过渡第 t 帧 = (1-t/kc)·st[n-kc+t] + (t/kc)·st[t]，取 alpha≈0.5 的中点
        if kc >= 2:
            n, t = len(st), kc // 2
            ghost = looplib.ghost_offset_px(st[n - kc + t], st[t], t / kc, "linear")
            lp.update(ghost_px_mid=_r(ghost, 2), ghost_flag=bool(ghost > GHOST_FLAG_PX))
    return loop, {"video_stab": stab, "video_loop": lp}, st[0]
