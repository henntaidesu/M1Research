#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""模拟受试者数据集：按 v3 会话结构写出与真机会话逐列一致的 Capture 目录（用于测试，不是真人数据）。

用途：没有真机数据时，测试 qc_sessions / analyze_yield / prepare_trial_dataset / train_trial 整条正式链路，
以及时序模型、微表情检测（sim_episodes.csv 给出每段表情的真值起止）。

输出（默认 DataSet/MyDataSet/SimCapture；**不要写进 Capture/**：后端按 Capture/ 算 cb_index 与 subject_reuse）：
  <out>/<subject>/<session>/  meta.json(.bak) fea.csv events.csv stimulus.csv selfreport.csv posed.csv manifest.json
                              sim_truth.json   每个试次的真值（实际感受到的情绪、强度、表达量、自评、各段表情）
                              sim_episodes.csv 逐段表情真值（一行一段：起点 / 顶点开始 / 顶点结束 / 终点 / 峰值）
  <out>/<subject>/questionnaires.json   前后测 PANAS / SSQ 与后测 IPQ（逐题，计分与 use_stimlib/questionnaires 相同）
  <out>/sim_summary.json                各受试者参数、时长、标签分布
meta.json 带 "simulated": true 与 "simulation"（生成参数）；subject_info.notes 写明是模拟数据。

会话结构 = 当前 Stimulus/protocol.json（视频线、平衡顺序 cb_index、指导语、静息、练习、休息 + 休息后静息、
结束静息、末尾表情课题 2 轮 × 7 类、结尾刺激），另给每个场景加第 2 张候选全景（同场景在刺激库里的另一对，
--exemplars 1 关掉），正式试次 20 → 40，整场约 60 分钟。事件 / 阶段 / 列格式与 use_stimlib/playback.py 一致。

FEA 生成模型（每名受试者一组参数，见 ARCHETYPES）：
  1. 感受：场景 → 情绪先验（SCENE_EMO）× 受试者倾向 → 实际感受到的情绪 felt 与强度 I（场景效力 × 反应性 ×
     对数正态波动 × 会话内习惯化；重看的试次 × 0.7）；可带一个次要情绪（如烟花 = 高兴 + 惊讶）。
  2. 表达：A = I × 表达性 × 展示规则（负性情绪被压低）。A 小的试次几乎没有可见表情（自发表情本来就弱）。
  3. 时间曲线：每次表情是一段「起始 → 顶点 → 消退」：起始用升余弦，顶点带微颤（平滑噪声）与线性趋势，
     消退按指数回落（自发表情消退慢于起始）。各情绪的潜伏期 / 起始 / 顶点 / 消退时长与次数不同（DYN）：
     惊讶起得最快（0.1–0.3 s）、持续最短；悲伤起得慢（1.5–5 s）、顶点可持续十几秒、后面几段反而更强；
     高兴 1–5 段，常有二次加强；惊讶 / 恐惧在有突发事件的视频（烟花、闪电、海豚跃出……）里锁定到事件后
     0.18–0.55 s，并按 habit 逐次习惯化（第一次闪电最强）。
  4. 组成：每种情绪按 FACS 动作单元组成（PROTO），组件按强度概率出现（强笑才带 AU6 / Duchenne），
     各组件有相对滞后与 ±30% 幅度抖动；左右不对称；抑制型组件（惊讶时皱眉肌放松）按比例压低静息张力。
  5. 静息与干扰：受试者静息张力（皱眉 / 眯眼等）+ 慢漂移（OU）+ 疲劳趋势 + 摘戴头显后的基线跳变；
     评分时的「专注」皱眉、亮场景眯眼；眨眼（按阶段的速率、刺激后眨眼、疲劳后变多、困倦的长闭眼）；
     吞咽、舔唇、打哈欠；注视 / 头动（360° 场景里环顾、看身后，眼动主序列扫视、VOR）驱动 Eyes_Look_* 与眼睑。
  6. 传感器：面部追踪 36 Hz（偶尔丢帧）、显示帧 ~90 Hz（行重复约 60%，与真机一致）、肌肉低通、通道串扰、
     与幅度成比例的噪声、软饱和、死区（小值读成 0）、4 位小数；时钟偏移与按批的估计误差。
  7. 表演校准：hold 开始前后 −0.25…+0.45 s 起表情，0.25–0.6 s 达到平台，保持到 hold 结束后回落；
     幅度 = 表演能力 × 原型；不会做恐惧的人做成「惊讶 + 一点咧嘴」（pose_fear_mix）。
  8. 意外（每人一种，--no-incidents 关掉）：sim01 刺激中按 Meta 键失焦 → interrupted → 重排 attempt 2，
     看海豚笑出声（op_note laugh）；sim02 头显下滑导致追踪断续 → 覆盖率不足 bad → 重排，休息后咳嗽；
     sim03 刺激中说话（op_note talk）、后半程困倦。每次休息记 FMS（op_note fms）。

用法：
  python DataSet/MyDataSet/simulate_sessions.py                      # 3 名，各约 60 分钟
  python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/SimCapture
  python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/SimCapture --out CoreCode/backend/Eval/yield_sim.json
  python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/SimCapture --out DataSet/MyDataSet/trial_dataset_sim
  python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset_sim --task label7 --loso
"""
import argparse
import csv
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
import random
import shutil
import sys
import time
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import capture_io as cio  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HERE))
STIM_DIR = os.path.join(HERE, "Stimulus")
BACKEND_STIMLIB = os.path.join(ROOT, "CoreCode", "backend", "src", "use_stimlib")
INSTR_DIR = os.path.join(BACKEND_STIMLIB, "instruments")

SIM_VERSION = "1.0"
JST = dt.timezone(dt.timedelta(hours=9))
NAMES = list(cio.OVR_FACE_EXPRESSIONS)
IDX = {n: i for i, n in enumerate(NAMES)}
D = len(NAMES)
CONDS = ["HVHA", "HVLA", "LVHA", "LVLA", "NEU"]
POSED_ORDER = ["neutral", "happy", "surprise", "sad", "angry", "fear", "disgust"]   # = protocol.POSED_ORDER
SIDE_CLASSES = ("practice", "closing")
SENSOR_DT = 1000.0 / 36.0          # Quest Pro 面部追踪帧间隔（pilot 实测 sdk_ms 步长 27.78 ms）
DISPLAY_HZ = 90.0

# 与 use_stimlib/playback.py 相同的表头
FEA_HEADER = (["timestamp_ms"] + [f"f{i}" for i in range(D)] + ["headset_ms", "source", "conf_lower", "conf_upper"]
              + list(cio.FEA_EXTRA_COLS))
EVENTS_HEADER = ["ts_ms", "trial", "phase", "event", "stimulus_id", "scene_id", "line", "condition", "detail",
                 "src", "headset_ms"]
STIMULUS_HEADER = ["onset_ms", "image_id", "target_emotion", "offset_ms", "dwell_ms", "scene_id", "trial", "line",
                   "attempt", "fea_cov", "quality", "onset_src", "kind", "trial_class",
                   "exposed", "interrupted", "paused_ms", "sha", "condition"]
SELFREPORT_HEADER = ["timestamp_ms", "image_id", "label7", "valence", "arousal", "scene_id", "trial", "rating_ms",
                     "intensity", "attempt", "rating_mode", "rating_src"]
POSED_HEADER = ["onset_ms", "offset_ms", "emotion", "rep", "fea_cov", "interrupted", "paused_ms"]
EPISODE_HEADER = ["subject", "session", "trial", "phase", "kind", "emotion", "t_on_ms", "apex_start_ms",
                  "apex_end_ms", "t_off_ms", "peak", "n_components", "laugh", "stimulus_id", "condition"]


# ── 通道 ────────────────────────────────────────────────────────────
_GROUPS = {"Lip_Funneler": ["Lip_Funneler_LB", "Lip_Funneler_LT", "Lip_Funneler_RB", "Lip_Funneler_RT"],
           "Lip_Suck": ["Lip_Suck_LB", "Lip_Suck_LT", "Lip_Suck_RB", "Lip_Suck_RT"]}


def _chans(key):
    if key in _GROUPS:
        return _GROUPS[key]
    if key.endswith("*"):
        return [key[:-1] + "_L", key[:-1] + "_R"]
    if key not in IDX:
        raise KeyError(key)
    return [key]


def vec(d):
    v = np.zeros(D)
    for k, w in d.items():
        for c in _chans(k):
            v[IDX[c]] += w
    return v


def ids(*keys):
    return [IDX[c] for k in keys for c in _chans(k)]


SIDE = np.array([1 if n.endswith(("_L", "_LB", "_LT")) else -1 if n.endswith(("_R", "_RB", "_RT")) else 0
                 for n in NAMES])
LOOK = {(d_, e): IDX[f"Eyes_Look_{d_}_{e}"] for d_ in ("Left", "Right", "Up", "Down") for e in ("L", "R")}
LOOK_IDX = sorted(LOOK.values())
EC = ids("Eyes_Closed*")
ULR = ids("Upper_Lid_Raiser*")
LT = ids("Lid_Tightener*")
BL = ids("Brow_Lowerer*")
LP = ids("Lip_Pressor*")
JAW = ids("Jaw_Drop")


def _tau_ms(n):
    """肌肉 / 追踪器的一阶低通时间常数。"""
    if n.startswith(("Eyes_Closed", "Upper_Lid", "Lid_Tightener")):
        return 30.0
    if "Brow" in n:
        return 70.0
    if n.startswith(("Cheek_Raiser", "Nose", "Dimpler")):
        return 110.0
    if n.startswith("Tongue"):
        return 40.0
    return 60.0


def _noise_sd(n):
    if n.startswith(("Eyes_Closed", "Lid_Tightener", "Upper_Lid")):
        return 0.030
    if "Brow" in n:
        return 0.026
    if n.startswith("Tongue"):
        return 0.004
    if n.startswith(("Cheek_Puff", "Cheek_Suck", "Jaw_Sideways", "Mouth_", "Lip_Suck", "Jaw_Thrust")):
        return 0.008
    return 0.018


TAU = np.array([_tau_ms(n) for n in NAMES])
NOISE_SD = np.array([_noise_sd(n) for n in NAMES])
DEADZONE = np.array([0.03 if n.startswith("Tongue") else 0.02 if n.startswith(("Cheek_Puff", "Cheek_Suck", "Lip_Suck"))
                     else 0.010 for n in NAMES])
EYE_REGION = np.array([n.startswith(("Eyes_", "Lid_", "Upper_Lid", "Brow", "Inner_Brow", "Outer_Brow")) for n in NAMES])
MOUTH_REGION = np.array([n.startswith(("Lip", "Mouth", "Chin", "Jaw", "Lower_Lip", "Upper_Lip", "Dimpler",
                                       "Cheek_Puff", "Cheek_Suck", "Tongue")) for n in NAMES])


def _crosstalk():
    """追踪器的通道串扰（只从正激活传出）：相关 AU 互相带动，左右轻度渗漏。"""
    X = np.zeros((D, D))

    def add(src, dst, w):
        for s_, d_ in zip(_chans(src), _chans(dst)):
            X[IDX[s_], IDX[d_]] += w

    add("Lip_Corner_Puller*", "Upper_Lip_Raiser*", 0.18)
    add("Lip_Corner_Puller*", "Cheek_Raiser*", 0.12)
    add("Brow_Lowerer*", "Lid_Tightener*", 0.12)
    add("Nose_Wrinkler*", "Upper_Lip_Raiser*", 0.25)
    add("Nose_Wrinkler*", "Brow_Lowerer*", 0.10)
    add("Lip_Stretcher*", "Dimpler*", 0.15)
    add("Inner_Brow_Raiser*", "Outer_Brow_Raiser*", 0.15)
    add("Outer_Brow_Raiser*", "Inner_Brow_Raiser*", 0.20)
    for i in range(D):
        j = {"_L": "_R", "_R": "_L"}.get(NAMES[i][-2:])
        if j and NAMES[i][:-2] + j in IDX and not NAMES[i].startswith("Eyes_Look"):
            X[i, IDX[NAMES[i][:-2] + j]] += 0.08
    for c in JAW:
        for d_ in ids("Lower_Lip_Depressor*"):
            X[c, d_] += 0.12
    return X


XTALK = _crosstalk()

# ── 表情原型（FACS 动作单元 → OVR blendshape）────────────────────────────
# (组件, 权重, 相对滞后 s, 出现概率)；第一个组件（核心 AU）总在；负权重 = 按比例压低静息张力
PROTO = {
    "happy": [
        ("AU12", {"Lip_Corner_Puller*": 1.0, "Dimpler*": 0.22, "Upper_Lip_Raiser*": 0.18}, 0.00, 1.00),
        ("AU6", {"Cheek_Raiser*": 0.62, "Lid_Tightener*": 0.28, "Eyes_Closed*": 0.10}, 0.15, 0.55),
        ("AU25", {"Jaw_Drop": 0.10, "Lower_Lip_Depressor*": 0.08}, 0.10, 0.40),
        ("AU4-", {"Brow_Lowerer*": -0.45}, 0.05, 0.60),
    ],
    "surprise": [
        ("AU1+2", {"Inner_Brow_Raiser*": 0.85, "Outer_Brow_Raiser*": 0.80, "Brow_Lowerer*": -0.80}, 0.00, 1.00),
        ("AU5", {"Upper_Lid_Raiser*": 0.65, "Lid_Tightener*": -0.60, "Eyes_Closed*": -0.50}, 0.00, 0.80),
        ("AU26", {"Jaw_Drop": 0.45, "Lower_Lip_Depressor*": 0.10, "Lip_Funneler": 0.06}, 0.05, 0.60),
    ],
    "fear": [
        ("AU1+2+4", {"Inner_Brow_Raiser*": 0.75, "Outer_Brow_Raiser*": 0.45, "Brow_Lowerer*": 0.40}, 0.00, 1.00),
        ("AU5+7", {"Upper_Lid_Raiser*": 0.60, "Lid_Tightener*": 0.15}, 0.00, 0.80),
        ("AU20", {"Lip_Stretcher*": 0.55, "Lower_Lip_Depressor*": 0.15}, 0.10, 0.65),
        ("AU26", {"Jaw_Drop": 0.20}, 0.10, 0.40),
    ],
    "sad": [
        ("AU1+4", {"Inner_Brow_Raiser*": 0.65, "Brow_Lowerer*": 0.35, "Upper_Lid_Raiser*": -0.30}, 0.00, 1.00),
        ("AU15", {"Lip_Corner_Depressor*": 0.55, "Lower_Lip_Depressor*": 0.10}, 0.60, 0.75),
        ("AU17", {"Chin_Raiser_B": 0.35, "Chin_Raiser_T": 0.25, "Lip_Pressor*": 0.10}, 0.90, 0.50),
        ("AU43", {"Eyes_Closed*": 0.12}, 0.30, 0.60),
    ],
    "angry": [
        ("AU4+7", {"Brow_Lowerer*": 0.85, "Lid_Tightener*": 0.55}, 0.00, 1.00),
        ("AU5", {"Upper_Lid_Raiser*": 0.25}, 0.00, 0.40),
        ("AU23+24", {"Lip_Tightener*": 0.50, "Lip_Pressor*": 0.55, "Lips_Toward": 0.12}, 0.20, 0.70),
        ("AU17", {"Chin_Raiser_B": 0.30, "Nose_Wrinkler*": 0.10}, 0.30, 0.50),
    ],
    "disgust": [
        ("AU9", {"Nose_Wrinkler*": 0.80, "Cheek_Raiser*": 0.28, "Lid_Tightener*": 0.30, "Brow_Lowerer*": 0.38},
         0.00, 1.00),
        ("AU10", {"Upper_Lip_Raiser*": 0.70, "Mouth_Left": 0.06}, 0.05, 0.85),
        ("AU15+17", {"Lip_Corner_Depressor*": 0.25, "Chin_Raiser_B": 0.30, "Lower_Lip_Depressor*": 0.15}, 0.20, 0.50),
    ],
}
ORIENT = [("AU1+2", {"Inner_Brow_Raiser*": 0.6, "Outer_Brow_Raiser*": 0.5, "Upper_Lid_Raiser*": 0.3}, 0.0, 1.0)]
LAUGH = {"Jaw_Drop": 0.42, "Lower_Lip_Depressor*": 0.20, "Eyes_Closed*": 0.30, "Cheek_Raiser*": 0.22,
         "Lip_Corner_Puller*": 0.12, "Upper_Lip_Raiser*": 0.08}
MOTOR = {   # 非情绪动作
    "swallow": {"Lip_Pressor*": 0.30, "Chin_Raiser_B": 0.25, "Chin_Raiser_T": 0.15, "Lips_Toward": 0.12, "Jaw_Thrust": 0.06},
    "lick": {"Tongue_Out": 0.45, "Tongue_Tip_Interdental": 0.30, "Jaw_Drop": 0.12, "Lip_Funneler": 0.05},
    "yawn": {"Jaw_Drop": 0.85, "Eyes_Closed*": 0.55, "Inner_Brow_Raiser*": 0.30, "Outer_Brow_Raiser*": 0.25,
             "Lip_Stretcher*": 0.25, "Nose_Wrinkler*": 0.12, "Lip_Funneler": 0.10},
    "cough": {"Jaw_Drop": 0.55, "Eyes_Closed*": 0.65, "Brow_Lowerer*": 0.40, "Lid_Tightener*": 0.45,
              "Cheek_Raiser*": 0.30, "Nose_Wrinkler*": 0.25, "Lip_Stretcher*": 0.20},
}
SYLLABLE = {
    "open": {"Jaw_Drop": 1.0, "Lower_Lip_Depressor*": 0.35, "Lips_Toward": 0.10},
    "round": {"Jaw_Drop": 0.40, "Lip_Funneler": 0.80, "Lip_Pucker*": 0.50, "Lips_Toward": 0.40},
    "spread": {"Jaw_Drop": 0.50, "Lip_Stretcher*": 0.50, "Lip_Corner_Puller*": 0.15},
    "close": {"Lip_Pressor*": 0.70, "Lip_Suck": 0.15, "Chin_Raiser_T": 0.20},
}
TONGUE = {"Tongue_Tip_Alveolar": 1.0, "Tongue_Front_Dorsal_Palate": 0.40}

# 各情绪的时间动力学（秒；lat = 刺激开始到第一次表情的潜伏期，n = 30 s 内的平均段数（随强度增加），
# refr = 两段之间的最短间隔，habit = 每段相对前一段的衰减（负 = 越来越强），trem = 顶点微颤幅度）
DYN = {
    "happy": {"lat": (0.8, 6.0), "rise": (0.35, 1.2), "apex": (1.0, 5.0), "decay": (0.9, 3.0),
              "n": 2.0, "max": 5, "refr": 2.0, "habit": 0.12, "trem": 0.07},
    "surprise": {"lat": (0.25, 1.5), "rise": (0.10, 0.30), "apex": (0.3, 1.2), "decay": (0.4, 1.4),
                 "n": 1.4, "max": 4, "refr": 3.0, "habit": 0.40, "trem": 0.05},
    "fear": {"lat": (0.4, 4.0), "rise": (0.18, 0.50), "apex": (0.6, 2.5), "decay": (0.8, 2.2),
             "n": 1.6, "max": 4, "refr": 3.0, "habit": 0.25, "trem": 0.08},
    "disgust": {"lat": (0.8, 6.0), "rise": (0.20, 0.60), "apex": (0.4, 1.8), "decay": (0.5, 1.6),
                "n": 1.6, "max": 4, "refr": 2.5, "habit": 0.20, "trem": 0.06},
    "sad": {"lat": (2.0, 10.0), "rise": (1.5, 5.0), "apex": (4.0, 14.0), "decay": (2.5, 7.0),
            "n": 1.1, "max": 2, "refr": 4.0, "habit": -0.15, "trem": 0.05},
    "angry": {"lat": (1.0, 6.0), "rise": (0.5, 1.5), "apex": (1.5, 5.0), "decay": (1.0, 3.0),
              "n": 1.4, "max": 3, "refr": 3.0, "habit": 0.10, "trem": 0.06},
}
LOCKED = ("surprise", "fear")       # 有突发事件的视频里锁定到事件

# ── 场景 → 情绪先验 / 效力 ────────────────────────────────────────────
SCENE_EMO = {
    "S01": {"happy": .45, "neutral": .50, "surprise": .05},                      # 黄昏海滩
    "S02": {"happy": .55, "surprise": .35, "neutral": .10},                      # 港口烟花
    "S03": {"neutral": .82, "angry": .08, "sad": .05, "happy": .05},             # 办公室（加班的烦躁）
    "S04": {"sad": .60, "neutral": .25, "fear": .10, "disgust": .05},            # 雨中墓园
    "S05": {"fear": .55, "surprise": .30, "neutral": .15},                       # 雷暴海面
    "S06": {"happy": .40, "neutral": .60},                                       # 庭园锦鲤
    "S07": {"happy": .55, "surprise": .25, "neutral": .20},                      # 山顶日出
    "S08": {"neutral": .95, "happy": .05},                                       # 图书馆
    "S09": {"sad": .40, "neutral": .25, "fear": .15, "disgust": .15, "angry": .05},   # 废弃游乐场（脏乱）
    "S10": {"fear": .50, "disgust": .30, "surprise": .10, "neutral": .10},       # 废弃医院走廊
    "S11": {"happy": .50, "surprise": .40, "neutral": .10},                      # 极光雪原
    "S12": {"happy": .70, "surprise": .20, "neutral": .10},                      # 海豚
    "S13": {"happy": .50, "neutral": .50},                                       # 春日草甸
    "S14": {"happy": .45, "neutral": .55},                                       # 雪后木屋
    "S15": {"fear": .40, "angry": .25, "sad": .15, "surprise": .10, "neutral": .10},   # 森林大火（「谁放的火」）
    "S16": {"fear": .60, "surprise": .30, "neutral": .10},                       # 龙卷风
    "S17": {"sad": .45, "neutral": .25, "fear": .10, "disgust": .20},            # 空病房（消毒水 / 污渍）
    "S18": {"sad": .40, "neutral": .45, "fear": .10, "angry": .05},              # 冬日荒原
    "S19": {"neutral": .80, "angry": .08, "disgust": .07, "sad": .05},           # 停车场（违停 / 垃圾）
    "S20": {"neutral": .85, "happy": .15},                                       # 住宅街道
    "S21": {"neutral": .90, "happy": .10},                                       # 练习：车站
    "S22": {"happy": .55, "neutral": .45},                                       # 结尾：高山湖
}
COND_EMO = {"HVHA": {"happy": .6, "surprise": .3, "neutral": .1}, "HVLA": {"happy": .45, "neutral": .55},
            "LVHA": {"fear": .55, "surprise": .2, "disgust": .1, "neutral": .15},
            "LVLA": {"sad": .55, "neutral": .35, "fear": .1}, "NEU": {"neutral": .9, "happy": .05, "sad": .05}}
COND_STRENGTH = {"HVHA": 0.75, "HVLA": 0.50, "LVHA": 0.70, "LVLA": 0.55, "NEU": 0.15}
SALIENT = {"S02", "S05", "S10", "S12", "S15", "S16"}      # 视频里有突发事件（烟花 / 闪电 / 闪灯 / 跃出 / 火焰 / 碎片）
SKY = {"S02", "S07", "S11"}                               # 主要看天空的场景（抬头）

COND_VA = {"HVHA": (0.75, 0.70), "HVLA": (0.65, -0.45), "LVHA": (-0.70, 0.70), "LVLA": (-0.60, -0.40),
           "NEU": (0.0, -0.55)}
EMO_VA = {"happy": (0.80, 0.35), "surprise": (0.35, 0.80), "fear": (-0.65, 0.75), "angry": (-0.60, 0.65),
          "disgust": (-0.65, 0.35), "sad": (-0.70, -0.35), "neutral": (0.0, -0.50)}
CONFUSE = {"fear": [("surprise", .12)], "surprise": [("happy", .10), ("fear", .05)],
           "disgust": [("angry", .08), ("fear", .05)], "angry": [("disgust", .15)], "happy": [("surprise", .05)],
           "sad": [("fear", .04)]}

# 受试者静息张力（Quest Pro pilot 静息段实测：皱眉 / 眯眼约 0.2，其余多为 0）
BASE_RANGES = {"Brow_Lowerer*": (0.10, 0.26), "Lid_Tightener*": (0.12, 0.26), "Cheek_Raiser*": (0.03, 0.08),
               "Upper_Lip_Raiser*": (0.03, 0.07), "Lips_Toward": (0.015, 0.04), "Jaw_Drop": (0.01, 0.03),
               "Inner_Brow_Raiser*": (0.008, 0.03), "Chin_Raiser_T": (0.005, 0.02),
               "Lip_Corner_Depressor*": (0.004, 0.015), "Eyes_Closed*": (0.03, 0.10), "Lip_Pressor*": (0.0, 0.02),
               "Dimpler*": (0.0, 0.015)}

# 受试者原型：表达性、展示规则（各情绪的表达折扣）、评分习惯、表演能力、眨眼、注视探索、问卷水平……
ARCHETYPES = [
    {"tag": "expressive", "gender": "female", "age": 23, "handedness": "right", "glasses": "none",
     "eye_makeup": True, "facial_hair": False, "vr_experience": 2, "headset_fit": 4, "ipd_mm": 61.0,
     "expressivity": 1.15, "reactivity": 1.05, "neutral_bias": 0.0, "emo_tilt": {"surprise": 1.3},
     "display": {"happy": 1.0, "surprise": 1.0, "fear": 0.85, "sad": 0.65, "angry": 0.55, "disgust": 0.9},
     "laugh_p": 0.35, "asym": 0.90, "eye_noise": 1.15, "mouth_gain": 1.0, "blink": 1.0, "rating_med_s": 11.0,
     "va_gain": 1.10, "va_bias": (0.0, 0.3), "int_gain": 1.05, "conc": 0.8, "light_sens": 1.0,
     "pose": {"happy": 0.95, "surprise": 0.90, "sad": 0.70, "angry": 0.70, "fear": 0.75, "disgust": 0.85},
     "pose_fear_mix": 0.2, "explore": 1.2, "instr_s": 70.0, "drowsy": 0.0, "gaze_conf": 0.718,
     "panas_pa": 3.5, "panas_na": 1.4, "ssq_post": 0.25, "ipq": 4.6, "fms": [0, 1, 1, 1, 1],
     "incidents": ["unfocus", "laugh"]},
    {"tag": "moderate", "gender": "male", "age": 31, "handedness": "right", "glasses": "glasses",
     "eye_makeup": False, "facial_hair": True, "vr_experience": 1, "headset_fit": 3, "ipd_mm": 65.5,
     "expressivity": 0.80, "reactivity": 0.95, "neutral_bias": 0.06, "emo_tilt": {"disgust": 1.4},
     "display": {"happy": 0.9, "surprise": 0.85, "fear": 0.7, "sad": 0.6, "angry": 0.5, "disgust": 0.8},
     "laugh_p": 0.10, "asym": 1.08, "eye_noise": 1.5, "mouth_gain": 0.85, "blink": 1.3, "rating_med_s": 12.5,
     "va_gain": 0.95, "va_bias": (-0.2, 0.0), "int_gain": 0.95, "conc": 1.2, "light_sens": 1.4,
     "pose": {"happy": 0.85, "surprise": 0.80, "sad": 0.60, "angry": 0.65, "fear": 0.55, "disgust": 0.70},
     "pose_fear_mix": 0.35, "explore": 1.0, "instr_s": 95.0, "drowsy": 0.3, "gaze_conf": 0.642,
     "panas_pa": 3.0, "panas_na": 1.6, "ssq_post": 0.55, "ipq": 3.9, "fms": [0, 1, 2, 2, 2],
     "incidents": ["dropout", "cough"]},
    {"tag": "reserved", "gender": "female", "age": 27, "handedness": "left", "glasses": "contacts",
     "eye_makeup": False, "facial_hair": False, "vr_experience": 0, "headset_fit": 4, "ipd_mm": 60.0,
     "expressivity": 0.50, "reactivity": 0.85, "neutral_bias": 0.18, "emo_tilt": {"sad": 1.2},
     "display": {"happy": 0.8, "surprise": 0.75, "fear": 0.5, "sad": 0.45, "angry": 0.35, "disgust": 0.55},
     "laugh_p": 0.0, "asym": 0.95, "eye_noise": 1.0, "mouth_gain": 1.0, "blink": 0.8, "rating_med_s": 15.0,
     "va_gain": 0.75, "va_bias": (0.2, -0.4), "int_gain": 0.85, "conc": 0.6, "light_sens": 0.8,
     "pose": {"happy": 0.70, "surprise": 0.65, "sad": 0.45, "angry": 0.40, "fear": 0.35, "disgust": 0.50},
     "pose_fear_mix": 0.6, "explore": 0.7, "instr_s": 120.0, "drowsy": 1.0, "gaze_conf": 0.718,
     "panas_pa": 2.7, "panas_na": 1.3, "ssq_post": 0.9, "ipq": 3.3, "fms": [1, 2, 3, 4, 4],
     "incidents": ["talk"]},
]
START_TIMES = ["2026-11-25 10:05:12", "2026-11-25 14:32:47", "2026-11-26 09:48:03"]   # JST


# ── 小工具 ────────────────────────────────────────────────────────────
def lu(rng, lo, hi):
    """对数均匀分布。"""
    return float(math.exp(rng.uniform(math.log(lo), math.log(hi))))


def hash01(*parts):
    h = hashlib.md5(":".join(map(str, parts)).encode("utf-8")).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def fmt_dur(x):
    return f"{float(x)}"


def choose(rng, d):
    keys = [k for k in d if d[k] > 0]
    w = np.array([d[k] for k in keys], float)
    return keys[int(rng.choice(len(keys), p=w / w.sum()))] if keys else "neutral"


def read_json(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(p, obj):
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=1))


def write_csv(p, header, rows):
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def load_safe_io():
    """后端 safe_io（只用 file_digest 写 manifest.json，与后端同一算法）；读不到时返回 None。"""
    p = os.path.join(BACKEND_STIMLIB, "safe_io.py")
    try:
        spec = importlib.util.spec_from_file_location("m1_safe_io", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:      # noqa: BLE001
        return None


# ── 刺激 ──────────────────────────────────────────────────────────────
def load_stimuli(stim_dir, exemplars):
    proto = read_json(os.path.join(stim_dir, "protocol.json"), {}) or {}
    scenes = {s["id"]: s for s in (read_json(os.path.join(stim_dir, "scenes.json"), []) or [])}
    if not proto.get("scene_ids") or not scenes:
        raise SystemExit(f"读不到 {stim_dir}/protocol.json 或 scenes.json")
    lib = os.path.join(stim_dir, "lib")

    def pair_meta(pid):
        return read_json(os.path.join(lib, pid, "meta.json"), {}) or {}

    def spec(pid, scene_id, role, tclass, exemplar, ref=None):
        sc = scenes.get(scene_id, {})
        m = pair_meta(pid)
        sha = str((m.get("sha") or {}).get("video") or "")
        feats = ((m.get("features") or {}).get("video")) or {}
        vi = m.get("video_info") or {}
        ref = ref or {}
        lum = feats.get("luminance")
        if lum is None:
            lum = float(np.clip((ref.get("luminance") or 0.35) + (hash01(pid, "lum") - 0.5) * 0.08, 0.02, 0.95))
        period = (vi.get("period_frames") / vi.get("fps")) if vi.get("period_frames") and vi.get("fps") else None
        cond = sc.get("condition") or m.get("condition") or "NEU"
        strength = COND_STRENGTH.get(cond, 0.3) * (0.85 + 0.3 * hash01(scene_id, "strength"))
        if exemplar > 1:
            strength *= 0.8 + 0.2 * hash01(pid, "ex")
        return {"id": f"{pid}:video", "pair_id": pid, "scene_id": scene_id, "scene_name": sc.get("name", ""),
                "condition": cond, "line": "video", "kind": "skybox_video", "trial_class": tclass, "role": role,
                "sha": sha or hashlib.md5(f"{pid}:video:sim".encode()).hexdigest(),
                "sha_simulated": not sha, "luminance": float(lum),
                "period_s": period or ref.get("period_s") or (3.2 + 2.0 * hash01(pid, "period")),
                "video_dur_s": float(vi.get("duration_s") or ref.get("video_dur_s") or 28.0 + 4 * hash01(pid, "d")),
                "strength": float(strength), "exemplar": exemplar}

    main = []
    for e in range(1, exemplars + 1):
        for sid in proto["scene_ids"]:
            sel = scenes[sid].get("selected_pair")
            if not sel:
                continue
            ref = spec(sel, sid, "main", "immersive", 1)
            if e == 1:
                main.append(ref)
                continue
            cands = sorted(d for d in os.listdir(lib) if d.startswith(sid + "_") and d != sel
                           and os.path.isfile(os.path.join(lib, d, "meta.json")))
            if cands:
                main.append(spec(cands[(e - 2) % len(cands)], sid, "main", "immersive", e, ref))

    def side(ids_, role):
        out = []
        for x in ids_ or []:
            pid = x.split(":")[0]
            m = pair_meta(pid)
            out.append(spec(pid, m.get("scene_id") or pid.split("_")[0], role, role, 1))
        return out

    return proto, scenes, main, side(proto.get("practice_ids"), "practice"), side(proto.get("closing_ids"), "closing")


def balanced_order(main, cb_index, n_blocks, rnd):
    """spec A3：各条件的刺激按 ((j + cb + ci) mod k) * B // k 分块，块内打乱（同条件连续 ≤ 2，首尾不是 LV*）。"""
    blocks = [[] for _ in range(n_blocks)]
    for ci, c in enumerate(CONDS):
        lst = [s for s in main if s["condition"] == c]
        k = len(lst)
        for j, s in enumerate(lst):
            blocks[((j + cb_index + ci) % k) * n_blocks // k].append(s)

    def viol(seq):
        v = 0
        for i in range(2, len(seq)):
            if seq[i]["condition"] == seq[i - 1]["condition"] == seq[i - 2]["condition"]:
                v += 1
        v += seq[0]["condition"].startswith("LV") + seq[-1]["condition"].startswith("LV")
        return v

    best, best_v = None, 1 << 30
    for _ in range(2000):
        seq = []
        for b in blocks:
            bb = b[:]
            rnd.shuffle(bb)
            seq += bb
        v = viol(seq)
        if v < best_v:
            best, best_v = seq, v
        if v == 0:
            break
    return best


def posed_cues(reps, seed):
    """= protocol.posed_cues：第 1 轮固定顺序，之后各轮按种子打乱。"""
    rnd = random.Random(seed ^ 0x5EED)
    cues = []
    for r in range(int(reps)):
        order = list(POSED_ORDER)
        if r > 0:
            rnd.shuffle(order)
        cues += [{"rep": r + 1, "emotion": e} for e in order]
    return cues


# ── 受试者 ────────────────────────────────────────────────────────────
def make_profile(i, rng):
    p = json.loads(json.dumps(ARCHETYPES[i % len(ARCHETYPES)]))      # 深拷贝
    p["va_bias"] = tuple(p["va_bias"])
    if i >= len(ARCHETYPES):                                         # 第 4 名起：同原型加抖动
        for k in ("expressivity", "reactivity", "blink", "rating_med_s", "va_gain", "explore", "instr_s"):
            p[k] = float(p[k] * (1 + rng.normal(0, 0.12)))
        p["age"] = int(np.clip(p["age"] + rng.integers(-4, 6), 18, 60))
        p["incidents"] = []
    base = np.zeros(D)
    for k, (lo, hi) in BASE_RANGES.items():
        cs = _chans(k)
        m = rng.uniform(lo, hi)
        for c in cs:
            base[IDX[c]] = m * (rng.uniform(0.75, 1.25) if len(cs) > 1 else 1.0)
    p["base"] = base
    gain = np.ones(D)
    gain[MOUTH_REGION] *= p["mouth_gain"]
    p["chan_gain"] = gain
    nm = np.ones(D)
    nm[EYE_REGION] *= p["eye_noise"]
    nm[MOUTH_REGION] *= 1.0 / math.sqrt(p["mouth_gain"])
    p["noise_mult"] = nm
    p["yaw0"] = float(rng.uniform(-25, 25))
    p["eye_p0"] = float(rng.uniform(9, 16))
    return p


# ── 一场会话的时间线 ────────────────────────────────────────────────────
class Sim:
    """按 playback._seq_loop 的顺序推进服务器时钟，记下事件、阶段、试次、表情计划；FEA 之后再合成。"""

    def __init__(self, subject, session, prof, proto, rng, start_ms, true_off, run_seed, incidents):
        self.subject, self.session = subject, session
        self.p, self.P, self.rng = prof, proto, rng
        self.t = self.t0 = float(start_ms)
        self.true_off = true_off
        self.run_seed = run_seed
        self.inc = set(incidents)
        self.events, self.seq = [], 0
        self.phases = []
        self.index, self.cur_phase, self.cur_stim = 0, "", None
        self.items, self.judged = [], []
        self.selfreports, self.posed = [], []
        self.episodes = []           # 所有表情 / 动作段（合成用）
        self.gaps = []               # (a, b, 原因)：没有 FEA 行
        self.conf_low = []           # (a, b)：下半脸置信度 0（手挡嘴）
        self.remounts = []           # 重新戴上头显的时刻
        self.pauses = []
        self.notes = []              # 意外的真值说明
        self.exposures, self.requeues = Counter(), Counter()
        self.n_breaks = 0
        self.main_seen = 0

    # 事件 / 阶段
    def u(self, a, b):
        return float(self.rng.uniform(a, b))

    def ev(self, kind, detail="", stim=None, src="server", ts=None, hms=None, trial=None, delay=0.0):
        st = stim if stim is not None else (self.cur_stim or {})
        ts = self.t if ts is None else ts
        self.seq += 1
        self.events.append({"wt": ts + delay, "seq": self.seq, "row": [
            int(round(ts)), self.index if trial is None else trial, self.cur_phase, kind, st.get("id", ""),
            st.get("scene_id", ""), st.get("line", ""), st.get("condition", ""), detail, src,
            "" if hms is None else int(round(hms))]})

    def hs_ev(self, key, at, detail="", stim=None, trial=None):
        """头显打点（events.csv src=headset，ts = headset_ms + 偏移）；返回后端收到的时刻。"""
        delay = self.u(150, 900)
        self.ev("evt:" + key, detail=detail, stim=stim if stim is not None else {}, src="headset", ts=at,
                hms=at - self.true_off, trial=trial, delay=delay)
        return at + delay

    def note(self, kind, at, text="", value=None):
        detail = f"kind={kind}" + (f" value={value}" if value is not None else "") + (f" {text}" if text else "")
        self.ev("op_note", detail=detail, src="operator", ts=at)

    def enter(self, phase, stim, detail):
        self.t += self.u(0.5, 4.0)
        self.cur_phase, self.cur_stim = phase, stim
        self.phases.append((self.t, phase, self.index, stim))
        self.ev("phase", detail=detail)
        return self.t

    def wait(self, sec):
        self.t += float(sec) * 1000.0 + self.u(2, 50)

    # 整场
    def run(self, practice, main, closing):
        P = self.P
        order = practice + main + closing
        self.items = [{"trial": k + 1, "stim": s, "attempt": 1, "status": "pending", "quality": "", "exposed": 0,
                       "interrupted": 0, "paused_ms": 0, "fea_cov": 0.0, "onset_src": "", "rating_src": "",
                       "planned": "ok"} for k, s in enumerate(order)]
        n_main = len(main)
        k = 0
        for it in self.items:
            if it["stim"]["trial_class"] not in SIDE_CLASSES:
                k += 1
                it["main_pos"] = k
        self.n_main_planned = n_main
        # 意外落在哪个正式试次（避开「笑出声」所在的海豚场景，免得两件事叠在同一试次）
        for tag, pos in (("unfocus", 14), ("dropout", 23), ("talk", 9)):
            if tag in self.inc:
                cand = [it for it in self.items if it.get("main_pos", 0) >= pos and it["stim"]["scene_id"] != "S12"]
                if cand:
                    cand[0]["incident"] = tag
        self.fea_start = self.t0 + self.u(150, 400)
        self.instructions()
        self.enter("rest", None, fmt_dur(P["rest_s"]))
        self.wait(P["rest_s"])
        i, since_break, end_done = 0, 0, False
        while i < len(self.items):
            it = self.items[i]
            cls = it["stim"]["trial_class"]
            if cls == "closing" and not end_done:
                end_done = True
                self.end_block()
                continue
            i += 1
            if cls not in SIDE_CLASSES:
                if P.get("break_every") and since_break >= int(P["break_every"]):
                    since_break = 0
                    self.do_break()
                since_break += 1
            self.index = i
            self.run_trial(it)
            self.judge(it)
        if not end_done:
            self.end_block()
        self.t += self.u(2, 30)
        self.ev("done", "")
        self.end_ms = self.t
        self.fea_end = self.t - self.u(20, 80)
        self.plan_background()

    def instructions(self):
        self.enter("instructions", None, "open")
        read = self.p["instr_s"] * self.u(0.85, 1.2)
        arrive = self.hs_ev("instructions_done", self.t + read * 1000, detail="pages=5")
        self.t = arrive + self.u(20, 60)
        self.ev("phase", detail="instructions_done src=headset")

    def do_break(self):
        P = self.P
        self.n_breaks += 1
        tb = self.enter("break", None, fmt_dur(P["break_s"]))
        a = tb + self.u(4, 14) * 1000                   # 摘下头显（休息时允许）：没有 FEA，重新戴上后基线变了
        b = min(tb + float(P["break_s"]) * 1000 - self.u(8, 20) * 1000, a + self.u(30, 65) * 1000)
        if b > a + 5000:
            self.gaps.append((a, b, "headset_off"))
            self.remounts.append(b)
        fms = self.p["fms"][min(self.n_breaks - 1, len(self.p["fms"]) - 1)]
        self.note("fms", tb + self.u(12, 40) * 1000, value=fms)
        self.wait(P["break_s"])
        if float(P.get("rest_after_break_s") or 0) > 0:
            tr = self.enter("rest", None, "after_break")
            if "cough" in self.inc and self.n_breaks == 2:
                at = tr + self.u(6, 15) * 1000
                self.plan_cough(at)
                self.note("cough", at + self.u(1500, 3000))
                self.notes.append({"kind": "cough", "t_ms": int(at), "phase": "rest(after_break)",
                                   "effect": "咳嗽 2–3 下（张嘴、闭眼、皱眉），手挡嘴时 conf_lower = 0"})
            self.wait(P["rest_after_break_s"])

    def end_block(self):
        P = self.P
        if float(P.get("rest_end_s") or 0) > 0:
            self.enter("rest", None, "end")
            self.wait(P["rest_end_s"])
        if int(P.get("posed_reps") or 0) > 0:
            self.posed_block()

    def posed_block(self):
        P = self.P
        if float(P.get("posed_intro_s") or 0) > 0:
            self.enter("posed_intro", None, fmt_dur(P["posed_intro_s"]))
            self.wait(P["posed_intro_s"])
        for c in posed_cues(P["posed_reps"], self.run_seed):
            emo = c["emotion"]
            if float(P.get("posed_lead_s") or 0) > 0:
                self.enter("posed_ready", None, f"posed_ready:{emo}")
                self.wait(P["posed_lead_s"])
            on = self.enter("posed", None, f"posed:{emo}")
            self.wait(P["posed_hold_s"])
            off = self.t
            self.posed.append({"on": on, "off": off, "emotion": emo, "rep": c["rep"], "fea_cov": 0.0})
            self.plan_posed(emo, on, off, c["rep"])
            self.enter("posed_relax", None, fmt_dur(P["posed_relax_s"]))
            self.wait(P["posed_relax_s"])

    # 试次
    def run_trial(self, it):
        P, s, rng = self.P, it["stim"], self.rng
        cls = s["trial_class"]
        fix = 3.0 if cls == "closing" else float(P["fixation_s"])
        dur = float(P.get("closing_s") or 60.0) if cls == "closing" else float(P["stimulus_s"])
        it["status"] = "running"
        self.enter("fixation", None, fmt_dur(fix))
        self.wait(fix)
        ts_stim = self.enter("stimulus", s, fmt_dur(dur))
        onset = ts_stim + (self.u(900, 1800) if cls == "practice" else self.u(380, 1100))   # 视频加载到首帧
        self.ev("ack", detail=f"playing onset=headset onset_ms={int(round(onset))}", ts=onset + self.u(3, 45))
        it.update(onset_ms=onset, onset_src="headset", exposed=1)
        main_pos = it.get("main_pos") if it["attempt"] == 1 else None
        if it["attempt"] == 1 and cls not in SIDE_CLASSES:
            self.main_seen += 1
        pos_frac = (self.main_seen - 1) / max(1, self.n_main_planned - 1)
        aff = self.plan_affect(s, pos_frac, it["attempt"], main_pos)
        paused, pause_from = 0.0, None
        # 意外：刺激中按 Meta 键（App 失焦 → 自动暂停 → 回到 App → 操作员继续）
        if it.get("incident") == "unfocus" and it["attempt"] == 1:
            since = onset + self.u(9, 19) * 1000
            self.ev("focus", detail=f"lost since_ms={int(round(since))}", ts=since + self.u(40, 250))
            ap = since + 500 + self.u(10, 60)
            self.ev("auto_pause", detail="app_unfocused", ts=ap)
            back = since + self.u(8, 15) * 1000
            self.ev("focus", detail=f"acquired dur_ms={int(round(back - since))}", ts=back + self.u(40, 250))
            res = back + self.u(3, 7) * 1000
            self.ev("resume", detail="app_unfocused", ts=res)
            self.gaps.append((since, back, "app_unfocused"))
            self.pauses.append((ap, res))
            paused, pause_from = res - ap, ap
            it.update(interrupted=1, paused_ms=int(round(paused)), planned="interrupted")
            self.notes.append({"kind": "app_unfocused", "trial": it["trial"], "t_ms": int(since),
                               "effect": f"按 Meta 键离开 App {int(back - since)} ms，期间无 FEA；暂停 {int(paused)} ms"})
        offset = onset + dur * 1000 + paused + self.u(5, 50)
        # 意外：头显下滑，面部追踪断续（每段 < 2 s，不触发 fea_stalled，覆盖率 < 0.8 → bad）
        if it.get("incident") == "dropout" and it["attempt"] == 1:
            starts = sorted(rng.choice(np.arange(3000, 26000, 2600), 4, replace=False))
            for st0 in starts:
                a = onset + st0 + self.u(0, 400)
                self.gaps.append((a, a + self.u(1850, 1950), "tracking_dropout"))
            it["planned"] = "bad"
            self.notes.append({"kind": "tracking_dropout", "trial": it["trial"],
                               "effect": "刺激中 4 段约 1.9 s 的追踪丢失（头显下滑），覆盖率 < 0.8"})
        vd = s.get("video_dur_s") or 0
        if 0 < vd < dur:                                  # 视频文件短于刺激时长：回绕一次（头显诊断打点）
            lt = onset + vd * 1000 + (paused if pause_from and pause_from < onset + vd * 1000 else 0)
            self.hs_ev("video_loop", lt, detail=f"pos_s={vd:.2f}", stim=s, trial=it["trial"])
        self.plan_stim_face(it, aff, onset, offset)
        it["offset_ms"] = offset
        self.t = offset
        if cls == "closing":
            it["status"] = "no_rating"
            self.t = offset + 2000 + self.u(5, 60)        # _judge_trial 等 2 s 再算覆盖率
            return
        tr = self.enter("rating", s, "open")
        label, v, a_, inten = self.self_report(s["condition"], aff)
        med = self.p["rating_med_s"] * (1.5 - 0.6 * pos_frac) * (1.8 if cls == "practice" else 1.0)
        rating_ms = int(np.clip(rng.lognormal(math.log(med * 1000), 0.3), 5000, 70000))
        at = tr + rating_ms + self.u(150, 450)
        self.selfreports.append([int(round(at - self.u(1, 4))), s["id"], label, v, a_, s["scene_id"], it["trial"],
                                 rating_ms, inten, it["attempt"], "full", "headset"])
        self.t = at
        self.ev("rating", detail=f"v={v} a={a_} {label} i={inten} full src=headset")
        it.update(rating={"label7": label, "valence": v, "arousal": a_, "intensity": inten, "rating_ms": rating_ms},
                  rating_src="headset")
        self.plan_rating_face(it, aff, label, tr, at)
        rec = float(P["recovery_s"])
        if int(P.get("long_recovery_arousal") or 0) and a_ >= int(P["long_recovery_arousal"]):
            rec = max(rec, float(P["recovery_long_s"]))
        it["status"] = "rated"
        trc = self.enter("recovery", None, fmt_dur(rec))
        if it["planned"] == "bad":
            self.note("adjust", trc + self.u(2000, 5000), text="头显下滑，已重新调整")
        self.wait(rec)

    def judge(self, it):
        """quality（覆盖率合成后再核对）+ 重排（约定 2.5：bad / interrupted → attempt+1 重看，补到结尾刺激之前）。"""
        it["quality"] = it["planned"]
        self.judged.append(it)
        sid = it["stim"]["id"]
        self.exposures[sid] += 1
        q = it["quality"]
        if (q in ("bad", "interrupted") and it["stim"]["trial_class"] not in SIDE_CLASSES and self.P.get("requeue_bad")
                and it["attempt"] < int(self.P.get("max_attempts") or 1) and self.requeues[sid] < 3):
            attempt = self.exposures[sid] + 1
            self.requeues[sid] += 1
            pos = next((k for k, x in enumerate(self.items) if x["stim"]["trial_class"] == "closing"
                        and x["status"] == "pending"), len(self.items))
            new = {"trial": pos + 1, "stim": it["stim"], "attempt": attempt, "status": "pending", "quality": "",
                   "exposed": 0, "interrupted": 0, "paused_ms": 0, "fea_cov": 0.0, "onset_src": "", "rating_src": "",
                   "planned": "ok"}
            self.items.insert(pos, new)
            for k in range(pos + 1, len(self.items)):
                self.items[k]["trial"] = k + 1
            self.t += self.u(1, 6)
            self.ev("requeue", detail=f"trial {it['trial']} -> {pos + 1} ({q}, attempt {attempt})")

    # 感受与自评
    def plan_affect(self, s, pos_frac, attempt, main_pos):
        p, rng = self.p, self.rng
        pri = dict(SCENE_EMO.get(s["scene_id"]) or COND_EMO.get(s["condition"], {"neutral": 1.0}))
        pri["neutral"] = pri.get("neutral", 0.0) * (1 + 3 * p["neutral_bias"]) + 0.3 * p["neutral_bias"]
        for e, m in p.get("emo_tilt", {}).items():
            if e in pri:
                pri[e] *= m
        felt = choose(rng, pri)
        I = s["strength"] * p["reactivity"] * rng.lognormal(0, 0.28) * (1 - 0.18 * pos_frac)
        if attempt > 1:
            I *= 0.7                                     # 重看：习惯化
        I = float(np.clip(I, 0, 1))
        laugh = False
        if "laugh" in self.inc and s["scene_id"] == "S12" and s["exemplar"] == 1 and attempt == 1:
            felt, I, laugh = "happy", 0.95, True
        if felt != "neutral" and I < 0.12:
            felt = "neutral"
        sec = None
        others = {e: w for e, w in pri.items() if e not in (felt, "neutral") and w >= 0.1}
        if felt != "neutral" and others and rng.random() < 0.4:
            sec = choose(rng, others)
        A = 0.0 if felt == "neutral" else float(I * p["expressivity"] * p["display"][felt] * rng.uniform(0.75, 1.2))
        if laugh:
            A = max(A, 1.0)
        return {"felt": felt, "secondary": sec, "I": I, "A": A, "laugh": laugh}

    def self_report(self, cond, aff):
        p, rng = self.p, self.rng
        felt, I = aff["felt"], aff["I"]
        if felt == "neutral":
            label, r = "neutral", rng.random()
            if cond in ("HVHA", "HVLA") and r < 0.12:
                label = "happy"
            elif cond == "LVLA" and r < 0.12:
                label = "sad"
        else:
            p_neu = float(np.clip(0.5 - 1.1 * I + p["neutral_bias"], 0.02, 0.7))
            if rng.random() < p_neu:
                label = "neutral"
            else:
                label, r, acc = felt, rng.random(), 0.0
                for alt, pr in CONFUSE.get(felt, []):
                    acc += pr
                    if r < acc:
                        label = alt
                        break
        if label == "neutral":
            inten = 1 + int(rng.random() < 0.3)
        else:
            inten = int(np.clip(round(1 + 4 * I * p["int_gain"] + rng.normal(0, 0.55)), 1, 5))
        k = 0.35 + 0.65 * I
        cv, ca = COND_VA[cond]
        ev_, ea = EMO_VA[label]
        v = 5 + 4 * p["va_gain"] * (0.5 * cv + 0.5 * ev_) * k + p["va_bias"][0] + rng.normal(0, 0.7)
        a = 5 + 4 * p["va_gain"] * (0.5 * ca + 0.5 * ea) * k + p["va_bias"][1] + rng.normal(0, 0.8)
        v, a = int(np.clip(round(v), 1, 9)), int(np.clip(round(a), 1, 9))
        if label == "happy":
            v = max(v, 6)
        elif label in ("fear", "angry", "disgust", "sad"):
            v = min(v, 5)
        aff.update(label7=label, valence=v, arousal=a, intensity=inten)
        return label, v, a, inten

    # 表情计划
    def realize(self, ep, defs, posed=False, mix=None):
        """episode + 组件定义 → ep["comps"] = [(70 维权重, 滞后 ms, 调制)]，以及顶点微颤。"""
        p, rng = self.p, self.rng
        comps = []
        a_sd = 0.03 if posed else (0.15 if ep["emotion"] == "disgust" else 0.05)
        for name, w, lag, pr in defs:
            if not posed:
                pp = min(1.0, pr * (0.55 + 0.9 * min(ep["amp"], 1.0)))
                if comps and rng.random() > pp:
                    continue
                jit, lag_ms = rng.uniform(0.7, 1.3), 1000 * lag * rng.uniform(0.5, 1.6)
            else:
                jit, lag_ms = rng.uniform(0.9, 1.12), 500 * lag
            v = vec(w) * jit
            if mix is not None:                         # 混入另一种原型（只加在核心组件上）
                v = v * (1 - mix[0]) + (mix[1] * mix[0] if not comps else 0)
            ratio = p["asym"] * (1 + rng.normal(0, a_sd))
            g = np.where(SIDE > 0, min(1.0, ratio), np.where(SIDE < 0, min(1.0, 1 / ratio), 1.0))
            comps.append((v * g * p["chan_gain"], lag_ms, None))
        ep["comps"] = comps
        total = ep["rise"] + ep["apex"] + ep["decay"] + max(c[1] for c in comps) + 600
        n = int(total // 200) + 3
        ep["trem_t"] = np.arange(n) * 200.0
        ep["trem_v"] = rng.normal(0, ep.get("trem", 0.06), n)
        ep["slope"] = rng.uniform(0.0, 0.12) if posed else rng.uniform(-0.25, 0.15)
        return ep

    def plan_episodes(self, emo, A, t_on, t_off, salient=None):
        rng, d = self.rng, DYN[emo]
        out = []
        if A < 0.05:
            return out
        n = min(int(rng.poisson(d["n"] * (0.3 + 1.1 * min(A, 1.2)))), d["max"])
        if n == 0 and A >= 0.3:
            n = 1
        t = t_on + 1000 * lu(rng, *d["lat"])
        locked = emo in LOCKED and salient
        for k in range(n):
            if locked:
                nxt = [x for x in salient if x >= t]
                if not nxt:
                    break
                t = nxt[0] + 1000 * rng.uniform(0.18, 0.55)
            if t > t_off - 1500:
                break
            rise, apex, decay = (1000 * lu(rng, *d[x]) for x in ("rise", "apex", "decay"))
            if t + rise + apex > t_off + 400:            # 画面换成评分面板后很快收回
                apex = max(200.0, t_off + 400 - t - rise)
                decay = min(decay, 1500.0)
            amp = float(min(A * (1 - d["habit"]) ** k * rng.uniform(0.65, 1.15), 1.3))
            out.append({"kind": "spontaneous", "emotion": emo, "t_on": t, "rise": rise, "apex": apex,
                        "decay": decay, "amp": amp, "trem": d["trem"]})
            t = t + rise + apex + 0.6 * decay + 1000 * d["refr"] * rng.uniform(0.6, 1.4) \
                + rng.exponential(max(1500.0, (t_off - t_on) / (n + 1)))
        return out

    def add_ep(self, ep, defs, trial, phase, stim=None, posed=False, mix=None, truth=True):
        ep.update(trial=trial, phase=phase, stimulus_id=(stim or {}).get("id", ""),
                  condition=(stim or {}).get("condition", ""), truth=truth)
        self.episodes.append(self.realize(ep, defs, posed=posed, mix=mix))
        return ep

    def plan_stim_face(self, it, aff, onset, offset):
        rng, s, p = self.rng, it["stim"], self.p
        trial = it["trial"]
        # 定向反应：刺激出现时的短暂抬眉（新异性；重看时少）
        if rng.random() < (0.35 if it["attempt"] == 1 else 0.15):
            self.add_ep({"kind": "orienting", "emotion": "", "t_on": onset + self.u(250, 700), "rise": self.u(120, 220),
                         "apex": self.u(250, 600), "decay": self.u(400, 700), "amp": self.u(0.15, 0.32), "trem": 0.03},
                        ORIENT, trial, "stimulus", s)
        salient = None
        if s["scene_id"] in SALIENT:
            per = max(2.5, s["period_s"] * (2 if s["period_s"] < 2.5 else 1))
            ph = hash01(s["id"], "phase") * per
            salient = [onset + 1000 * (ph + k * per) + 150 * (hash01(s["id"], k) - 0.5)
                       for k in range(int(30 / per) + 2)]
        eps = []
        if aff["felt"] != "neutral":
            eps += self.plan_episodes(aff["felt"], aff["A"], onset, offset, salient)
            if aff["secondary"] and aff["secondary"] in DYN:
                eps += self.plan_episodes(aff["secondary"], aff["A"] * self.u(0.35, 0.6), onset, offset, salient)[:2]
        n_emo = 0
        for ep in eps:
            emo = ep["emotion"]
            laugh = emo == "happy" and (aff["laugh"] or (ep["amp"] > 0.6 and rng.random() < p["laugh_p"]))
            if aff["laugh"] and n_emo > 0:
                laugh = False
            self.add_ep(ep, PROTO[emo], trial, "stimulus", s)
            if laugh:                                   # 笑出声：下颌 / 眼睑 4–5.5 Hz 的节律
                L = self.u(1300, 2800)
                ep["comps"].append((vec(LAUGH) * p["chan_gain"], ep["rise"] * 0.6, ("osc", self.u(4.0, 5.5), L)))
                ep["laugh"] = True
                ep["apex"] = max(ep["apex"], L)
                if aff["laugh"]:
                    self.note("laugh", min(ep["t_on"] + ep["rise"] + self.u(1200, 2500), offset - 300),
                              text="看到海豚笑出声")
                    self.notes.append({"kind": "laugh", "trial": trial, "t_ms": int(ep["t_on"]),
                                       "effect": "笑出声：大笑 + 下颌节律开合"})
            if emo == "happy" and ep["amp"] > 0.25 and rng.random() < 0.3:      # 二次加强
                t2 = ep["t_on"] + ep["rise"] + self.u(0.3, 0.7) * ep["apex"]
                self.add_ep({"kind": "spontaneous", "emotion": "happy", "t_on": t2, "rise": self.u(250, 500),
                             "apex": self.u(400, 1200), "decay": self.u(600, 1200), "amp": ep["amp"] * self.u(0.3, 0.5),
                             "trem": 0.05}, PROTO["happy"][:2], trial, "stimulus", s)
            n_emo += 1
        # 意外：刺激中说话
        if it.get("incident") == "talk" and it["attempt"] == 1:
            at = onset + self.u(10, 16) * 1000
            dur = self.u(2000, 3500)
            self.plan_talk(at, dur, trial)
            self.note("talk", at + dur + self.u(1000, 3000), text="受试者说了一句话（对场景的感想）")
            self.notes.append({"kind": "talk", "trial": trial, "t_ms": int(at), "dur_ms": int(dur),
                               "effect": "说话：下颌 / 唇形 / 舌头按音节活动（非情绪）"})
        it["truth"] = {"felt_emotion": aff["felt"], "secondary": aff["secondary"], "felt_intensity": round(aff["I"], 3),
                       "expressed_amp": round(aff["A"], 3), "laugh": aff["laugh"],
                       "n_episodes": sum(1 for e in eps), "salient_ms": [int(x) for x in salient] if salient else []}

    def plan_rating_face(self, it, aff, label, t0, t1):
        """评分时：选「高兴」时回味的小笑（其余由阶段修正项给出：专注皱眉、看面板）。"""
        if label == "happy" and aff["A"] > 0.15 and self.rng.random() < 0.45:
            self.add_ep({"kind": "rating_smile", "emotion": "happy", "t_on": t0 + self.u(800, 3000),
                         "rise": self.u(300, 700), "apex": self.u(600, 1800), "decay": self.u(700, 1500),
                         "amp": aff["A"] * self.u(0.2, 0.35), "trem": 0.05}, PROTO["happy"][:2], it["trial"], "rating",
                        it["stim"])

    def plan_posed(self, emo, on, off, rep):
        p, rng = self.p, self.rng
        if emo == "neutral":
            return
        amp = 0.8 * p["pose"][emo] * rng.uniform(0.85, 1.1) * (0.95 if rep > 1 else 1.0)
        t_on = on + self.u(-250, 450)
        rise = self.u(250, 600)
        ep = {"kind": "posed", "emotion": emo, "t_on": t_on, "rise": rise,
              "apex": max(300.0, off + self.u(0, 300) - t_on - rise), "decay": self.u(350, 800), "amp": amp,
              "trem": 0.04, "rep": rep}
        mix = None
        if emo == "fear" and p["pose_fear_mix"] > 0:      # 不会做恐惧：做成惊讶 + 一点咧嘴
            mix = (p["pose_fear_mix"], vec({"Inner_Brow_Raiser*": 0.85, "Outer_Brow_Raiser*": 0.80,
                                           "Upper_Lid_Raiser*": 0.65, "Jaw_Drop": 0.35, "Lip_Stretcher*": 0.15}))
        self.add_ep(ep, PROTO[emo], 0, "posed", None, posed=True, mix=mix)

    def plan_talk(self, at, dur, trial):
        rng = self.rng
        t = at
        while t < at + dur:
            L = self.u(120, 230)
            shape = ["open", "round", "spread", "close"][int(rng.choice(4, p=[0.4, 0.2, 0.25, 0.15]))]
            w = {k: v for k, v in SYLLABLE[shape].items()}
            if rng.random() < 0.4:
                for k, v in TONGUE.items():
                    w[k] = v * self.u(0.3, 0.8)
            self.add_ep({"kind": "talk", "emotion": "", "t_on": t, "rise": L * 0.45, "apex": L * 0.1, "decay": L * 0.45,
                         "amp": self.u(0.12, 0.40), "trem": 0.0}, [("syl", w, 0.0, 1.0)], trial, "stimulus", truth=False)
            t += L + (self.u(100, 300) if rng.random() < 0.2 else self.u(5, 30))
        self.episodes.append({"kind": "talk", "emotion": "", "t_on": at, "rise": 0, "apex": dur, "decay": 0, "amp": 0,
                              "trial": trial, "phase": "stimulus", "stimulus_id": "", "condition": "", "truth": True,
                              "comps": []})

    def plan_cough(self, at):
        n = int(self.rng.integers(2, 4))
        for k in range(n):
            self.add_ep({"kind": "cough", "emotion": "", "t_on": at + k * self.u(330, 500), "rise": 90, "apex": 60,
                         "decay": 220, "amp": self.u(0.8, 1.0), "trem": 0.0}, [("cough", MOTOR["cough"], 0.0, 1.0)],
                        self.index, "rest", truth=(k == 0))
        self.conf_low.append((at - self.u(200, 500), at + n * 450 + self.u(300, 800)))

    def plan_background(self):
        """非情绪动作：吞咽、舔唇、打哈欠（困倦的受试者在后半程更多），按阶段散布到整场。"""
        rng = self.rng
        spans = self.phase_spans()
        T0, T1 = self.fea_start, self.fea_end
        t = T0
        while True:
            t += rng.exponential(60000 / 0.7)
            if t >= T1:
                break
            self.add_ep({"kind": "swallow", "emotion": "", "t_on": t, "rise": 220, "apex": 160, "decay": 320,
                         "amp": self.u(0.6, 1.0), "trem": 0.0}, [("sw", MOTOR["swallow"], 0.0, 1.0)], 0, "", truth=False)
        t = T0
        while True:
            t += rng.exponential(60000 / 0.08)
            if t >= T1:
                break
            self.add_ep({"kind": "lick", "emotion": "", "t_on": t, "rise": 150, "apex": 250, "decay": 200,
                         "amp": self.u(0.6, 1.0), "trem": 0.0}, [("lk", MOTOR["lick"], 0.0, 1.0)], 0, "", truth=False)
        # 非情绪的小动作：皱一下眉 / 抬一下眉（思考、调整注意）、抿嘴——与情绪无关，约每分钟 3 次
        twitch = [{"Brow_Lowerer*": 1.0, "Lid_Tightener*": 0.3}, {"Inner_Brow_Raiser*": 0.8, "Outer_Brow_Raiser*": 0.5},
                  {"Lip_Pressor*": 0.8, "Chin_Raiser_T": 0.3}, {"Lid_Tightener*": 1.0, "Cheek_Raiser*": 0.15}]
        t = T0
        while True:
            t += rng.exponential(60000 / 3.0)
            if t >= T1:
                break
            w = twitch[int(rng.choice(4, p=[0.4, 0.25, 0.2, 0.15]))]
            self.add_ep({"kind": "twitch", "emotion": "", "t_on": t, "rise": self.u(150, 500), "apex": self.u(200, 2000),
                         "decay": self.u(300, 900), "amp": self.u(0.05, 0.18), "trem": 0.08},
                        [("tw", w, 0.0, 1.0)], 0, "", truth=False)
        n_yawn = int(rng.poisson(0.5 + 3.0 * self.p["drowsy"]))
        cands = [(a, b) for a, b, ph, _ in spans if ph in ("rest", "recovery", "fixation", "posed_relax")
                 and a > T0 + 0.45 * (T1 - T0) and b - a > 7000]
        for _ in range(n_yawn):
            if not cands:
                break
            a, b = cands[int(rng.integers(len(cands)))]
            t = a + self.u(500, max(600, b - a - 6000))
            self.add_ep({"kind": "yawn", "emotion": "", "t_on": t, "rise": self.u(1500, 2200), "apex": self.u(1000, 2000),
                         "decay": self.u(1500, 2200), "amp": self.u(0.7, 1.0), "trem": 0.03},
                        [("yawn", MOTOR["yawn"], 0.0, 1.0)], 0, "", truth=True)

    def phase_spans(self):
        out = []
        for k, (t, ph, tr, st) in enumerate(self.phases):
            end = self.phases[k + 1][0] if k + 1 < len(self.phases) else getattr(self, "end_ms", self.t)
            out.append((t, end, ph, st))
        return out


# ── FEA 合成 ──────────────────────────────────────────────────────────
def envelope(tt, rise, apex, decay, slope):
    """起始（升余弦）→ 顶点（线性趋势）→ 消退（指数回落，归一到 decay 末端为 0）。tt：相对起点 ms。"""
    e = np.zeros_like(tt)
    r = tt < rise
    e[r] = 0.5 - 0.5 * np.cos(np.pi * tt[r] / max(rise, 1.0))
    a = (tt >= rise) & (tt < rise + apex)
    e[a] = 1 + slope * (tt[a] - rise) / max(apex, 1.0)
    d = tt >= rise + apex
    ud = np.clip((tt[d] - rise - apex) / max(decay, 1.0), 0, 1)
    e[d] = (1 + slope) * (np.exp(-3 * ud) - math.exp(-3)) / (1 - math.exp(-3))
    return e


def add_episode(POS, NEG, T, ep):
    rise, apex, decay = ep["rise"], ep["apex"], ep["decay"]
    for v, lag, mod in ep["comps"]:
        a = ep["t_on"] + lag
        b = a + (mod[2] if mod else rise + apex + decay)
        lo, hi = np.searchsorted(T, a), np.searchsorted(T, b)
        if hi <= lo:
            continue
        tt = T[lo:hi] - a
        if mod is None:
            e = envelope(tt, rise, apex, decay, ep["slope"])
            e = e * (1 + np.interp(tt + lag, ep["trem_t"], ep["trem_v"]))
        else:
            f, L = mod[1], mod[2]
            win = np.clip(np.minimum(tt, L - tt) / 250.0, 0, 1)
            e = win * (0.5 + 0.5 * np.sin(2 * np.pi * f * tt / 1000.0)) ** 1.5
        e = np.clip(e, 0, None) * ep["amp"]
        vp, vn = np.clip(v, 0, None), np.clip(-v, 0, None)
        if vp.any():
            POS[lo:hi] += np.outer(e, vp)
        if vn.any():
            NEG[lo:hi] += np.outer(e, vn)


def lowpass(A, T):
    dt_ = np.diff(T, prepend=T[0] - SENSOR_DT)
    alpha = 1 - np.exp(-dt_[:, None] / TAU[None, :])
    y = np.zeros(D)
    for i in range(len(T)):
        y += alpha[i] * (A[i] - y)
        A[i] = y


def smooth(x, n):
    if n <= 1:
        return x
    k = np.ones(n) / n
    return np.convolve(x, k, mode="same")


HEAD_MODE = {   # sd = 头部朝向的散布（度），hold / move = 停留 / 转头时长（s），pitch = (均值, sd)，正 = 低头
    "instructions": {"sd": 3, "hold": (2, 6), "move": (0.5, 1.0), "pitch": (2, 3), "recentre": True},
    "rest": {"sd": 8, "hold": (3, 9), "move": (0.6, 1.4), "pitch": (2, 5)},
    "recovery": {"sd": 8, "hold": (3, 9), "move": (0.6, 1.4), "pitch": (2, 5)},
    "fixation": {"sd": 1.5, "hold": (2, 5), "move": (0.4, 0.8), "pitch": (1, 2), "recentre": True},
    "stimulus": {"sd": 38, "hold": (1.2, 5), "move": (0.4, 1.3), "pitch": (-4, 10), "behind": 0.07},
    "rating": {"sd": 3, "hold": (3, 8), "move": (0.4, 0.9), "pitch": (8, 3), "recentre": True},
    "posed": {"sd": 2, "hold": (2, 6), "move": (0.5, 1.0), "pitch": (2, 2)},
    "break": {"sd": 25, "hold": (2, 8), "move": (0.6, 1.5), "pitch": (10, 15)},
}
EYE_MODE = {"rest": (9, 6, 0.45), "recovery": (9, 6, 0.45), "stimulus": (11, 8, 0.30), "posed": (3, 2, 0.5),
            "break": (12, 8, 0.4)}


def build_gaze(sim, prof, rng):
    """头部朝向与眼动的关键点。头：注视目标间的最小加加速度转头；眼：世界坐标下的注视点 + 主序列扫视，
    眼在头内的角度 = 世界注视方向 − 头朝向（转头时自动得到前庭眼反射）。"""
    spans = sim.phase_spans()
    yaw0 = prof["yaw0"]
    rem = sorted(sim.remounts)
    ri = 0
    H = [(sim.t0, yaw0, 3.0)]
    front = []                                          # 各阶段的「正前方」（注视点所在方向）
    for a, b, ph, stim in spans:
        while ri < len(rem) and rem[ri] <= a:
            yaw0 += rng.normal(0, 12)                   # 重新戴上：朝向参考变了
            ri += 1
        front.append(yaw0)
        m = HEAD_MODE.get(ph if not ph.startswith("posed") else "posed", HEAD_MODE["rest"])
        mu_p = -14.0 if (ph == "stimulus" and stim and stim.get("scene_id") in SKY) else m["pitch"][0]
        if len(H) >= 2 and H[-1][0] > a >= H[-2][0]:
            H[-1] = (a, H[-1][1], H[-1][2])
        t = max(a, H[-1][0])
        first = True
        while t < b:
            if first and m.get("recentre"):
                ty = yaw0 + rng.normal(0, m["sd"])
            elif rng.random() < m.get("behind", 0) * prof["explore"]:
                ty = yaw0 + rng.choice([-1, 1]) * rng.uniform(100, 170)
            else:
                ty = yaw0 + rng.normal(0, m["sd"] * (prof["explore"] if ph == "stimulus" else 1.0))
            tp = mu_p + rng.normal(0, m["pitch"][1])
            y0, p0 = H[-1][1], H[-1][2]
            mv = 1000 * rng.uniform(*m["move"]) * (1 + abs(ty - y0) / 120)
            for f in (0.15, 0.3, 0.5, 0.7, 0.85, 1.0):
                s = 10 * f ** 3 - 15 * f ** 4 + 6 * f ** 5
                H.append((t + f * mv, y0 + s * (ty - y0), p0 + s * (tp - p0)))
            t = t + mv + 1000 * rng.uniform(*m["hold"])
            H.append((t, ty, tp))
            first = False
    Ht = np.array([h[0] for h in H])
    Hy = np.array([h[1] for h in H])
    Hp = np.array([h[2] for h in H])
    ep0 = prof["eye_p0"]
    E = [(sim.t0, prof["yaw0"], Hp[0] + ep0)]
    for si, (a, b, ph, stim) in enumerate(spans):
        t = max(a, E[-1][0])
        x, line = -14.0, 0
        while t < b:
            hy, hp = float(np.interp(t, Ht, Hy)), float(np.interp(t, Ht, Hp))
            if ph == "instructions":                      # 读卡片：逐行从左到右，行末回扫
                iy, ip, fm = x, -6 + 4 * line + ep0 * 0.4, 0.24
                x += rng.uniform(2.5, 3.8)
                if x > 14:
                    x, line = -14 + rng.normal(0, 1), (line + 1) % 6
            elif ph == "rating":                          # 评分面板：在各行按钮之间跳
                iy, ip, fm = rng.uniform(-14, 14), rng.uniform(-6, 22), 0.35
            elif ph == "fixation":                        # 注视点（正前方）+ 微扫视
                iy, ip, fm = (front[si] - hy) + rng.normal(0, 0.7), ep0 * 0.5 + rng.normal(0, 0.7), 0.7
            else:
                sd, psd, fm = EYE_MODE.get(ph if not ph.startswith("posed") else "posed", EYE_MODE["rest"])
                iy, ip = rng.normal(0, sd), ep0 + rng.normal(0, psd)
            wy, wp = hy + float(np.clip(iy, -36, 36)), hp + float(np.clip(ip, -25, 35))
            amp = math.hypot(wy - E[-1][1], wp - E[-1][2])
            sd_ms = 20 + 2.4 * min(amp, 40)
            E.append((t, E[-1][1], E[-1][2]))
            E.append((t + sd_ms, wy, wp))
            t += sd_ms + 1000 * rng.gamma(3.0, fm / 3.0)
    Et = np.array([e[0] for e in E])
    order = np.argsort(Et, kind="stable")
    Et, Ey, Ep = Et[order], np.array([e[1] for e in E])[order], np.array([e[2] for e in E])[order]
    rk = np.arange(sim.t0 - 2000, sim.end_ms + 3000, 1500.0)
    rv = smooth(rng.normal(0, 1.4, len(rk)), 3)

    def head(t):
        return np.interp(t, Ht, Hy), np.interp(t, Ht, Hp), np.interp(t, rk, rv)

    def eye(t):
        hy, hp, _ = head(t)
        return (np.clip(np.interp(t, Et, Ey) - hy, -40, 40), np.clip(np.interp(t, Et, Ep) - hp, -28, 38))

    return head, eye


def blink_train(sim, prof, rng, T):
    """眨眼波形（0–1）与每只眼的幅度。速率按阶段（次 / 分），刺激后常跟一次眨眼，疲劳后变多，困倦者有长闭眼。"""
    rate = {"instructions": 9, "rest": 16, "fixation": 11, "stimulus": 9, "rating": 19, "recovery": 20,
            "posed_intro": 14, "posed_ready": 12, "posed": 6, "posed_relax": 22, "break": 18}
    b = np.zeros(len(T))
    amp = np.zeros(len(T))
    span = sim.end_ms - sim.t0
    times = []
    for a, e, ph, st in sim.phase_spans():
        lam = rate.get(ph, 15) * prof["blink"]
        if ph == "stimulus" and st and st.get("condition") in ("HVHA", "LVHA"):
            lam *= 0.8
        t = a
        while True:
            frac = (t - sim.t0) / span
            t += max(250.0, rng.exponential(60000.0 / (lam * (1 + 0.35 * frac))))
            if t >= e:
                break
            times.append(t)
        if ph == "rating" and rng.random() < 0.7:        # 刺激结束后的眨眼
            times.append(a + rng.uniform(150, 600))
    long_n = int(rng.poisson(6 * prof["drowsy"]))
    late = [t for t in times if t > sim.t0 + 0.5 * span]
    long_set = set(rng.choice(len(late), min(long_n, len(late)), replace=False).tolist()) if late else set()
    n_long = 0
    for k, t in enumerate(sorted(times)):
        is_long = False
        if t > sim.t0 + 0.5 * span:
            is_long = (late.index(t) in long_set) if t in late else False
        c, h, o = rng.uniform(50, 80), rng.uniform(0, 40), rng.uniform(90, 150)
        if is_long:
            h = rng.uniform(400, 1500)
            n_long += 1
        if rng.random() < 0.08:
            a_ = rng.uniform(0.4, 0.65)                  # 半眨眼
        else:
            a_ = rng.uniform(0.85, 1.0)
        lo, hi = np.searchsorted(T, t), np.searchsorted(T, t + c + h + o)
        tt = T[lo:hi] - t
        w = np.where(tt < c, 0.5 - 0.5 * np.cos(np.pi * tt / c),
                     np.where(tt < c + h, 1.0, 0.5 + 0.5 * np.cos(np.pi * (tt - c - h) / o)))
        b[lo:hi] = np.maximum(b[lo:hi], w)
        amp[lo:hi] = np.maximum(amp[lo:hi], a_)
    return b, amp, len(times), n_long


def synth_fea(sim, prof, rng):
    """→ (T 传感器帧时刻（服务器时钟 ms）, X (nF, 70) float32, head(), eye(), 统计)。"""
    a0, a1 = sim.fea_start - 200, sim.fea_end + 200
    n = int((a1 - a0) / SENSOR_DT) + 20
    d = SENSOR_DT + rng.normal(0, 0.02, n)
    drop = rng.random(n) < 0.012                         # 偶尔丢一帧（sdk_ms 步长 55.6 ms）
    d[drop] += SENSOR_DT
    T = a0 + np.cumsum(d)
    T = T[T < a1]
    nF = len(T)
    POS = np.zeros((nF, D))
    NEG = np.zeros((nF, D))
    for ep in sim.episodes:
        if ep.get("comps"):
            add_episode(POS, NEG, T, ep)
    lowpass(POS, T)
    lowpass(NEG, T)
    POS = POS + POS @ XTALK
    # 静息张力：慢漂移（OU，τ≈40 s）+ 疲劳趋势 + 摘戴后跳变
    base = prof["base"]
    tone = np.where(base > 0)[0]
    kt = np.arange(T[0] - 4000, T[-1] + 4000, 2000.0)
    phi = math.exp(-2.0 / 40.0)
    z = np.zeros((len(kt), D))
    eps = rng.normal(0, math.sqrt(1 - phi ** 2), (len(kt), D))
    for i in range(1, len(kt)):
        z[i] = phi * z[i - 1] + eps[i]
    B = np.zeros((nF, D))
    sd = 0.30 * base + 0.005
    for c in tone:
        B[:, c] = base[c] + sd[c] * np.interp(T, kt, z[:, c])
    frac = (T - T[0]) / (T[-1] - T[0])
    B[:, EC] += ((0.02 + 0.05 * prof["drowsy"]) * frac)[:, None]
    B[:, JAW] += (0.01 * frac)[:, None]
    for tm in sim.remounts:
        B[T >= tm] += rng.normal(0, 0.18, D) * base
    # 阶段修正：评分时专注（皱眉、抿嘴），亮场景眯眼
    spans = sim.phase_spans()
    starts = np.array([s[0] for s in spans])
    pidx = np.clip(np.searchsorted(starts, T, "right") - 1, 0, len(spans) - 1)
    conc = np.array([1.0 if s[2] == "rating" else 0.0 for s in spans])[pidx]
    sq = np.array([float(np.clip((s[3]["luminance"] - 0.3) / 0.4, 0, 1)) if (s[2] == "stimulus" and s[3]) else 0.0
                   for s in spans])[pidx]
    conc, sq = smooth(conc, 13), smooth(sq, 36)
    B[:, BL] += (0.06 * prof["conc"] * conc + 0.04 * prof["light_sens"] * sq)[:, None]
    B[:, LP] += (0.03 * prof["conc"] * conc)[:, None]
    B[:, LT] += (0.10 * prof["light_sens"] * sq)[:, None]
    B[:, EC] += (0.04 * prof["light_sens"] * sq)[:, None]
    B = np.clip(B, 0, None)
    X = B * (1 - np.clip(NEG, 0, 0.95)) + POS
    # 注视 → Eyes_Look_*，眼睑随视线上下
    head, eye = build_gaze(sim, prof, rng)
    ey, ep_ = eye(T)
    for e_, yy in (("L", ey + 1.6), ("R", ey - 1.6)):
        X[:, LOOK[("Left", e_)]] = np.clip(-yy / 31.0, 0, 1)
        X[:, LOOK[("Right", e_)]] = np.clip(yy / 30.0, 0, 1)
        X[:, LOOK[("Up", e_)]] = np.clip(-(ep_ - 2) / 45.0, 0, 1)
        X[:, LOOK[("Down", e_)]] = np.clip(0.02 + np.maximum(0, ep_ - 5) / 280.0, 0, 1)
    X[:, EC] += (0.10 * np.clip((ep_ - 15) / 25, 0, 1))[:, None]
    X[:, ULR] += (0.12 * np.clip(-ep_ / 25, 0, 1))[:, None]
    # 眨眼
    b, bamp, n_blink, n_long = blink_train(sim, prof, rng, T)
    for k, c in enumerate(EC):
        av = bamp * (1.0 if k == 0 else rng.uniform(0.93, 1.02))
        X[:, c] = X[:, c] * (1 - b) + av * b
    X[:, ULR] *= (1 - b)[:, None]
    X[:, LT] += (0.05 * b)[:, None]
    for e_ in ("L", "R"):
        X[:, LOOK[("Down", e_)]] += 0.12 * b                # 眨眼时眼球下转（Bell 现象），眼动追踪读成向下看
    # 噪声（与幅度成比例）→ 软饱和 → 死区 → [0, 1]
    sdm = NOISE_SD[None, :] * prof["noise_mult"][None, :] * (0.15 + 1.2 * np.abs(X))
    sdm[:, LOOK_IDX] = 0.012 * prof["eye_noise"]
    X = X + rng.normal(0, 1, X.shape) * sdm
    hi_ = X > 0.7
    X[hi_] = 0.7 + 0.3 * (1 - np.exp(-(X[hi_] - 0.7) / 0.3))
    X[X < DEADZONE[None, :]] = 0.0
    X = np.clip(X, 0, 1).astype(np.float32)
    return T, X, head, eye, {"n_blinks": n_blink, "n_long_closures": n_long}


def build_rows(sim, prof, rng, T, head, eye):
    """显示帧（~90 Hz，帧间隔抖动 + 偶发卡顿）→ 每行取最新的面部帧（行重复约 60%）。"""
    a0, a1 = sim.fea_start, sim.fea_end
    n = int((a1 - a0) / (1000 / DISPLAY_HZ) * 1.05) + 100
    dts = np.clip(rng.normal(1000 / DISPLAY_HZ, 1.0, n), 8.0, 15.0)
    hitch = rng.random(n) < 0.003
    dts[hitch] += rng.uniform(8, 30, int(hitch.sum()))
    R = a0 + np.cumsum(dts)
    R = R[R < a1]
    keep = np.ones(len(R), bool)
    for a, b, _why in sim.gaps:
        keep &= ~((R >= a) & (R < b))
    R = R[keep]
    fi = np.searchsorted(T, R - 12 - rng.uniform(0, 8, len(R)), "right") - 1
    ok = fi >= 0
    R, fi = R[ok], fi[ok]
    hms = np.round(R - sim.true_off).astype(np.int64)
    batch = (hms - hms[0]) // 1000
    err = np.round(rng.normal(0, 1.6, int(batch.max()) + 1))
    ts = np.round(R + err[batch]).astype(np.int64)
    hy, hp, hr = head(R)
    hy = (hy + rng.normal(0, 0.05, len(R)) + 180) % 360 - 180
    hp = hp + rng.normal(0, 0.05, len(R))
    ey, ep_ = eye(R)
    gly, gry = ey + 1.6 + rng.normal(0, 0.25, len(R)), ey - 1.6 + rng.normal(0, 0.25, len(R))
    glp, grp = ep_ + rng.normal(0, 0.2, len(R)), ep_ + rng.normal(0, 0.2, len(R))
    cl = np.ones(len(R))
    for a, b in sim.conf_low:
        cl[(R >= a) & (R < b)] = 0.0
    sdk = T[fi] - sim.t0 + sim.boot_ms
    return {"R": R, "fi": fi, "ts": ts, "hms": hms, "hy": hy, "hp": hp, "hr": hr, "gly": gly, "glp": glp,
            "gry": gry, "grp": grp, "cl": cl, "sdk": sdk}


def coverage(cov_ts, on, off, bin_ms=100):
    """= playback._coverage：[on, off] 按 100 ms 分箱，有面部新帧的箱数 ÷ 总箱数。"""
    if off <= on:
        return 0.0
    nb = max(1, math.ceil((off - on) / bin_ms))
    lo, hi = np.searchsorted(cov_ts, on, "left"), np.searchsorted(cov_ts, off, "right")
    bins = np.minimum(nb - 1, (cov_ts[lo:hi] - on) // bin_ms)
    return round(len(np.unique(bins)) / nb, 3)


def write_fea(path, rows, X):
    fmt70 = ",".join(["%.4f"] * D)
    uniq = np.unique(rows["fi"])
    fstr = {}
    Xl = X[uniq].tolist()
    for k, i in enumerate(uniq.tolist()):
        fstr[i] = fmt70 % tuple(Xl[k])
    ext = ("%d,headset_batch,%.3f,1.000,1,1,%.2f,%.2f,%.2f,%.2f,%s,%.2f,%.2f,%.2f,%.3f")
    gc = rows["gaze_conf"]
    cols = zip(rows["ts"].tolist(), rows["fi"].tolist(), rows["hms"].tolist(), rows["cl"].tolist(),
               rows["gly"].tolist(), rows["glp"].tolist(), rows["gry"].tolist(), rows["grp"].tolist(),
               rows["hy"].tolist(), rows["hp"].tolist(), rows["hr"].tolist(), rows["sdk"].tolist())
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(FEA_HEADER) + "\r\n")
        buf = []
        for ts, fi, hms, cl, a, b, c, d_, hy, hp, hr, sdk in cols:
            buf.append(f"{ts},{fstr[fi]}," + ext % (hms, cl, a, b, c, d_, gc, hy, hp, hr, sdk))
            if len(buf) >= 20000:
                f.write("\r\n".join(buf) + "\r\n")
                buf = []
        if buf:
            f.write("\r\n".join(buf) + "\r\n")


# ── 问卷 ──────────────────────────────────────────────────────────────
def score(defn, items):
    """= use_stimlib/questionnaires.score（完整作答时）。"""
    lo, hi = defn["scale"]["min"], defn["scale"]["max"]
    sc = defn["scoring"]
    subs, vals = {}, []
    for it in defn["items"]:
        v = items[it["code"]]
        if it.get("reverse"):
            v = lo + hi - v
        vals.append(v)
        for s in it.get("sub") or []:
            subs.setdefault(s, []).append(v)
    out = {}
    if sc["type"] == "ssq":
        w = sc.get("weights") or {"N": 9.54, "O": 7.58, "D": 13.92}
        raw = {s: sum(subs[s]) for s in w}
        for s in w:
            out[s] = round(raw[s] * float(w[s]), 2)
        for s in w:
            out[f"{s}_raw"] = raw[s]
        out[sc.get("total_key") or "TS"] = round(sum(raw.values()) * float(sc.get("total_weight", 3.74)), 2)
    else:
        for s, vs in subs.items():
            out[s] = sum(vs) if sc["type"] == "sum_by_sub" else round(sum(vs) / len(vs), 3)
    if sc.get("total") in ("sum", "mean") and sc["type"] != "ssq":
        out[sc.get("total_key") or "total"] = sum(vals) if sc["total"] == "sum" else round(sum(vals) / len(vals), 3)
    return out


def questionnaires(subject, session, prof, rng, start_ms, end_ms):
    defs = {k: read_json(os.path.join(INSTR_DIR, f"{k}.json")) for k in ("panas", "ssq", "ipq")}
    entries = []

    def entry(phase, inst, items, at):
        d = defs[inst]
        return {"entry_id": f"{int(at)}-{rng.integers(0, 0xFFFF):04x}", "phase": phase, "instrument": inst,
                "version": d.get("version", ""), "session_id": session, "items": items, "missing": [],
                "complete": True, "scores": score(d, items), "source": "paper", "entered_by": "sim",
                "administered_ms": int(at), "ts_ms": int(at + rng.uniform(60, 300) * 1000), "superseded": False}

    if not all(defs.values()):
        return None
    for phase, at in (("pre", start_ms - rng.uniform(8, 15) * 60000), ("post", end_ms + rng.uniform(2, 6) * 60000)):
        pa = prof["panas_pa"] + (rng.normal(-0.15, 0.2) if phase == "post" else 0)
        na = prof["panas_na"] + (rng.normal(0.05, 0.15) if phase == "post" else 0)
        it = {}
        for q in defs["panas"]["items"]:
            mu = pa if "PA" in (q.get("sub") or []) else na
            it[q["code"]] = int(np.clip(round(mu + rng.normal(0, 0.7)), 1, 5))
        entries.append(entry(phase, "panas", it, at))
        lvl = 0.1 if phase == "pre" else prof["ssq_post"]
        it = {q["code"]: int(np.clip(round(rng.exponential(lvl) + (0.3 * lvl if q["code"] in ("ssq02", "ssq04", "ssq05")
                                                                   else 0)), 0, 3))
              for q in defs["ssq"]["items"]}
        entries.append(entry(phase, "ssq", it, at + 60000))
        if phase == "post":
            it = {}
            for q in defs["ipq"]["items"]:
                v = prof["ipq"] + rng.normal(0, 0.9)
                if q.get("reverse"):
                    v = 6 - v
                it[q["code"]] = int(np.clip(round(v), 0, 6))
            entries.append(entry(phase, "ipq", it, at + 120000))
    return {"subject_id": subject, "entries": entries}


# ── 一名受试者 ─────────────────────────────────────────────────────────
def subject_info(prof, start_ms):
    day = dt.datetime.fromtimestamp(start_ms / 1000, JST).strftime("%Y-%m-%d")
    chk = {k: {"done": True, "ts_ms": int(start_ms - (9 - i) * 60000)} for i, k in enumerate(
        ["consent_signed", "screening_done", "ipd_fit", "et_calibrated", "instructions_read", "panas_pre_done",
         "ssq_pre_done", "boundary_set", "hygiene_done"])}
    return {"age": prof["age"], "gender": prof["gender"], "handedness": prof["handedness"], "glasses": prof["glasses"],
            "headset_fit": prof["headset_fit"], "ipd_mm": prof["ipd_mm"], "native_lang": "ja",
            "ja_proficiency": "native", "vr_experience": prof["vr_experience"], "eye_makeup": prof["eye_makeup"],
            "facial_hair": prof["facial_hair"], "operator": "sim",
            "notes": "模拟数据（DataSet/MyDataSet/simulate_sessions.py 生成），不是真人",
            "consent": {"general": True, "version": "sim-v1", "date": day, "share_dataset": True,
                        "secondary_use": True, "recontact": False},
            "screening": {k: True for k in ("age_ok", "no_epilepsy", "no_severe_motion_sickness", "no_heart_condition",
                                            "not_pregnant", "no_alcohol_today", "vision_ok")},
            "checklist": chk, "consent_general": True}


def settings_of(P):
    keys = ["fixation_s", "stimulus_s", "rating_timeout_s", "recovery_s", "ack_timeout_s", "rest_s", "posed_reps",
            "posed_hold_s", "posed_relax_s", "recovery_long_s", "long_recovery_arousal", "break_every", "break_s",
            "rest_after_break_s", "require_label7", "ask_intensity", "min_fea_coverage", "requeue_bad",
            "max_attempts", "templates", "instructions", "posed_position", "posed_intro_s", "posed_lead_s",
            "rest_end_s", "closing_s", "rebaseline_after_pause_s", "headset_lang"]
    return {k: P[k] for k in keys if k in P}


def estimate(P, n_main, n_side):
    trial = float(P["fixation_s"]) + float(P["stimulus_s"]) + float(P["recovery_s"])
    nb = max(0, n_main - 1) // int(P.get("break_every") or 1 << 30)
    posed = float(P.get("posed_intro_s", 0)) + int(P.get("posed_reps", 0)) * 7 * (
        float(P.get("posed_lead_s", 0)) + float(P["posed_hold_s"]) + float(P["posed_relax_s"]))
    nominal = (float(P["rest_s"]) + (n_main + 1) * trial + 3 + float(P.get("closing_s", 60))
               + nb * (float(P["break_s"]) + float(P.get("rest_after_break_s", 0))) + float(P.get("rest_end_s", 0)) + posed)
    expected = nominal + (n_main + 1) * 15 + 90 + 0.3 * n_main * 20
    return round(nominal, 1), round(expected, 1), round(expected * 1.2, 1)


def pick_per_condition(main, per_cond, seen, rnd):
    """= protocol.sample_items：每个条件随机取 per_cond 个，该受试者没看过的刺激优先。"""
    out = []
    for c in CONDS:
        lst = [s for s in main if s["condition"] == c]
        rnd.shuffle(lst)
        lst.sort(key=lambda s: s["id"] in seen)        # 稳定排序：未看过的在前
        out += lst[:per_cond]
    return out


def simulate_subject(k, args, stim, safe_io, s_idx=0, seen=None):
    proto, scenes, main, practice, closing = stim
    P = dict(proto)
    subject = f"sim{k + 1:02d}"
    rng = np.random.default_rng([args.seed, k])
    prof = make_profile(k, rng)                        # 同一受试者的各场共用同一组参数
    if s_idx:
        rng = np.random.default_rng([args.seed, k, s_idx])
    incidents = [] if (args.no_incidents or s_idx) else list(prof["incidents"])
    if k < len(START_TIMES):
        start = dt.datetime.strptime(START_TIMES[k], "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST)
    else:
        start = dt.datetime.strptime(START_TIMES[-1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST) + dt.timedelta(
            days=k - len(START_TIMES) + 1, minutes=int(rng.integers(0, 300)))
    if s_idx:
        start += dt.timedelta(days=2 * s_idx, minutes=int(rng.integers(-90, 90)))
    start_ms = int(start.timestamp() * 1000)
    session = "stim_" + start.strftime("%Y%m%d_%H%M%S")
    run_seed = int(rng.integers(1, 2 ** 31 - 1))
    cb_index = k
    if args.per_condition:
        main = pick_per_condition(main, args.per_condition, seen if seen is not None else set(),
                                  random.Random(run_seed + 7))
        if seen is not None:
            seen.update(s["id"] for s in main)
    n_blocks = math.ceil(len(main) / int(P.get("break_every") or len(main))) if P.get("break_every") else 2
    order = balanced_order(main, cb_index, n_blocks, random.Random(run_seed))
    true_off = int(rng.integers(-6000, 6000))
    sim = Sim(subject, session, prof, P, rng, start_ms, true_off, run_seed, incidents)
    sim.boot_ms = float(rng.uniform(5e7, 4e8))
    t_wall = time.time()
    sim.run(practice, order, closing)
    T, X, head, eye, fstats = synth_fea(sim, prof, rng)
    rows = build_rows(sim, prof, rng, T, head, eye)
    rows["gaze_conf"] = f"{prof['gaze_conf']:.3f}"
    # 覆盖率（只数面部帧前进的行，同后端）
    fi = rows["fi"]
    adv = np.r_[True, np.diff(fi) != 0]
    cov_ts = np.sort(rows["ts"][adv])
    min_cov = float(P.get("min_fea_coverage", 0.8))
    warn = []
    for it in sim.judged:
        it["fea_cov"] = coverage(cov_ts, it["onset_ms"], it["offset_ms"])
        if it["quality"] == "ok" and it["fea_cov"] < min_cov:
            it["quality"] = "bad"
            warn.append(f"trial {it['trial']} 覆盖率 {it['fea_cov']} 意外不足")
        if it["planned"] == "bad" and it["fea_cov"] >= min_cov:
            warn.append(f"trial {it['trial']} 计划 bad 但覆盖率 {it['fea_cov']}")
    for r in sim.posed:
        r["fea_cov"] = coverage(cov_ts, r["on"], r["off"])

    out = os.path.join(args.out, subject, session)
    os.makedirs(out, exist_ok=True)
    write_fea(os.path.join(out, "fea.csv"), rows, X)
    evs = sorted(sim.events, key=lambda e: (e["wt"], e["seq"]))
    write_csv(os.path.join(out, "events.csv"), EVENTS_HEADER, [e["row"] for e in evs])
    stim_rows = []
    for it in sim.judged:
        s = it["stim"]
        on, off = int(round(it["onset_ms"])), int(round(it["offset_ms"]))
        stim_rows.append([on, s["id"], s["condition"], off, off - on, s["scene_id"], it["trial"], s["line"],
                          it["attempt"], it["fea_cov"], it["quality"], it["onset_src"], s["kind"], s["trial_class"],
                          int(it["exposed"]), int(it["interrupted"]), int(it["paused_ms"]), s["sha"], s["condition"]])
    write_csv(os.path.join(out, "stimulus.csv"), STIMULUS_HEADER, stim_rows)
    write_csv(os.path.join(out, "selfreport.csv"), SELFREPORT_HEADER, sim.selfreports)
    write_csv(os.path.join(out, "posed.csv"), POSED_HEADER,
              [[int(round(r["on"])), int(round(r["off"])), r["emotion"], r["rep"], r["fea_cov"], 0, 0]
               for r in sim.posed])

    hms = rows["hms"]
    rate = round(1000.0 / float(np.median(np.diff(hms)[np.diff(hms) > 0])), 1)
    us = np.unique(rows["sdk"])
    sensor_hz = round(1000.0 / float(np.median(np.diff(us))), 1)
    run_len = np.diff(np.r_[0, np.where(np.diff(fi) != 0)[0] + 1, len(fi)])
    starts_ = np.r_[0, np.where(np.diff(fi) != 0)[0] + 1]
    freeze = int(max(hms[s0 + L - 1] - hms[s0] for s0, L in zip(starts_.tolist(), run_len.tolist())))
    n_main = sum(1 for it in sim.items if it["stim"]["trial_class"] not in SIDE_CLASSES)
    nominal, expected, upper = estimate(P, len(main), len(practice) + len(closing))
    paused_total = sum(b - a for a, b in sim.pauses)
    inst = hashlib.md5(f"{subject}:{run_seed}".encode()).hexdigest()[:8]
    protocol_snap = dict(P)
    protocol_snap["cb_index"] = cb_index
    meta = {
        "subject_id": subject, "session_id": session, "source": "stimlib", "kind": "protocol", "status": "done",
        "created_ms": start_ms, "updated_ms": int(sim.end_ms) + 40, "seed": run_seed, "consent_tier2": False,
        "cb_group": "", "settings": settings_of(P), "protocol": protocol_snap, "line": "video", "resumed_from": "",
        "n_trials": len(sim.items), "n_rated": sum(1 for it in sim.items if it["status"] == "rated"),
        "fea_rows": int(len(rows["ts"])), "n_bad": sum(1 for it in sim.items if it["quality"] == "bad"),
        "fea_rate_hz": rate, "clock_offset_ms": true_off, "sync_offset_ms": 0, "fea_dim": D, "fea_names": NAMES,
        "fea_columns": FEA_HEADER, "emotion_order": list(cio.CLASS_NAMES), "device": "Meta Quest Pro",
        "pilot": False, "subject_info": subject_info(prof, start_ms),
        "headset": {"app_version": "0.2.202611251730", "instance_ids": [inst], "display_hz": 90.0, "ft_src": "visual",
                    "transport": "usb", "backend_url": "http://127.0.0.1:9500",
                    "os_version": "Android OS 14 / API-34 (UP1A.231005.007.A1/sim)", "device_model": "Oculus Quest Pro",
                    "build_rev": "a19b30b", "dropped_total": 0, "backlog_at_close": 0, "sensor_hz": sensor_hz,
                    "sdk_max_freeze_ms": freeze},
        "fea_rate_measured": rate, "backend_rev": "a19b30b", "forced_checks": [],
        "est_total_s": nominal, "est_expected_s": expected, "est_upper_s": upper,
        "elapsed_s": round((sim.end_ms - start_ms - paused_total) / 1000.0, 1), "lang": P.get("headset_lang", "ja"),
        "preflight_failed": [{"key": "stimulus_release", "ok": False, "level": "warn", "msg": "刺激集未冻结"}],
        "resume_chain": [], "quality_counts": dict(Counter(it["quality"] for it in sim.items if it["quality"])),
        "schema_version": 3, "ended_ms": int(sim.end_ms), "purpose": "formal", "cb_index": cb_index,
        "order_scheme": P.get("order", "balanced"), "stop_reason": "", "stop_note": "", "error": "",
        "resume_gap_s": None, "stimulus_release": P.get("stimulus_release", ""), "unmerged_files": [],
        "write_warnings": [], "n_main": n_main, "n_practice": len(practice), "n_closing": len(closing),
        "fea_sensor_hz": sensor_hz, "backend_dirty": False,
        "playlist": [{"trial": it["trial"], "stimulus_id": it["stim"]["id"], "scene_id": it["stim"]["scene_id"],
                      "scene_name": it["stim"]["scene_name"], "condition": it["stim"]["condition"],
                      "status": it["status"], "attempt": it["attempt"], "fea_cov": it["fea_cov"],
                      "quality": it["quality"], "kind": it["stim"]["kind"], "trial_class": it["stim"]["trial_class"],
                      "onset_src": it["onset_src"], "exposed": int(it["exposed"]), "interrupted": int(it["interrupted"]),
                      "paused_ms": int(it["paused_ms"]), "rating_src": it["rating_src"], "sha": it["stim"]["sha"],
                      "target_emotion": "", "stall_n": 0, "line": "video", "pair_id": it["stim"]["pair_id"],
                      "role": it["stim"]["role"]} for it in sim.items],
        "simulated": True,
        "simulation": {"generator": "DataSet/MyDataSet/simulate_sessions.py", "version": SIM_VERSION,
                       "seed": args.seed, "subject_index": k, "archetype": prof["tag"], "incidents": incidents,
                       "exemplars_per_scene": args.exemplars, "session_index": s_idx,
                       "per_condition": args.per_condition or None,
                       "note": "第 2 张候选全景没有真实视频，sha 为模拟值（sha_simulated）；FEA 由模型合成，见 sim_truth.json"},
    }
    bak = dict(meta, updated_ms=int(sim.end_ms) + 20)
    write_json(os.path.join(out, "meta.json.bak"), bak)
    write_json(os.path.join(out, "meta.json"), meta)

    # 真值
    eps_rows, truth_eps = [], []
    for ep in sim.episodes:
        if not ep.get("truth"):
            continue
        on = ep["t_on"] + (min(c[1] for c in ep["comps"]) if ep["comps"] else 0)
        r = [subject, session, ep.get("trial", 0), ep.get("phase", ""), ep["kind"], ep["emotion"], int(on),
             int(on + ep["rise"]), int(on + ep["rise"] + ep["apex"]), int(on + ep["rise"] + ep["apex"] + ep["decay"]),
             round(float(ep["amp"]), 3), len(ep["comps"]), int(bool(ep.get("laugh"))), ep.get("stimulus_id", ""),
             ep.get("condition", "")]
        eps_rows.append(r)
        truth_eps.append(dict(zip(EPISODE_HEADER, r)))
    eps_rows.sort(key=lambda r: r[6])
    write_csv(os.path.join(out, "sim_episodes.csv"), EPISODE_HEADER, eps_rows)
    truth = {"subject": subject, "session": session, "archetype": prof["tag"],
             "profile": {k_: (v.tolist() if isinstance(v, np.ndarray) else v) for k_, v in prof.items()
                         if k_ not in ("chan_gain", "noise_mult")},
             "trials": [dict({"trial": it["trial"], "stimulus_id": it["stim"]["id"], "scene_id": it["stim"]["scene_id"],
                              "condition": it["stim"]["condition"], "trial_class": it["stim"]["trial_class"],
                              "attempt": it["attempt"], "quality": it["quality"], "onset_ms": int(it["onset_ms"]),
                              "offset_ms": int(it["offset_ms"]), "rating": it.get("rating")}, **(it.get("truth") or {}))
                        for it in sim.judged],
             "posed": [{"onset_ms": int(r["on"]), "offset_ms": int(r["off"]), "emotion": r["emotion"], "rep": r["rep"]}
                       for r in sim.posed],
             "incidents": sim.notes, "gaps": [{"a": int(a), "b": int(b), "why": w} for a, b, w in sim.gaps],
             "fea": {"n_rows": int(len(rows["ts"])), "n_sensor_frames": int(len(T)), **fstats},
             "fields": {"felt_intensity": "实际感受强度 I（0–1）", "expressed_amp": "表达量 A = I × 表达性 × 展示规则",
                        "episodes": "见 sim_episodes.csv：t_on 起始 / apex_start 到顶 / apex_end 开始回落 / t_off 回到静息"}}
    write_json(os.path.join(out, "sim_truth.json"), truth)

    # manifest（与后端 safe_io.write_manifest 同格式；sim_* 不收录）
    if safe_io is not None:
        files = {}
        for name in ("meta.json", "fea.csv", "events.csv", "stimulus.csv", "selfreport.csv", "posed.csv"):
            files[name] = safe_io.file_digest(os.path.join(out, name))
        write_json(os.path.join(out, "manifest.json"), {"created_ms": int(sim.end_ms) + 60, "files": files})
    q = questionnaires(subject, session, prof, rng, start_ms, sim.end_ms) if not s_idx else None
    if q:
        write_json(os.path.join(args.out, subject, "questionnaires.json"), q)

    labels = Counter(r[2] for r in sim.selfreports
                     if next((it for it in sim.judged if it["trial"] == r[6]), {}).get("stim", {}).get("trial_class")
                     == "immersive")
    felt = Counter((it.get("truth") or {}).get("felt_emotion") for it in sim.judged
                   if it["stim"]["trial_class"] == "immersive")
    summ = {"subject": subject, "session": session, "archetype": prof["tag"], "cb_index": cb_index,
            "duration_min": round((sim.end_ms - start_ms) / 60000.0, 1), "fea_rows": int(len(rows["ts"])),
            "fea_hz": rate, "sensor_hz": sensor_hz, "n_items": len(sim.items), "n_main": n_main,
            "quality": dict(Counter(it["quality"] for it in sim.items)), "label7": dict(labels), "felt": dict(felt),
            "n_episodes": len(eps_rows), "incidents": incidents, "warnings": warn,
            "wall_s": round(time.time() - t_wall, 1), "dir": _rel(out)}
    return summ


def _rel(p):
    try:
        return os.path.relpath(p, ROOT)
    except ValueError:                  # 不在同一个盘
        return os.path.abspath(p)


def main():
    cio.utf8_stdout()
    ap = argparse.ArgumentParser(description="生成模拟受试者会话（Capture 格式，v3 会话结构）")
    ap.add_argument("--out", default=os.path.join(HERE, "SimCapture"), help="输出根目录（默认 DataSet/MyDataSet/SimCapture）")
    ap.add_argument("--subjects", type=int, default=3, help="受试者数（默认 3；第 4 名起按 3 个原型加抖动）")
    ap.add_argument("--seed", type=int, default=20261126)
    ap.add_argument("--exemplars", type=int, default=2, choices=(1, 2, 3),
                    help="每个场景用几张候选全景（默认 2：正式试次 40，整场约 60 分钟；1 = 与当前 protocol 相同）")
    ap.add_argument("--stimulus-dir", default=STIM_DIR)
    ap.add_argument("--no-incidents", action="store_true", help="不加意外（失焦 / 追踪断续 / 说话 / 咳嗽 / 笑出声）")
    ap.add_argument("--overwrite", action="store_true", help="删除输出目录里已有的模拟受试者（只删 meta 标了 simulated 的）")
    ap.add_argument("--sessions", type=int, default=1, help="每名受试者的会话数（默认 1；各场共用同一组受试者参数，间隔约 2 天）")
    ap.add_argument("--per-condition", type=int, default=0,
                    help="> 0：每场每个条件随机取 N 个刺激、没看过的优先（= 短流程 sample_per_condition；默认 0 = 全部）")
    args = ap.parse_args()

    cap = os.path.normcase(os.path.abspath(os.path.join(HERE, "Capture")))
    if os.path.normcase(os.path.abspath(args.out)).startswith(cap):
        raise SystemExit("不要把模拟数据写进 Capture/（后端按它算 cb_index / subject_reuse）：换一个 --out")
    os.makedirs(args.out, exist_ok=True)
    for k in range(args.subjects):
        sdir = os.path.join(args.out, f"sim{k + 1:02d}")
        if not os.path.exists(sdir):
            continue
        metas = [os.path.join(sdir, d, "meta.json") for d in os.listdir(sdir) if os.path.isdir(os.path.join(sdir, d))]
        if not args.overwrite:
            raise SystemExit(f"{sdir} 已存在：加 --overwrite 重新生成")
        if not all((read_json(m, {}) or {}).get("simulated") for m in metas):
            raise SystemExit(f"{sdir} 里有不是模拟数据的会话，不删除")
        shutil.rmtree(sdir)
    stim = load_stimuli(args.stimulus_dir, args.exemplars)
    print(f"刺激：正式 {len(stim[2])}（{args.exemplars} 张 / 场景），练习 {len(stim[3])}，结尾 {len(stim[4])}")
    safe_io = load_safe_io()
    summaries = []
    runs = []
    for k in range(args.subjects):
        seen = set()
        for s_idx in range(max(1, args.sessions)):
            runs.append(simulate_subject(k, args, stim, safe_io, s_idx, seen))
    for s in runs:
        summaries.append(s)
        print(f"{s['subject']}（{s['archetype']}）{s['duration_min']} min，FEA {s['fea_rows']} 行 {s['fea_hz']} Hz"
              f"（传感器 {s['sensor_hz']} Hz），试次 {s['n_items']}（正式 {s['n_main']}），质量 {s['quality']}，"
              f"{s['wall_s']} s")
        print(f"    自评 label7 {dict(sorted(s['label7'].items()))}")
        print(f"    实际感受 {dict(sorted(s['felt'].items()))}，表情段 {s['n_episodes']}，意外 {s['incidents'] or '无'}")
        for w in s["warnings"]:
            print(f"    [警告] {w}")
    write_json(os.path.join(args.out, "sim_summary.json"),
               {"generator": "simulate_sessions.py", "version": SIM_VERSION, "seed": args.seed,
                "exemplars": args.exemplars, "subjects": summaries})
    print(f"输出：{_rel(args.out)}")


if __name__ == "__main__":
    main()
