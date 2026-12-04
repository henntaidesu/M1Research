// VoiceGuide.cs
// 头显语音提示：把受试者看到的指导语 / 阶段提示念出来（VOICEVOX 离线合成，打进 APK）。
// 音频在 Assets/Resources/Voice/<lang>/<key>.wav，由 tools/voicevox/gen_voice.py 按 tools/voicevox/voice_lines.json 生成
// （manifest.json 同目录：台词、读音、时长、声线；后端 use_stimlib/voice.py 读时长）。目前只有 ja（VOICEVOX 只有日语声线），
// zh / en 没有音频，Play 什么都不做。
// 播放：2D AudioSource（不随头部方向变化），一次一段话（若干条 key 首尾相接）；新的一段会打断正在播的。
// 什么时候念什么由 StimulusPlayer.VoiceFor 决定；这里只管加载、排队、播放。
// key 只经下面的 VoiceKeys 常量引用（gen_voice.py 检查这些常量都在台词清单里）。

using System.Collections.Generic;
using UnityEngine;

public static class VoiceKeys
{
    // 指导语（instructions）
    public const string InstrP0Intro = "instr_p0_intro";
    public const string InstrMinPrefix = "instr_min_";         // + 5..120（5 的倍数）
    public const string InstrBreaks = "instr_breaks";
    public const string InstrP0Next = "instr_p0_next";
    public const string InstrP1Look = "instr_p1_look";
    public const string InstrP1Face = "instr_p1_face";
    public const string InstrP1FacePosed = "instr_p1_face_posed";
    public const string InstrP1Talk = "instr_p1_talk";
    public const string InstrP2Intro = "instr_p2_intro";
    public const string InstrP2Valence = "instr_p2_valence";
    public const string InstrP2Arousal = "instr_p2_arousal";
    public const string InstrP2Label = "instr_p2_label";
    public const string InstrP2LabelPick = "instr_p2_label_pick";   // 不给「特になし」时（allow_neutral = false）
    public const string InstrP2Intensity = "instr_p2_intensity";
    public const string InstrP2During = "instr_p2_during";      // 边看边评的开场白（2026-12-04）
    public const string InstrP2Next = "instr_p2_next";          // 边看边评：「決定」で次へ
    public const string InstrP3 = "instr_p3";
    public const string InstrP4Start = "instr_p4_start";
    public const string InstrPracticePrefix = "instr_practice_";   // + 1..5
    public const string CtrlPickup = "ctrl_pickup";
    // 静息 / 注视 / 自评
    public const string Rest = "rest";
    public const string FixPractice = "fix_practice";
    public const string FixClosing = "fix_closing";
    public const string RatingPrompt = "rating_prompt";
    public const string RatingHowto = "rating_howto";
    public const string RatingQuick = "rating_quick";
    // 表演校准
    public const string PosedIntro = "posed_intro";
    public const string PosedNextPrefix = "posed_next_";       // + StimText.EmotionKeys
    public const string PosedGo = "posed_go";
    public const string PosedRelax = "posed_relax";
    // 休息 / 暂停 / 结束
    public const string BreakStart = "break_start";
    public const string BreakSoon = "break_soon";
    public const string BreakExtended = "break_extended";
    public const string PauseWait = "pause_wait";
    public const string PauseSubject = "pause_subject";
    public const string EndDone = "end_done";
    public const string EndStopped = "end_stopped";
    // 单人模式（state.solo，没有实验员在场）：换掉「実験者がまいります」「声をかけて」等说法；读完指导语后的佩戴核对
    public const string InstrP3Solo = "instr_p3_solo";
    public const string BreakExtendedSolo = "break_extended_solo";
    public const string PauseWaitSolo = "pause_wait_solo";
    public const string PauseSubjectSolo = "pause_subject_solo";
    public const string EndDoneSolo = "end_done_solo";
    public const string EndStoppedSolo = "end_stopped_solo";
    public const string EndQuit = "end_quit";             // 受试者按「実験をやめる」退出后的结束语（2026-12-04）
    public const string EndQuitSolo = "end_quit_solo";
    public const string SoloGateWait = "solo_gate_wait";
    public const string SoloGateFit = "solo_gate_fit";
}

public class VoiceGuide
{
    private readonly AudioSource _src;
    private readonly Dictionary<string, AudioClip> _clips = new Dictionary<string, AudioClip>();
    private readonly HashSet<string> _loadedLangs = new HashSet<string>();
    private readonly HashSet<string> _warned = new HashSet<string>();
    private readonly Queue<AudioClip> _queue = new Queue<AudioClip>();
    private const float Gap = 0.12f;            // 同一段话里两条之间的停顿（秒）
    private float _nextAt = -1f;                // 下一条的开始时刻（realtimeSinceStartup；-1 = 没有排队）

    public VoiceGuide(GameObject host, float volume)
    {
        _src = host.AddComponent<AudioSource>();
        _src.playOnAwake = false;
        _src.loop = false;
        _src.spatialBlend = 0f;                 // 2D：不随头部转动、不随距离衰减
        _src.priority = 0;                      // 最高优先级（不会被刺激视频的声音挤掉）
        _src.bypassReverbZones = true;
        _src.bypassEffects = true;
        _src.volume = Mathf.Clamp01(volume);
    }

    public bool Playing => _src.isPlaying || _queue.Count > 0;

    /// <summary>一次性加载某语言的全部语音（Resources.LoadAll；第一次接管时调用，免得念第一句时卡一帧）。</summary>
    public int Preload(string lang)
    {
        lang = NormLang(lang);
        if (_loadedLangs.Contains(lang)) return 0;
        _loadedLangs.Add(lang);
        var all = Resources.LoadAll<AudioClip>("Voice/" + lang);
        foreach (var c in all)
            if (c != null) _clips[lang + "/" + c.name] = c;
        Debug.Log($"[Voice] 已加载 {lang} 语音 {all.Length} 条");
        return all.Length;
    }

    public bool Has(string lang, string key) => Clip(lang, key) != null;

    /// <summary>
    /// 停掉正在念的，按顺序念 keys（缺的 key 跳过，只警告一次）。返回这一段话的总时长（毫秒，含条间停顿）；
    /// 一条都没有时返回 0、什么也不念。
    /// </summary>
    public int Play(string lang, IList<string> keys)
    {
        Stop();
        if (keys == null) return 0;
        float total = 0f;
        foreach (var k in keys)
        {
            var c = Clip(lang, k);
            if (c == null) continue;
            if (_queue.Count > 0) total += Gap;
            _queue.Enqueue(c);
            total += c.length;
        }
        if (_queue.Count == 0) return 0;
        _nextAt = Time.realtimeSinceStartup;
        Tick();
        return Mathf.RoundToInt(total * 1000f);
    }

    public void Stop()
    {
        _queue.Clear();
        _nextAt = -1f;
        if (_src.isPlaying) _src.Stop();
        _src.clip = null;
    }

    /// <summary>每帧调用：上一条念完、过了条间停顿就接着念下一条。</summary>
    public void Tick()
    {
        if (_queue.Count == 0 || _nextAt < 0f) return;
        if (_src.isPlaying) return;
        float now = Time.realtimeSinceStartup;
        if (now < _nextAt) return;
        var c = _queue.Dequeue();
        _src.clip = c;
        _src.Play();
        _nextAt = _queue.Count > 0 ? now + c.length + Gap : -1f;
    }

    private static string NormLang(string lang) => lang == "zh" || lang == "en" ? lang : "ja";

    private AudioClip Clip(string lang, string key)
    {
        if (string.IsNullOrEmpty(key)) return null;
        lang = NormLang(lang);
        string id = lang + "/" + key;
        if (_clips.TryGetValue(id, out var c)) return c;
        c = Resources.Load<AudioClip>("Voice/" + id);
        _clips[id] = c;                          // 没有也记下（null），不再反复去找
        if (c == null && lang == "ja" && _warned.Add(id))
            Debug.LogWarning($"[Voice] 缺少语音 {id}（运行 tools/voicevox/gen_voice.py 后重新打包）");
        return c;
    }
}
