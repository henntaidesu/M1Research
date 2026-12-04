"""头显语音提示（2026-12-03）：后端这边只读语音清单的时长，不放音频。

音频由 tools/voicevox/gen_voice.py 用 VOICEVOX 合成，打进 APK（Unity Assets/Resources/Voice/<lang>/<key>.wav）；
同目录的 manifest.json 记着每条的台词、读音、时长和声线。头显什么时候念什么见 StimulusPlayer.VoiceFor。

后端要它做两件事：
  1. 表演校准的提示不能压到 hold 上：开启语音时，posed_ready 至少要念完「次は X の表情です。準備してください」，
     posed_intro 至少要念完说明。phase_min_s 给出这两个阶段按语音需要的最短时长（语音时长 + PAD_S），
     playback / protocol 取 max(设定值, 它)：设定值更长时照旧；posed_lead_s = 0（不显示准备）/ posed_intro_s = 0（不显示说明）
     时不延长（那时本来就不念）。
  2. 记下本场用的是哪一版语音（manifest 的 rev / 声线 / 署名）→ meta.json 的 voice。

只有 lang = ja 有音频（VOICEVOX 只有日语声线）；zh / en 时一律当作没有语音。清单不存在（还没生成）也一样。
注意：这里读的是仓库里的清单；头显上装的是打包那一刻的音频。改了台词重新生成后，要重新打包安装 APK 两边才一致。
"""
import json
import os
import threading

from .. import config

VOICE_DIR = config.ROOT / "QuestProScene" / "webFaceEmotionRec2" / "Assets" / "Resources" / "Voice"
PAD_S = 0.3                     # 念完之后再留一点（头显轮询 0.3 s 一次，切阶段本来就晚一点）
EMOTIONS = ("angry", "disgust", "fear", "happy", "neutral", "sad", "surprise")
_LOCK = threading.Lock()
_cache: dict = {}               # lang → (key, manifest dict)


def manifest(lang: str) -> dict:
    """语言 lang 的语音清单（manifest.json）；没有 / 读不了为 {}。按 mtime / size 缓存。"""
    lang = str(lang or "").strip().lower()
    if lang != "ja":
        return {}
    path = VOICE_DIR / lang / "manifest.json"
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _LOCK:
        hit = _cache.get(lang)
        if hit and hit[0] == key:
            return hit[1]
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(m, dict):
            m = {}
    except (OSError, ValueError):
        m = {}
    with _LOCK:
        _cache[lang] = (key, m)
    return m


def durations(lang: str) -> dict:
    """{key: 秒}。"""
    out = {}
    for k, v in ((manifest(lang).get("lines") or {}).items()):
        try:
            out[k] = float((v or {}).get("dur_s") or 0)
        except (TypeError, ValueError):
            continue
    return out


def phase_min_s(lang: str, enabled: bool) -> dict:
    """开启语音时各阶段按语音需要的最短时长 {posed_intro: s, posed_ready: s}；没有语音时为 {}。
    posed_ready 取 7 类里最长的一条（每段准备时间相同，免得不同表情的准备时间不一样）。"""
    if not enabled:
        return {}
    d = durations(lang)
    if not d:
        return {}
    out = {}
    if d.get("posed_intro"):
        out["posed_intro"] = round(d["posed_intro"] + PAD_S, 2)
    ready = [d[f"posed_next_{e}"] for e in EMOTIONS if d.get(f"posed_next_{e}")]
    if ready:
        out["posed_ready"] = round(max(ready) + PAD_S, 2)
    return out


def effective_posed(p: dict) -> tuple:
    """流程 / 本场设置 p → (posed_intro_s, posed_lead_s) 实际用的值：开启语音（headset_voice，缺省 True）且
    设定值 > 0 时，取 max(设定值, 语音需要的最短时长)。"""
    intro = float(p.get("posed_intro_s") or 0)
    lead = float(p.get("posed_lead_s") or 0)
    need = phase_min_s(p.get("headset_lang") or "ja", bool(p.get("headset_voice", True)))
    if intro > 0 and need.get("posed_intro"):
        intro = max(intro, need["posed_intro"])
    if lead > 0 and need.get("posed_ready"):
        lead = max(lead, need["posed_ready"])
    return intro, lead


def info(lang: str, enabled: bool) -> dict:
    """meta.json 的 voice：{enabled, lang, available, rev, speaker, credit, n, total_s, min_s}。"""
    m = manifest(lang)
    lines = m.get("lines") or {}
    spk = m.get("speaker") or {}
    return {
        "enabled": bool(enabled), "lang": lang, "available": bool(lines),
        "rev": m.get("rev", ""), "speaker": f"{spk.get('name', '')}/{spk.get('style', '')}" if spk else "",
        "credit": spk.get("credit", ""), "engine": (m.get("engine") or {}).get("version", ""),
        "n": len(lines), "total_s": round(sum(float((v or {}).get("dur_s") or 0) for v in lines.values()), 1),
        "min_s": phase_min_s(lang, enabled),
    }
