// SkyboxVideoPresenter.cs
// kind = skybox_video：360° 视频经 RenderTexture 贴到天空盒（v1 的视频线）。
//
// 与 v1 的区别（契约 v2）：
//   - stim.audio = true 时播放音轨（AudioSource 输出）；默认仍然无声
//   - 回报 playing 的时机从「调用 Play 后立刻」改为「第一帧真正出来」，并带上 onset_headset_ms
// 2026-11-23：
//   - 注视阶段按 upcoming 提前 Prepare（StimulusPlayer.PrepareUpcoming，只解码准备、不 Begin），
//     刺激阶段直接 Begin，不再在 onset 前闪「加载中…」、也没有每个试次长短不一的空档；
//   - Begin 不立刻切天空盒：灰屏和注视点保持到第一帧真正出来（VideoCore.FirstFrame），
//     同一帧切天空盒、收注视点、记 onset，受试者看不到未初始化的 RenderTexture；
//   - 灰屏亮度匹配：用后端给的 spec.luma（该对 still.jpg = 处理后视频第 0 帧的平均亮度，约定 §3），
//     注视 / 自评 / 恢复的灰屏与视频首帧亮度一致；没给（≤ 0）时 LastLuma = -1，退回 grayLevel。

using System.Collections;
using System.IO;
using UnityEngine;

public class SkyboxVideoPresenter : IStimulusPresenter
{
    private StimContext _ctx;
    private StimSpec _spec;
    private VideoCore _video;
    private bool _begun, _wantPaused, _ended;

    public string Kind => StimSpec.KindVideo;
    public bool IsReady => _video != null && _video.Ready;
    public float Position => _video != null ? _video.Position : 0f;
    public bool Completed => false;               // 循环播放，时长由后端控制

    public IEnumerator Prepare(StimSpec spec, StimContext ctx)
    {
        _ctx = ctx;
        _spec = spec;
        yield return ctx.Cache.Ensure(spec, () => _ended);   // 提前准备被丢掉（End）时中止下载，不挡下一个刺激
        if (_ended) yield break;
        string path = ctx.CachePath;
        if (!File.Exists(path))
        {
            ctx.Fail(string.IsNullOrEmpty(ctx.Cache.LastError) ? "download failed" : ctx.Cache.LastError);
            yield break;
        }
        _video = new VideoCore(ctx, loop: true, audio: spec.audio || ctx.VideoAudioDefault);
        _video.FirstFrame = OnFirstFrame;
        yield return _video.Prepare(path, wrapRepeat: true);
    }

    // 第一帧出来：天空盒换成视频、收起注视点（与 onset 同一帧）
    private void OnFirstFrame()
    {
        if (_ended || _video == null || _video.Rt == null) return;
        _ctx.SetSky(_video.Rt);
        _ctx.Visible();
    }

    public void Begin()
    {
        if (!IsReady || _begun) return;
        _begun = true;
        _ctx.SetLastLuma(_spec != null && _spec.luma > 0f ? Mathf.Clamp01(_spec.luma) : -1f);
        _ctx.FaceSubject();
        _video.Start(_wantPaused);
    }

    public void Tick(float tSinceOnset) { if (_begun) _video.Tick(); }

    public void SetPaused(bool paused)
    {
        if (!_begun) { _wantPaused = paused; return; }   // Begin 之前：记下来，开播时照办
        _video.SetPaused(paused);
    }

    public void Seek(float seconds) { if (_begun) _video.Seek(seconds); }

    public void End()
    {
        _ended = true;
        _video?.End();
    }
}
