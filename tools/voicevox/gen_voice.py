"""用 VOICEVOX 生成头显语音提示（受试者听到的指导语 / 阶段提示），打进 APK。

台词清单：tools/voicevox/voice_lines.json（每条 key / text / where；{n} 条目按 values 展开）。
输出：QuestProScene/webFaceEmotionRec2/Assets/Resources/Voice/<lang>/<key>.wav + manifest.json
      （Unity 用 Resources.Load<AudioClip>("Voice/<lang>/<key>") 读；后端 use_stimlib/voice.py 读 manifest 里的时长，
      保证表演校准的提示语音不压到 hold 上）。生成后要重新打包 APK（quest.ps1 build / install）才会到头显上。

需要 VOICEVOX 在运行（桌面版启动后引擎在 http://127.0.0.1:50021；只用标准库，不需要装包）。

  python tools/voicevox/gen_voice.py                       # 生成 / 更新（台词、声线、参数都没变的条目跳过）
  python tools/voicevox/gen_voice.py --list                # 列出引擎里的声线（名前/スタイル = id）
  python tools/voicevox/gen_voice.py --dry-run             # 合成全部条目但不写文件：打印每条的读音（カナ）和时长，用来检查读音
  python tools/voicevox/gen_voice.py --speaker "冥鳴ひまり/ノーマル" --force   # 换声线，全部重新生成
  python tools/voicevox/gen_voice.py --only rest,posed_go  # 只重新生成这几条
  python tools/voicevox/gen_voice.py --audition DIR        # 每个候选声线念同一句，写到 DIR 供试听挑选

声线的使用条款各不相同：用到的声线都要在论文 / 发表资料里写明「VOICEVOX:<キャラ名>」（manifest.speaker.credit）。
No.7 只许非商用（学术研究可以）；商用要先联系 No.7 製作委員会。
"""
import argparse
import array
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LINES_PATH = Path(__file__).resolve().parent / "voice_lines.json"
VOICE_ROOT = ROOT / "QuestProScene" / "webFaceEmotionRec2" / "Assets" / "Resources" / "Voice"
UNITY_SCRIPTS = ROOT / "QuestProScene" / "webFaceEmotionRec2" / "Assets" / "Scripts"
KEY_RE = re.compile(r"^[a-z0-9_]+$")
MANIFEST_VERSION = 1
AUDITION_TEXT = "楽にして、正面の十字を見ていてください。次は、喜びの表情です。準備してください。"
AUDITION_SPEAKERS = ["No.7/アナウンス", "No.7/ノーマル", "冥鳴ひまり/ノーマル", "春日部つむぎ/ノーマル",
                     "九州そら/ノーマル", "雨晴はう/ノーマル", "青山龍星/しっとり", "WhiteCUL/ノーマル"]


# ── VOICEVOX ENGINE HTTP ──────────────────────────────────────────
class Engine:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _req(self, method: str, path: str, query: dict | None = None, body: bytes | None = None,
             ctype: str | None = None, timeout: float = 120.0) -> bytes:
        u = self.url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(u, data=body, method=method)
        if ctype:
            req.add_header("Content-Type", ctype)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def version(self) -> str:
        return json.loads(self._req("GET", "/version", timeout=5))

    def speakers(self) -> list:
        return json.loads(self._req("GET", "/speakers", timeout=10))

    def audio_query(self, text: str, speaker: int) -> dict:
        return json.loads(self._req("POST", "/audio_query", {"text": text, "speaker": speaker}))

    def synthesis(self, query: dict, speaker: int) -> bytes:
        return self._req("POST", "/synthesis", {"speaker": speaker},
                         json.dumps(query, ensure_ascii=False).encode("utf-8"), "application/json")


def resolve_speaker(eng: Engine, spec: str, fallbacks: list) -> dict:
    """「名前/スタイル」或数字 id → {name, style, id, uuid}。找不到时依次试 fallbacks。"""
    sp = eng.speakers()
    by_id = {}
    for s in sp:
        for st in s.get("styles") or []:
            by_id[int(st["id"])] = {"name": s["name"], "style": st["name"], "id": int(st["id"]),
                                    "uuid": s.get("speaker_uuid", "")}
    for cand in [spec] + list(fallbacks or []):
        cand = str(cand).strip()
        if cand.isdigit() and int(cand) in by_id:
            return by_id[int(cand)]
        name, _, style = cand.partition("/")
        for v in by_id.values():
            if v["name"] == name and (not style or v["style"] == style):
                if cand != spec:
                    print(f"[警告] 找不到声线 {spec}，改用 {cand}")
                return v
    raise SystemExit(f"找不到声线 {spec}（也没有可用的 fallback）。用 --list 看引擎里有哪些。")


# ── 台词 ─────────────────────────────────────────────────────────
def load_lines(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    out, seen = [], set()
    for ln in cfg.get("lines") or []:
        vals = ln.get("values")
        items = [(ln["key"].replace("{n}", str(v)), ln["text"].replace("{n}", str(v))) for v in vals] if vals \
            else [(ln["key"], ln["text"])]
        for key, text in items:
            if not KEY_RE.match(key):
                raise SystemExit(f"key 只能是小写字母 / 数字 / _：{key}")
            if key in seen:
                raise SystemExit(f"key 重复：{key}")
            if not text.strip():
                raise SystemExit(f"{key} 的 text 是空的")
            seen.add(key)
            out.append({"key": key, "text": text.strip(), "where": ln.get("where", "")})
    cfg["expanded"] = out
    return cfg


def src_hash(text: str, spk: dict, params: dict, norm_db) -> str:
    """这条语音的输入指纹：台词 + 声线 + 合成参数 + 归一化。变了才重新生成（引擎版本不算，换版本用 --force）。"""
    blob = json.dumps({"t": text, "s": [spk["name"], spk["style"], spk["id"]], "p": params, "n": norm_db},
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


# ── WAV ─────────────────────────────────────────────────────────
def wav_info(data: bytes) -> tuple:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()


def normalize_peak(data: bytes, peak_db: float) -> tuple:
    """16-bit PCM 按峰值归一化到 peak_db dBFS（只放大到不削波；本来就更响的也压到同一峰值）。→ (wav bytes, 增益 dB)。"""
    with wave.open(io.BytesIO(data), "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        frames = w.readframes(n)
    if sw != 2:
        return data, 0.0
    a = array.array("h")
    a.frombytes(frames)
    if sys.byteorder != "little":
        a.byteswap()
    peak = max((abs(x) for x in a), default=0)
    if peak <= 0:
        return data, 0.0
    target = 32767 * (10 ** (peak_db / 20.0))
    g = target / peak
    if abs(g - 1.0) < 1e-3:
        return data, 0.0
    a = array.array("h", (max(-32768, min(32767, int(round(x * g)))) for x in a))
    if sys.byteorder != "little":
        a.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(sw)
        w.setframerate(sr)
        w.writeframes(a.tobytes())
    return buf.getvalue(), 20 * math.log10(g)


def synth(eng: Engine, text: str, spk: dict, params: dict) -> tuple:
    """→ (audio_query 结果, wav bytes)。params 覆盖 audio_query 的同名字段。"""
    q = eng.audio_query(text, spk["id"])
    for k, v in (params or {}).items():
        if k in q:
            q[k] = v
    return q, eng.synthesis(q, spk["id"])


# ── Unity 引用检查 ────────────────────────────────────────────────
VOICE_CONST_RE = re.compile(r'public\s+const\s+string\s+\w+\s*=\s*"([a-z0-9_]+)"')


def unity_refs() -> set:
    """VoiceGuide.cs 的 VoiceKeys 常量（StimulusPlayer 只经它们引用语音 key）；以 _ 结尾的是前缀
    （拼上 emotion / 分钟数 / 练习数），不检查。"""
    p = UNITY_SCRIPTS / "Stimulus" / "VoiceGuide.cs"
    if not p.exists():
        return set()
    return {m for m in VOICE_CONST_RE.findall(p.read_text(encoding="utf-8")) if not m.endswith("_")}


# ── 主流程 ───────────────────────────────────────────────────────
def cmd_list(eng: Engine) -> None:
    for s in eng.speakers():
        print(s["name"], "|", ", ".join(f"{st['name']}={st['id']}" for st in s.get("styles") or []))


def cmd_audition(eng: Engine, outdir: Path, text: str, params: dict) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    for spec in AUDITION_SPEAKERS:
        try:
            spk = resolve_speaker(eng, spec, [])
        except SystemExit as e:
            print(f"[跳过] {e}")
            continue
        _q, data = synth(eng, text, spk, params)
        fn = outdir / f"{spk['id']:03d}_{spk['name']}_{spk['style']}.wav".replace("/", "_")
        fn.write_bytes(data)
        ch, sw, sr, n = wav_info(data)
        print(f"{fn.name}  {n / sr:.2f} s")
    print(f"试听文件在 {outdir}")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")          # Windows 控制台默认 GBK，日文假名会报错
    except (AttributeError, OSError):
        pass
    ap = argparse.ArgumentParser(description="用 VOICEVOX 生成头显语音提示")
    ap.add_argument("--engine", default=os.environ.get("VOICEVOX_URL", "http://127.0.0.1:50021"))
    ap.add_argument("--lines", default=str(LINES_PATH))
    ap.add_argument("--speaker", help="「名前/スタイル」或 style id；缺省取 voice_lines.json 的 speaker")
    ap.add_argument("--force", action="store_true", help="全部重新生成")
    ap.add_argument("--only", help="只生成这些 key（逗号分隔）")
    ap.add_argument("--dry-run", action="store_true", help="合成全部条目但不写文件，只打印读音（カナ）和时长")
    ap.add_argument("--list", action="store_true", help="列出引擎里的声线")
    ap.add_argument("--audition", metavar="DIR", help="候选声线各念一句，写到 DIR")
    ap.add_argument("--audition-text", default=AUDITION_TEXT)
    args = ap.parse_args()

    eng = Engine(args.engine)
    try:
        ver = eng.version()
    except (urllib.error.URLError, OSError) as e:
        print(f"连不上 VOICEVOX 引擎 {args.engine}：{e}\n先启动 VOICEVOX（桌面版打开即可），或用 --engine 指定地址。")
        return 2
    if args.list:
        cmd_list(eng)
        return 0

    cfg = load_lines(Path(args.lines))
    params = dict(cfg.get("params") or {})
    if args.audition:
        cmd_audition(eng, Path(args.audition), args.audition_text, params)
        return 0

    lang = cfg.get("lang") or "ja"
    norm_db = cfg.get("normalize_peak_db")
    spk = resolve_speaker(eng, args.speaker or cfg.get("speaker") or "No.7/アナウンス", cfg.get("speaker_fallbacks") or [])
    spk["credit"] = f"VOICEVOX:{spk['name']}"
    outdir = VOICE_ROOT / lang
    man_path = outdir / "manifest.json"
    old = {}
    if man_path.exists():
        try:
            old = json.loads(man_path.read_text(encoding="utf-8")).get("lines") or {}
        except (OSError, ValueError):
            old = {}
    only = {k.strip() for k in (args.only or "").split(",") if k.strip()}
    keys = {ln["key"] for ln in cfg["expanded"]}
    unknown = only - keys
    if unknown:
        print(f"--only 里有清单之外的 key：{', '.join(sorted(unknown))}")
        return 2

    print(f"VOICEVOX {ver} @ {args.engine}  声线 {spk['name']}/{spk['style']}（id {spk['id']}）  {len(keys)} 条 → {outdir}")
    if not args.dry_run:
        outdir.mkdir(parents=True, exist_ok=True)
    lines_out, n_new, n_skip, total = {}, 0, 0, 0.0
    t0 = time.time()
    for ln in cfg["expanded"]:
        key, text = ln["key"], ln["text"]
        h = src_hash(text, spk, params, norm_db)
        wav_path = outdir / f"{key}.wav"
        prev = old.get(key) or {}
        redo = args.force or args.dry_run or (only and key in only) or prev.get("src") != h or not wav_path.exists()
        if only and key not in only:
            redo = False
        if not redo and prev:
            lines_out[key] = {**prev, "where": ln["where"]}
            total += float(prev.get("dur_s") or 0)
            n_skip += 1
            continue
        if not redo and not prev:          # --only 之外、又从没生成过：留空，manifest 里不记
            continue
        q, data = synth(eng, text, spk, params)
        gain = 0.0
        if norm_db is not None:
            data, gain = normalize_peak(data, float(norm_db))
        ch, sw, sr, n = wav_info(data)
        dur = n / float(sr)
        total += dur
        kana = q.get("kana") or ""
        print(f"  {key:22s} {dur:5.2f} s  {kana}")
        if not args.dry_run:
            tmp = wav_path.with_suffix(".wav.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, wav_path)
        lines_out[key] = {"text": text, "kana": kana, "dur_s": round(dur, 3), "sr": sr,
                          "gain_db": round(gain, 2), "sha": hashlib.sha1(data).hexdigest()[:16], "src": h,
                          "engine": ver, "where": ln["where"]}
        n_new += 1

    # 清单里已删掉的条目：删 wav（连同 Unity 的 .meta）
    removed = []
    if not args.dry_run and not only:
        for p in sorted(outdir.glob("*.wav")):
            if p.stem not in keys:
                p.unlink()
                meta = p.with_name(p.name + ".meta")
                if meta.exists():
                    meta.unlink()
                removed.append(p.stem)
        if removed:
            print(f"删掉了清单里已没有的 {len(removed)} 条：{', '.join(removed)}")

    if not args.dry_run:
        # --only 时没重新生成的条目照旧保留
        merged = {k: v for k, v in old.items() if k in keys}
        merged.update(lines_out)
        ordered = {ln["key"]: merged[ln["key"]] for ln in cfg["expanded"] if ln["key"] in merged}
        man = {
            "version": MANIFEST_VERSION, "lang": lang,
            "speaker": spk, "params": params, "normalize_peak_db": norm_db,
            "engine": {"url": args.engine, "version": ver},
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "rev": hashlib.sha1(json.dumps({k: v["sha"] for k, v in ordered.items()}, sort_keys=True)
                                .encode("utf-8")).hexdigest()[:12],
            "lines": ordered,
        }
        tmp = man_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(man, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, man_path)
        missing = sorted(keys - set(ordered))
        if missing:
            print(f"[警告] 还没生成的 key：{', '.join(missing)}")

    refs = unity_refs()
    not_in = sorted(refs - keys)
    if not_in:
        print(f"[警告] Unity 代码引用了清单里没有的语音 key：{', '.join(not_in)}")
    print(f"完成：新生成 {n_new} 条，未变跳过 {n_skip} 条，合计约 {total:.0f} s，用时 {time.time() - t0:.0f} s。"
          f"\n声线署名（写进论文 / 发表资料）：{spk['credit']}")
    if n_new and not args.dry_run:
        print("记得重新打包并安装 APK：powershell -File tools\\quest.ps1 build；powershell -File tools\\quest.ps1 install")
    return 0


if __name__ == "__main__":
    sys.exit(main())
