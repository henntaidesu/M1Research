// VideoCore.cs
// SkyboxVideoPresenter / MimicryClipPresenter 共用的视频播放部分：
// VideoPlayer → RenderTexture、可选音轨、onset 判定、暂停 / 拖动、卡顿检测、播完检测。
//
// 声音：stim.audio = true 时 VideoAudioOutputMode.AudioSource（2D，音量 1），否则不出声。
//       音轨设置必须在 Prepare 之前完成。
// RenderTexture：Create 之后先 Blit 成当前灰屏（ctx.Gray），第一帧解出来之前不会露出未初始化的显存（黑 / 花屏）。
//       天空盒（wrapRepeat）的 RT 带 mip、三线性过滤，与图片线（SkyboxImagePresenter）一致，
//       两极附近横向压缩的内容不闪烁（shader 的 tex2Dgrad 给出正确的导数）。
// 首帧：FirstFrame 回调（天空盒视频在这里才把天空盒换成 Rt、收起注视点）与 onset 时间戳在同一个 frameReady 里，
//       受试者看到的第一帧就是 onset；兜底的两条路径（time > 0 / 3 秒超时）也先调 FirstFrame 再确认。
//       Begin 时就处于暂停（网页先暂停）的：保持灰屏，等真正 Play 之后的第一帧。
// onset：Play 之后第一个 frameReady（sendFrameReadyEvents 只在等 onset 时打开，省 CPU）；
//        兜底：Play 之后 time > 0 的第一帧；再兜底：Play 后（未暂停）3 秒还没等到就按当时算（并打 onset_fallback 事件）。
// 卡顿：播放中（未暂停）time 超过 1 秒没前进 → 打一次 video_stall 事件，恢复前进后可再次触发。
// 循环：天空盒视频循环播放，每次回到开头打 video_loop 事件（detail "pos_s=<s>"），循环点的解码卡顿可对照。
// 出错：errorReceived / 准备超时（15 秒，短于后端 20 秒的确认超时）→ 打 video_error 事件（detail = 错误文本），
//       并删除这个缓存文件：5 秒后的重试会重新下载，不会反复读同一个截断 / 损坏的文件。
// 刷新率：应用请求 90 Hz（StimulusPlayer.ApplyDisplayFrequency），24 fps 的视频在 90 Hz 上是 4-4-4-3 的帧节奏
//       （约 6 Hz 的轻微抖动）。目前保持 90 Hz：blendshape 每帧采样，降到 72 Hz 会降低采样率；每批 blendshape 都带 display_hz。

using System.Collections;
using System.Globalization;
using System.IO;
using UnityEngine;
using UnityEngine.Video;

public class VideoCore
{
    public VideoPlayer Vp { get; private set; }
    public RenderTexture Rt { get; private set; }
    public bool Ready { get; private set; }
    public bool Failed { get; private set; }
    public bool Completed { get; private set; }

    /// <summary>第一帧真正出来（或兜底确认 onset）时调用一次；天空盒视频在这里切天空盒。</summary>
    public System.Action FirstFrame;

    private const float PrepareTimeoutS = 15f;        // 短于后端 ack_timeout_s（20 s）
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

    private readonly StimContext _ctx;
    private readonly bool _loop;
    private GameObject _go;
    private bool _ended, _playing, _onsetDone, _awaitFrame, _firstShown, _errorReported;
    private long _frameMs;
    private float _playAt;
    private double _lastT = -1;
    private float _lastAdvanceAt;
    private bool _stallReported;

    public VideoCore(StimContext ctx, bool loop, bool audio)
    {
        _ctx = ctx;
        _loop = loop;
        _go = new GameObject("StimVideo_" + ctx.StimId);
        _go.transform.SetParent(ctx.Root, false);
        Vp = _go.AddComponent<VideoPlayer>();
        Vp.playOnAwake = false;
        Vp.isLooping = loop;              // 天空盒视频：时长由后端控制，文件已按设定时长循环编码，这里再兜底
        Vp.waitForFirstFrame = true;
        Vp.skipOnDrop = true;
        Vp.source = VideoSource.Url;
        Vp.renderMode = VideoRenderMode.RenderTexture;
        if (audio)
        {
            var src = _go.AddComponent<AudioSource>();
            src.playOnAwake = false;
            src.spatialBlend = 0f;
            src.volume = 1f;
            Vp.audioOutputMode = VideoAudioOutputMode.AudioSource;
            Vp.controlledAudioTrackCount = 1;
            Vp.EnableAudioTrack(0, true);
            Vp.SetTargetAudioSource(0, src);
        }
        else Vp.audioOutputMode = VideoAudioOutputMode.None;
        Vp.errorReceived += (s, msg) =>
        {
            Failed = true;
            Debug.LogWarning("[StimPlayer] " + msg);
            ReportError(msg);
            _ctx.Fail("video: " + msg);
        };
        Vp.loopPointReached += s =>
        {
            if (!_loop) Completed = true;
            else if (_onsetDone && !_ended) _ctx.Event("video_loop", "pos_s=" + Vp.time.ToString("0.###", Inv));
        };
        Vp.frameReady += (s, idx) =>
        {
            if (_awaitFrame && _frameMs == 0 && Vp.isPlaying)
            {
                _frameMs = StimNet.NowMs();
                ShowFirstFrame();                    // 与 onset 时间戳同一帧切过去
            }
        };
    }

    // 第一次出错：打 video_error 事件、删掉缓存文件（重试时重新下载）。之后的错误只记日志
    private void ReportError(string msg)
    {
        if (_errorReported) return;
        _errorReported = true;
        _ctx.Event("video_error", msg ?? "");
        string path = _ctx.CachePath;
        if (string.IsNullOrEmpty(path)) return;
        try
        {
            if (File.Exists(path))
            {
                File.Delete(path);
                Debug.Log($"[StimPlayer] 视频出错，删除缓存 {Path.GetFileName(path)}，重试时重新下载");
            }
        }
        catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 删除出错的视频缓存失败：" + e.Message); }
    }

    // 出异常时不置 _firstShown：Tick（LateUpdate）的确认路径会再调一次
    private void ShowFirstFrame()
    {
        if (_firstShown) return;
        try
        {
            FirstFrame?.Invoke();
            _firstShown = true;
        }
        catch (System.Exception e) { Debug.LogException(e); }
    }

    /// <param name="wrapRepeat">天空盒：经度方向环绕，配合 shader 消除接缝；同时带 mip、三线性过滤</param>
    public IEnumerator Prepare(string path, bool wrapRepeat)
    {
        Vp.url = path;
        Vp.Prepare();
        float t0 = Time.realtimeSinceStartup;
        while (!_ended && !Vp.isPrepared && !Failed && Time.realtimeSinceStartup - t0 < PrepareTimeoutS) yield return null;
        if (_ended || Failed) yield break;
        if (!Vp.isPrepared)
        {
            Failed = true;
            ReportError($"prepare timeout {PrepareTimeoutS:0}s");
            _ctx.Fail("video prepare timeout");
            yield break;
        }
        Rt = new RenderTexture((int)Vp.width, (int)Vp.height, 0, RenderTextureFormat.ARGB32);
        Rt.wrapModeU = wrapRepeat ? TextureWrapMode.Repeat : TextureWrapMode.Clamp;
        Rt.wrapModeV = TextureWrapMode.Clamp;
        if (wrapRepeat)
        {
            Rt.useMipMap = true;
            Rt.autoGenerateMips = true;
            Rt.filterMode = FilterMode.Trilinear;
        }
        Rt.Create();
        if (_ctx.Gray != null) Graphics.Blit(_ctx.Gray, Rt);   // 先填成当前灰屏，别露出未初始化的显存
        Vp.targetTexture = Rt;
        Ready = true;
    }

    /// <summary>开始播放（paused = true 时保持灰屏，状态报 paused，onset 等真正开播再算）。</summary>
    public void Start(bool paused)
    {
        if (!Ready) return;
        if (paused) { Vp.Pause(); _playing = false; _ctx.Ack("paused", 0); }
        else Play();
    }

    private void Play()
    {
        if (Completed) return;                       // 不循环的片段播完后不因「取消暂停」重播
        Vp.Play();
        _playing = true;
        _lastAdvanceAt = Time.realtimeSinceStartup;
        _stallReported = false;
        if (!_onsetDone)
        {
            _awaitFrame = true;
            _frameMs = 0;
            _playAt = Time.realtimeSinceStartup;
            Vp.sendFrameReadyEvents = true;
        }
        else _ctx.Ack("playing", 0);
    }

    public void SetPaused(bool paused)
    {
        if (!Ready) return;
        if (paused && Vp.isPlaying) { Vp.Pause(); _playing = false; _ctx.Ack("paused", 0); }
        else if (!paused && !Vp.isPlaying && !Completed) Play();
    }

    public void Seek(float seconds)
    {
        if (!Ready) return;
        Vp.time = seconds;
        if (Completed && Vp.length > 0 && seconds < Vp.length - 0.1) Completed = false;
        _lastAdvanceAt = Time.realtimeSinceStartup;
    }

    public float Position => Ready ? (float)Vp.time : 0f;

    /// <summary>每帧（LateUpdate）：判定 onset、检测卡顿。</summary>
    public void Tick()
    {
        if (!Ready || Failed || _ended) return;
        float now = Time.realtimeSinceStartup;
        if (_awaitFrame && !_onsetDone)
        {
            long ms = 0;
            string src = "";
            if (_frameMs > 0) ms = _frameMs;
            else if (Vp.isPlaying && Vp.time > 0) ms = StimNet.NowMs();
            else if (_playing && now - _playAt > 3f) { ms = StimNet.NowMs(); src = "timeout"; }   // 暂停中不算超时
            if (ms > 0)
            {
                _onsetDone = true;
                _awaitFrame = false;
                Vp.sendFrameReadyEvents = false;
                ShowFirstFrame();
                if (src == "timeout") _ctx.Event("onset_fallback", "no frame 3s after Play");
                _ctx.Ack("playing", ms);
            }
        }
        if (_playing && _onsetDone && !Completed)
        {
            double t = Vp.time;
            if (t != _lastT) { _lastT = t; _lastAdvanceAt = now; _stallReported = false; }
            else if (!_stallReported && now - _lastAdvanceAt > 1f)
            {
                _stallReported = true;
                _ctx.Event("video_stall", "pos_s=" + t.ToString("0.###", Inv));
            }
        }
    }

    public void End()
    {
        if (_ended) return;
        _ended = true;
        Ready = false;
        if (Vp != null && (Vp.isPlaying || Vp.isPrepared)) Vp.Stop();
        if (_go != null) Object.Destroy(_go);
        if (Rt != null) { Rt.Release(); Object.Destroy(Rt); Rt = null; }
    }
}
