// AssetCache.cs
// 刺激素材的本地缓存（从 StimulusPlayer 原样搬出）。
//
// 刺激先下载到 persistentDataPath/stimcache/<id>_<sha>.<ext> 再播放（外网下视频几十 MB，
// 不能边下边播）。后端给出 prefetch 列表，空闲时按顺序预下载；sha 变了自动重新下载。
// 同一时刻只有一个下载；当前要播的刺激（Ensure）优先：
//   - 预缓存让路（Loading 期间 PrefetchLoop 不开新下载）；
//   - 正在下的是**别的刺激的预缓存**时直接 Abort 掉它（以前要等它下完，900 s 超时，
//     等不及后端 20 s 的确认超时，试次就记成 not_shown / bad）。被中止的那个之后由 PrefetchLoop 重新下。
// 错误分开记：LastError / OnError 只报当前刺激（Ensure）的下载失败，预缓存失败只进 PrefetchError
// 和日志，免得 status.error 写成别的刺激的错误。
// 后端 failover 切换时（旧地址失效），发往旧地址的下载不会自己改道，900 s 超时内会一直占着唯一的下载位：
// StimulusPlayer 调 AbortForBackendSwitch 中止它。预缓存之后由 PrefetchLoop 走新地址重下；
// 当前刺激的下载由 Ensure 立刻走新地址重下（最多 3 次）。
// scene 类刺激打包在 APK 里，没有 url，不走这里。

using System.Collections;
using System.Collections.Generic;
using System.IO;
using UnityEngine;
using UnityEngine.Networking;

public class AssetCache
{
    private readonly string _dir;
    private readonly HashSet<string> _cached = new HashSet<string>();
    private string _downloadingId = "";
    private bool _downloadingIsPrefetch;
    private UnityWebRequest _req;                     // 正在进行的下载（为了能 Abort）
    private string _reqBase = "";                     // 这次下载用的后端地址
    private string _abortReason = "";                 // 非空 = 我们主动 Abort 的（让路 / 后端切换），不算下载失败
    private bool _abortForSwitch;                     // 这次 Abort 是因为后端切换
    private bool _lastAbortedForSwitch;               // 最近一次 Download 是不是被后端切换中止的（Ensure 据此重下）
    private const int CurrentDownloadAttempts = 3;    // 当前刺激因后端切换被中止时最多下几次

    /// <summary>当前要播的刺激正在等下载：预缓存暂停。</summary>
    public bool Loading { get; private set; }

    /// <summary>最近一次**当前刺激**下载失败的原因（也通过 OnError 交给播放器写进 status.error）。每次 Ensure 开始时清空。</summary>
    public string LastError { get; private set; } = "";
    public System.Action<string> OnError;

    /// <summary>最近一次预缓存下载失败的原因（只记日志，不进 status.error）。</summary>
    public string PrefetchError { get; private set; } = "";

    public IEnumerable<string> CachedIds => _cached;

    public AssetCache(string dir)
    {
        _dir = dir;
        Directory.CreateDirectory(_dir);
    }

    public string PathFor(StimSpec s)
    {
        string ext = s.media == "video" ? ".mp4" : ".jpg";
        string safe = s.id.Replace(":", "_").Replace("/", "_");
        string sha = string.IsNullOrEmpty(s.sha) ? "nosha" : s.sha;
        return Path.Combine(_dir, safe + "_" + sha + ext);
    }

    public bool IsCached(StimSpec s, string path)
    {
        bool ok = File.Exists(path) && new FileInfo(path).Length > 0;
        if (ok) _cached.Add(s.id);
        return ok;
    }

    public bool IsCached(StimSpec s) => IsCached(s, PathFor(s));

    /// <summary>
    /// 确保当前要播的刺激已在本地：别的刺激的预缓存正在下就中止它；同一个刺激正在预缓存就等它，
    /// 它失败了再按当前刺激重下一次；没有就直接下载。
    /// 结束后看 File.Exists(PathFor(s)) 判断成败，失败原因在 LastError。
    /// </summary>
    public IEnumerator Ensure(StimSpec s)
    {
        string path = PathFor(s);
        Loading = true;                                  // 预缓存让路给当前要播的刺激
        LastError = "";
        if (!IsCached(s, path))
        {
            if (!string.IsNullOrEmpty(_downloadingId) && _downloadingId != s.id && _downloadingIsPrefetch && _req != null)
            {
                Debug.Log($"[StimPlayer] 当前刺激 {s.id} 优先：中止预缓存 {_downloadingId}");
                _abortReason = "让路给当前刺激";
                _req.Abort();
            }
            while (!string.IsNullOrEmpty(_downloadingId) && _downloadingId != s.id) yield return null;
            if (!IsCached(s, path))
            {
                if (_downloadingId == s.id) { while (_downloadingId == s.id) yield return null; }
                for (int i = 0; i < CurrentDownloadAttempts && !IsCached(s, path); i++)
                {
                    yield return Download(s, path, false);
                    if (!_lastAbortedForSwitch) break;       // 只有「后端切换中止」才立刻走新地址重下；真失败交给播放器
                }
            }
        }
        Loading = false;
    }

    /// <summary>
    /// 后端 failover 切换时由 StimulusPlayer 调用：正在下载、且用的是 oldBase 的那个下载（预缓存或当前刺激）直接中止。
    /// 预缓存之后由 PrefetchLoop 走新地址重下，当前刺激由 Ensure 立刻重下。返回是否中止了一个下载。
    /// </summary>
    public bool AbortForBackendSwitch(string oldBase)
    {
        if (_req == null || string.IsNullOrEmpty(_downloadingId)) return false;
        string b = (oldBase ?? "").Trim().TrimEnd('/');
        if (_reqBase != b) return false;
        Debug.Log($"[StimPlayer] 后端地址切换：中止发往 {b} 的{(_downloadingIsPrefetch ? "预缓存" : "当前刺激")}下载 {_downloadingId}");
        _abortReason = "后端地址切换";
        _abortForSwitch = true;
        try { _req.Abort(); }
        catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 中止下载失败：" + e.Message); return false; }
        return true;
    }

    private IEnumerator Download(StimSpec s, string path, bool prefetch)
    {
        _downloadingId = s.id;
        _downloadingIsPrefetch = prefetch;
        _abortReason = "";
        _abortForSwitch = false;
        _lastAbortedForSwitch = false;
        string tmp = path + ".part";
        _reqBase = BackendConfig.BaseUrl;
        using (var req = new UnityWebRequest(_reqBase + s.url, "GET"))
        {
            req.downloadHandler = new DownloadHandlerFile(tmp) { removeFileOnAbort = true };
            req.timeout = 900;
            _req = req;
            yield return req.SendWebRequest();
            _req = null;
            if (req.result == UnityWebRequest.Result.Success)
            {
                try
                {
                    if (File.Exists(path)) File.Delete(path);
                    File.Move(tmp, path);
                    _cached.Add(s.id);
                    Debug.Log($"[StimPlayer] 已缓存 {s.id}");
                }
                catch (System.Exception e)
                {
                    ReportError(s.id, prefetch, "save: " + e.Message);
                }
            }
            else if (_abortReason.Length > 0)
            {
                _lastAbortedForSwitch = _abortForSwitch;
                Debug.Log(prefetch ? $"[StimPlayer] 预缓存 {s.id} 已中止（{_abortReason}），稍后重下"
                                   : $"[StimPlayer] 当前刺激 {s.id} 的下载已中止（{_abortReason}），走新地址重下");
            }
            else ReportError(s.id, prefetch, req.error);
        }
        _abortReason = "";
        _abortForSwitch = false;
        _reqBase = "";
        _downloadingId = "";
        _downloadingIsPrefetch = false;
    }

    private void ReportError(string id, bool prefetch, string why)
    {
        string msg = $"download {id}: {why}";
        if (prefetch)
        {
            PrefetchError = msg;
            Debug.LogWarning("[StimPlayer] 预缓存失败 " + msg);
            return;
        }
        LastError = msg;
        OnError?.Invoke(LastError);
        Debug.LogWarning("[StimPlayer] " + LastError);
    }

    /// <summary>空闲时按后端 prefetch 顺序预下载，一次一个。没有 url 的（scene）跳过。</summary>
    public IEnumerator PrefetchLoop(System.Func<StimSpec[]> list)
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            var l = list();
            if (l != null && string.IsNullOrEmpty(_downloadingId) && !Loading)
            {
                foreach (var s in l)
                {
                    if (!StimSpec.Has(s) || !s.HasMedia) continue;
                    string p = PathFor(s);
                    if (IsCached(s, p)) continue;
                    yield return Download(s, p, true);
                    break;
                }
            }
            yield return wait;
        }
    }
}
