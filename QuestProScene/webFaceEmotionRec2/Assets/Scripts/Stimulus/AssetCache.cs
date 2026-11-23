// AssetCache.cs
// 刺激素材的本地缓存（从 StimulusPlayer 原样搬出）。
//
// 刺激先下载到 persistentDataPath/stimcache/<id>_<sha>.<ext> 再播放（外网下视频几十 MB，
// 不能边下边播）。后端给出 prefetch 列表，空闲时按顺序预下载；sha 变了自动重新下载。
// 「已缓存」只看磁盘：当前 sha 的文件存在且长度 > 0（IsCached）。以前另记一个只增不删的 id 集合，
// 刺激原地重新生成（sha 变了）后仍报「已缓存」，开始前检查放行、到 onset 才下载（2026-11-23 去掉）。
// 新 sha 下载成功后删掉同一 id 的旧 sha 文件（正被呈现器用着的跳过，见 InUse），磁盘不再越积越多。
// 同一时刻只有一个下载；当前要播的刺激（Ensure）优先：
//   - 预缓存让路（有 Ensure 在进行时 PrefetchLoop 不开新下载）；
//   - 正在下的是**别的刺激的预缓存**时直接 Abort 掉它（以前要等它下完，900 s 超时，
//     等不及后端 20 s 的确认超时，试次就记成 not_shown / bad）。被中止的那个之后由 PrefetchLoop 重新下；
//   - Ensure 可带 cancelled：调用方不再需要（注视阶段提前准备的视频被丢掉）时中止它自己发起的下载。
// 预缓存失败按 id@sha 退避（10 s → 30 s → 之后每次 60 s），退避期内先下列表里后面的，
// 一个一直失败的文件不再卡住整张列表（以前每秒重试同一个）。
// 错误分开记：LastError / OnError 只报当前刺激（Ensure）的下载失败；预缓存失败进 PrefetchError
// （格式 "download <id>: <原因>"，随状态回报 prefetch_error 上报，该 id 之后下载成功即清空）和日志。
// CurrentId / Progress 是正在进行的下载（状态回报 dl_id / dl_progress）。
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
    private string _downloadingId = "";
    private bool _downloadingIsPrefetch;
    private UnityWebRequest _req;                     // 正在进行的下载（为了能 Abort）
    private string _reqBase = "";                     // 这次下载用的后端地址
    private string _abortReason = "";                 // 非空 = 我们主动 Abort 的（让路 / 后端切换），不算下载失败
    private bool _abortForSwitch;                     // 这次 Abort 是因为后端切换
    private bool _lastAbortedForSwitch;               // 最近一次 Download 是不是被后端切换中止的（Ensure 据此重下）
    private bool _lastFailed;                         // 最近一次 Download 是真失败（不含主动中止）
    private int _ensuring;                            // 正在进行的 Ensure 个数（> 0 时预缓存让路）
    private const int CurrentDownloadAttempts = 3;    // 当前刺激因后端切换被中止时最多下几次

    // 预缓存失败退避（键 id@sha）：第 1 次失败 10 s、第 2 次 30 s、之后每次 60 s 后再试
    private static readonly float[] RetryBackoff = { 10f, 30f, 60f };
    private readonly Dictionary<string, float> _retryAt = new Dictionary<string, float>();
    private readonly Dictionary<string, int> _fails = new Dictionary<string, int>();
    private string _prefetchErrorId = "";

    /// <summary>当前要播（或注视阶段提前准备）的刺激正在等下载：预缓存暂停。</summary>
    public bool Loading => _ensuring > 0;

    /// <summary>最近一次**当前刺激**下载失败的原因（也通过 OnError 交给播放器写进 status.error）。每次 Ensure 开始时清空。</summary>
    public string LastError { get; private set; } = "";

    /// <summary>(stimId, message)：Ensure 的下载失败。播放器只把当前刺激的写进 status.error。</summary>
    public System.Action<string, string> OnError;

    /// <summary>最近一次预缓存下载失败，"download &lt;id&gt;: &lt;原因&gt;"；该 id 之后下载成功即清空。</summary>
    public string PrefetchError { get; private set; } = "";

    /// <summary>正在下载的刺激 id（预缓存或当前刺激）；没有为 ""。</summary>
    public string CurrentId => _downloadingId ?? "";

    /// <summary>正在进行的下载的进度 0..1（UnityWebRequest.downloadProgress）；没有下载 / 未知为 -1。</summary>
    public float Progress
    {
        get
        {
            if (_req == null || string.IsNullOrEmpty(_downloadingId)) return -1f;
            float p = _req.downloadProgress;
            return float.IsNaN(p) || p < 0f ? -1f : Mathf.Min(1f, p);
        }
    }

    /// <summary>该缓存文件正被呈现器使用（StimulusPlayer 填）：清理旧 sha 文件时跳过。</summary>
    public System.Func<string, bool> InUse;

    public AssetCache(string dir)
    {
        _dir = dir;
        Directory.CreateDirectory(_dir);
    }

    private static string SafeId(StimSpec s) => (s.id ?? "").Replace(":", "_").Replace("/", "_");
    private static string Ext(StimSpec s) => s.media == "video" ? ".mp4" : ".jpg";
    private static string Key(StimSpec s) => (s.id ?? "") + "@" + (s.sha ?? "");

    public string PathFor(StimSpec s)
    {
        string sha = string.IsNullOrEmpty(s.sha) ? "nosha" : s.sha;
        return Path.Combine(_dir, SafeId(s) + "_" + sha + Ext(s));
    }

    /// <summary>当前 sha 的文件在磁盘上（存在且长度 &gt; 0）。</summary>
    public bool IsCached(StimSpec s, string path)
    {
        try
        {
            var fi = new FileInfo(path);                 // 一次 stat（状态回报每次都要对整张 prefetch 列表查一遍）
            return fi.Exists && fi.Length > 0;
        }
        catch (System.Exception) { return false; }
    }

    public bool IsCached(StimSpec s) => IsCached(s, PathFor(s));

    /// <summary>
    /// 确保要播的刺激已在本地：别的刺激的预缓存正在下就中止它；同一个刺激正在预缓存就等它，
    /// 它失败了再按当前刺激重下一次；没有就直接下载。
    /// 结束后看 File.Exists(PathFor(s)) 判断成败，失败原因在 LastError。
    /// </summary>
    /// <param name="cancelled">返回 true = 调用方已不需要（如注视阶段提前准备的视频被丢掉）：
    /// 不再等待，自己发起的下载也中止，免得占着唯一的下载位挡住下一个刺激</param>
    public IEnumerator Ensure(StimSpec s, System.Func<bool> cancelled = null)
    {
        string path = PathFor(s);
        _ensuring++;                                     // 预缓存让路
        LastError = "";
        int attempts = 0;
        while (!IsCached(s, path) && attempts < CurrentDownloadAttempts)
        {
            if (cancelled != null && cancelled()) break;
            if (string.IsNullOrEmpty(_downloadingId))
            {
                attempts++;
                yield return Download(s, path, false, cancelled);
                if (!_lastAbortedForSwitch) break;       // 只有「后端切换中止」才立刻走新地址重下；真失败交给播放器
                continue;
            }
            // 别的刺激的预缓存在下：中止它（每个请求只中止一次）；当前刺激的下载 / 同一刺激的预缓存：等它下完
            if (_downloadingId != s.id && _downloadingIsPrefetch && _req != null && _abortReason.Length == 0)
            {
                Debug.Log($"[StimPlayer] 刺激 {s.id} 优先：中止预缓存 {_downloadingId}");
                _abortReason = "让路给当前刺激";
                _req.Abort();
            }
            yield return null;
        }
        _ensuring = Mathf.Max(0, _ensuring - 1);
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

    private IEnumerator Download(StimSpec s, string path, bool prefetch, System.Func<bool> cancelled = null)
    {
        _downloadingId = s.id;
        _downloadingIsPrefetch = prefetch;
        _abortReason = "";
        _abortForSwitch = false;
        _lastAbortedForSwitch = false;
        _lastFailed = false;
        string tmp = path + ".part";
        _reqBase = BackendConfig.BaseUrl;
        using (var req = new UnityWebRequest(_reqBase + s.url, "GET"))
        {
            req.downloadHandler = new DownloadHandlerFile(tmp) { removeFileOnAbort = true };
            req.timeout = 900;
            _req = req;
            var op = req.SendWebRequest();
            while (!op.isDone)
            {
                if (cancelled != null && _abortReason.Length == 0 && cancelled())
                {
                    _abortReason = "刺激已不需要";
                    try { req.Abort(); }
                    catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 中止下载失败：" + e.Message); }
                }
                yield return null;
            }
            _req = null;
            if (req.result == UnityWebRequest.Result.Success)
            {
                bool saved = false;
                try
                {
                    if (File.Exists(path)) File.Delete(path);
                    File.Move(tmp, path);
                    saved = true;
                    Debug.Log($"[StimPlayer] 已缓存 {s.id}（sha {s.sha}）");
                }
                catch (System.Exception e)
                {
                    _lastFailed = true;
                    ReportError(s.id, prefetch, "save: " + e.Message);
                }
                if (saved)
                {
                    ClearFailure(s);
                    PruneOld(s, path);
                }
            }
            else if (_abortReason.Length > 0)
            {
                _lastAbortedForSwitch = _abortForSwitch;
                Debug.Log(prefetch ? $"[StimPlayer] 预缓存 {s.id} 已中止（{_abortReason}），稍后重下"
                                   : $"[StimPlayer] 刺激 {s.id} 的下载已中止（{_abortReason}）" + (_abortForSwitch ? "，走新地址重下" : ""));
            }
            else
            {
                _lastFailed = true;
                ReportError(s.id, prefetch, req.error);
            }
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
            _prefetchErrorId = id;
            Debug.LogWarning("[StimPlayer] 预缓存失败 " + msg);
            return;
        }
        LastError = msg;
        OnError?.Invoke(id, LastError);
        Debug.LogWarning("[StimPlayer] " + LastError);
    }

    private void NoteFailure(StimSpec s)
    {
        string k = Key(s);
        _fails.TryGetValue(k, out int n);
        n++;
        _fails[k] = n;
        float d = RetryBackoff[Mathf.Min(n, RetryBackoff.Length) - 1];
        _retryAt[k] = Time.realtimeSinceStartup + d;
        Debug.Log($"[StimPlayer] 预缓存 {s.id} 第 {n} 次失败，{d:0} 秒后再试；先下列表里后面的");
    }

    private void ClearFailure(StimSpec s)
    {
        string k = Key(s);
        _fails.Remove(k);
        _retryAt.Remove(k);
        if (_prefetchErrorId == s.id)
        {
            PrefetchError = "";
            _prefetchErrorId = "";
        }
    }

    // 新 sha 下载成功：删掉同一 id 的其它 sha 文件（<safe-id>_<sha>.<ext>）。
    // 中间段带 '_' 的是别的 id（如 <safe-id>_x_<sha>），不碰；正被呈现器用着的也不碰。
    private void PruneOld(StimSpec s, string keep)
    {
        string safe = SafeId(s), ext = Ext(s);
        string keepName = Path.GetFileName(keep);
        string[] files;
        try { files = Directory.GetFiles(_dir, safe + "_*" + ext); }
        catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 列缓存目录失败：" + e.Message); return; }
        int n = 0;
        foreach (var f in files)
        {
            string name = Path.GetFileName(f);
            if (name == keepName || !name.StartsWith(safe + "_", System.StringComparison.Ordinal)
                || !name.EndsWith(ext, System.StringComparison.Ordinal)
                || name.Length <= safe.Length + 1 + ext.Length) continue;
            string mid = name.Substring(safe.Length + 1, name.Length - safe.Length - 1 - ext.Length);
            if (mid.IndexOf('_') >= 0 || mid.IndexOf('.') >= 0) continue;
            if (InUse != null && InUse(f)) continue;
            try { File.Delete(f); n++; }
            catch (System.Exception e) { Debug.LogWarning($"[StimPlayer] 删除旧缓存 {name} 失败：{e.Message}"); }
        }
        if (n > 0) Debug.Log($"[StimPlayer] {s.id} 换了新 sha，删除旧缓存文件 {n} 个");
    }

    /// <summary>
    /// 空闲时按后端 prefetch 顺序预下载，一次一个。没有 url 的（scene）跳过。
    /// 失败的按 id@sha 退避，退避期内跳过它先下后面的。
    /// </summary>
    public IEnumerator PrefetchLoop(System.Func<StimSpec[]> list)
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            bool tried = false;
            var l = list();
            if (l != null && string.IsNullOrEmpty(_downloadingId) && !Loading)
            {
                float now = Time.realtimeSinceStartup;
                foreach (var s in l)
                {
                    if (!StimSpec.Has(s) || !s.HasMedia) continue;
                    string p = PathFor(s);
                    if (IsCached(s, p)) continue;
                    if (_retryAt.TryGetValue(Key(s), out float at) && now < at) continue;
                    yield return Download(s, p, true);
                    if (_lastFailed) NoteFailure(s);
                    tried = true;
                    break;
                }
            }
            // 刚下完一个：下一帧接着看列表（不用每个文件之间都空等 1 秒）；没事可做就等 1 秒
            if (tried) yield return null;
            else yield return wait;
        }
    }
}
