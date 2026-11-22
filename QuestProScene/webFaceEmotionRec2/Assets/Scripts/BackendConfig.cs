// BackendConfig.cs
// 后端地址的**唯一真源**。以前 4 个脚本各写死一份 http://127.0.0.1:9501，
// 那个地址只在 adb 反向隧道下成立；改成外网部署后必须换成服务器的公网地址，
// 分散写死就会漏改，所以集中到这里。
//
// 为什么是 9500 而不是 9501：对外只开放 9500（网页端口），后端 9501 不暴露。
// Vite 已经把 /api、/ws、/health 反代到 9501，而头显要的路径全在 /api 下，
// 所以填 9500 就能到后端。
//
// ── 覆盖地址（接口约定 2026-11-22 §1.2），优先级从高到低 ──
//   1. 启动 intent extra `backend_url`：
//        adb shell am start -S -n com.DefaultCompany.webFaceEmotionRec2/com.unity3d.player.UnityPlayerActivity \
//            --es backend_url http://127.0.0.1:9500
//      读到后写进 PlayerPrefs BackendBaseUrl（之后从头显菜单直接启动也沿用）；值为 default 时清除覆盖。
//      必须带 -S：Activity 是 singleTask，不先杀进程的话新 intent 走 onNewIntent，getIntent() 还是旧的。
//   2. 文件 Application.persistentDataPath/backend_url.txt 的第一行
//      （adb push 到 /sdcard/Android/data/<包名>/files/backend_url.txt）。
//   3. PlayerPrefs BackendBaseUrl。
//   4. 默认 DefaultBaseUrl。
// 显式设置的回环地址（127.0.0.1 / localhost，配合 adb reverse 走 USB）是合法的；
// Resolve(field) 的回环过滤只作用于场景序列化字段，这一点不变。
//
// ── 自动切换（failover）──
// 候选 = [覆盖地址（若有）, 默认地址]，去重。BaseUrl 返回当前活动地址，所有请求（StimNet、AssetCache、
// 轮询）都走它，切换对调用方透明。StimulusPlayer 每次轮询后调 ReportPoll；连续 8 次失败（约 3 秒）
// 或 5 秒内没有一次成功，就切到下一个候选并写日志。在备用地址上时，ProbeLoop 每 30 秒试一次首选地址，
// 通了就切回去。
// 「5 秒没有成功」只在这 5 秒里**确实有轮询失败**时才算数，而且挂起 / 卡顿之后重新计时：
// realtimeSinceStartup 在应用暂停（摘下头显休眠）时照样走，恢复后第一轮轮询还没回来，
// 光看时间差就会误判超时、白白切到备用地址再等 30 秒才回来（审查意见）。
// 所以 StimulusPlayer 在 OnApplicationPause(false) / OnApplicationFocus(true) 时调 NotifyResumed()，
// Tick 自己也检查两次调用之间的间隔（>3 秒 = 主线程被挂起或卡住过），两种情况都重开计时窗口。
// 切换之后，已经发往旧地址的请求不会自己改道：LastSwitchFromFailure 为 true（旧地址失效）时，
// StimulusPlayer 会中止可以安全重发的在途请求（FEA 批次、状态回报、刺激下载）让它们走新地址。
//
// Transport：活动地址的主机是 127.0.0.1 / localhost 时为 usb（adb reverse 隧道），否则为 wifi。

using System.Collections;
using System.Collections.Generic;
using System.IO;
using UnityEngine;
using UnityEngine.Networking;

public static class BackendConfig
{
    /// <summary>打包时的默认后端地址（服务器公网地址 + 网页端口）。</summary>
    public const string DefaultBaseUrl = "http://nas.makurochan.com:9500";

    private const string PrefKey = "BackendBaseUrl";
    private const string IntentExtra = "backend_url";
    private const string FileName = "backend_url.txt";

    private const int FailoverConsecutiveFails = 8;      // 连续失败次数
    private const float FailoverNoSuccessSeconds = 5f;   // 多久没有一次成功
    private const float ProbePreferredSeconds = 30f;     // 在备用地址上多久试一次首选地址
    private const float TickGapResetSeconds = 3f;        // Tick 两次调用间隔超过这么久 = 挂起 / 卡顿过，重开计时窗口

    private static bool _inited;
    private static bool _intentRead;                     // 启动 intent 每个进程只读一次
    private static string _intentUrl = "";               // 本次启动 intent 带来的地址（最高优先级）
    private static readonly List<string> _candidates = new List<string>();
    private static int _active;
    private static string _overrideUrl = "";
    private static string _overrideSource = "";          // intent / file / prefs / ""

    private static int _consecFails;
    private static float _lastOkAt = -1f;
    private static float _activeSince;
    private static float _lastProbeAt;
    private static float _lastTickAt = -1f;

    /// <summary>活动地址变化时触发（参数：旧地址、新地址）。StimulusPlayer 用它重置对时样本、中止在途请求。</summary>
    public static event System.Action<string, string> Changed;

    /// <summary>
    /// 最近一次切换是不是因为旧地址失效（failover 或显式改地址）。在 Changed 回调里读。
    /// 为 false 时是「首选地址恢复、从备用地址切回」：备用地址还是通的，发往它的在途请求不用中止。
    /// </summary>
    public static bool LastSwitchFromFailure { get; private set; }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
    private static void InitOnLoad()
    {
        _inited = false;                                 // 编辑器里关掉 Domain Reload 时也重新读一遍
        EnsureInit();
    }

    private static void EnsureInit()
    {
        if (_inited) return;
        _inited = true;
        _candidates.Clear();
        _active = 0;
        _consecFails = 0;
        _lastOkAt = -1f;
        _activeSince = Time.realtimeSinceStartup;
        _lastProbeAt = Time.realtimeSinceStartup;
        _lastTickAt = -1f;

        ApplyIntentOverride();
        ResolveOverride(out _overrideUrl, out _overrideSource);
        if (!string.IsNullOrEmpty(_overrideUrl)) _candidates.Add(_overrideUrl);
        string def = Normalize(DefaultBaseUrl);
        if (!_candidates.Contains(def)) _candidates.Add(def);
        Debug.Log($"[BackendConfig] 后端 = {_candidates[0]}（来源 {(_overrideSource == "" ? "default" : _overrideSource)}）"
                  + (_candidates.Count > 1 ? $"，备用 {_candidates[1]}" : "") + $"，transport={Transport}");
    }

    private static string Normalize(string url) => (url ?? "").Trim().TrimEnd('/');

    private static bool IsValidUrl(string v)
    {
        return System.Uri.TryCreate(v, System.UriKind.Absolute, out var u) && (u.Scheme == "http" || u.Scheme == "https");
    }

    /// <summary>
    /// 读启动 intent 的 backend_url（每个进程只读一次），有就写进 PlayerPrefs 并记为本次启动的最高优先级；
    /// default 清除 PlayerPrefs 覆盖。只在 Android 真机上生效。
    /// </summary>
    private static void ApplyIntentOverride()
    {
        if (_intentRead) return;
        _intentRead = true;
        _intentUrl = "";
        if (Application.platform != RuntimePlatform.Android || Application.isEditor) return;
        string v = null;
        try
        {
            using (var up = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var act = up.GetStatic<AndroidJavaObject>("currentActivity"))
            {
                if (act == null) return;
                using (var it = act.Call<AndroidJavaObject>("getIntent"))
                {
                    if (it != null) v = it.Call<string>("getStringExtra", IntentExtra);
                }
            }
        }
        catch (System.Exception e)
        {
            Debug.LogWarning("[BackendConfig] 读取启动 intent 失败：" + e.Message);
            return;
        }
        if (string.IsNullOrWhiteSpace(v)) return;
        v = v.Trim();
        if (v.Equals("default", System.StringComparison.OrdinalIgnoreCase))
        {
            PlayerPrefs.DeleteKey(PrefKey);
            PlayerPrefs.Save();
            Debug.Log("[BackendConfig] intent backend_url=default：已清除 PlayerPrefs 覆盖");
        }
        else if (IsValidUrl(v))
        {
            _intentUrl = Normalize(v);
            PlayerPrefs.SetString(PrefKey, _intentUrl);
            PlayerPrefs.Save();
            Debug.Log($"[BackendConfig] intent backend_url={v}：已写入 PlayerPrefs");
        }
        else Debug.LogError($"[BackendConfig] intent backend_url 不是合法的 http(s) 地址，忽略：'{v}'");
    }

    /// <summary>按「本次启动的 intent → 文件 → PlayerPrefs」找覆盖地址。</summary>
    private static void ResolveOverride(out string url, out string source)
    {
        url = ""; source = "";
        // 1. intent（值也已写进 PlayerPrefs，但本次启动里它的优先级高于文件）
        if (!string.IsNullOrEmpty(_intentUrl)) { url = _intentUrl; source = "intent"; return; }
        // 2. 文件第一行
        try
        {
            string path = Path.Combine(Application.persistentDataPath, FileName);
            if (File.Exists(path))
            {
                string first = "";
                using (var sr = new StreamReader(path)) first = (sr.ReadLine() ?? "").Trim();
                if (first.Length > 0 && !first.Equals("default", System.StringComparison.OrdinalIgnoreCase))
                {
                    if (IsValidUrl(first)) { url = Normalize(first); source = "file"; return; }
                    Debug.LogError($"[BackendConfig] {path} 第一行不是合法的 http(s) 地址，忽略：'{first}'");
                }
            }
        }
        catch (System.Exception e)
        {
            Debug.LogWarning("[BackendConfig] 读取 " + FileName + " 失败：" + e.Message);
        }
        // 3. PlayerPrefs
        string p = Normalize(PlayerPrefs.GetString(PrefKey, ""));
        if (p.Length > 0 && IsValidUrl(p)) { url = p; source = "prefs"; }
    }

    /// <summary>当前活动的后端地址，末尾不带斜杠。</summary>
    public static string BaseUrl
    {
        get
        {
            EnsureInit();
            return _candidates[Mathf.Clamp(_active, 0, _candidates.Count - 1)];
        }
    }

    /// <summary>首选地址（覆盖地址；没有覆盖时就是默认地址）。</summary>
    public static string PreferredUrl { get { EnsureInit(); return _candidates[0]; } }

    /// <summary>覆盖地址的来源：intent / file / prefs；没有覆盖时为空串。</summary>
    public static string OverrideSource { get { EnsureInit(); return _overrideSource; } }

    /// <summary>usb（活动地址是 127.0.0.1 / localhost，走 adb reverse）或 wifi。</summary>
    public static string Transport
    {
        get
        {
            string host = "";
            if (System.Uri.TryCreate(BaseUrl, System.UriKind.Absolute, out var u)) host = u.Host;
            return host == "127.0.0.1" || host.Equals("localhost", System.StringComparison.OrdinalIgnoreCase) ? "usb" : "wifi";
        }
    }

    /// <summary>距上一次轮询成功的秒数；从未成功为 -1。</summary>
    public static float LastOkAgeSeconds => _lastOkAt < 0f ? -1f : Time.realtimeSinceStartup - _lastOkAt;

    /// <summary>改后端地址并立即持久化；传空串＝恢复默认。会重建候选列表。</summary>
    public static void SetBaseUrl(string url)
    {
        if (string.IsNullOrWhiteSpace(url)) PlayerPrefs.DeleteKey(PrefKey);
        else PlayerPrefs.SetString(PrefKey, Normalize(url));
        PlayerPrefs.Save();
        string old = _inited ? BaseUrl : "";
        _intentRead = true;                              // 显式设置优先于本次启动的 intent
        _intentUrl = "";
        _inited = false;
        EnsureInit();
        if (old != BaseUrl)
        {
            LastSwitchFromFailure = true;                // 显式换地址：旧地址不要了
            Changed?.Invoke(old, BaseUrl);
        }
    }

    // ── failover ────────────────────────────────────────────────────

    /// <summary>
    /// StimulusPlayer 每次轮询结束调用。url 是这次请求实际用的地址：切换之后才回来的旧地址的结果不算数。
    /// </summary>
    public static void ReportPoll(string url, bool ok)
    {
        EnsureInit();
        if (Normalize(url) != BaseUrl) return;
        if (ok)
        {
            _consecFails = 0;
            _lastOkAt = Time.realtimeSinceStartup;
            return;
        }
        _consecFails++;
        if (_consecFails >= FailoverConsecutiveFails) SwitchNext($"连续 {_consecFails} 次轮询失败");
    }

    /// <summary>
    /// 每秒调一次：5 秒内没有一次成功、且这期间至少有一次轮询失败，就切换（请求卡在超时上时 ReportPoll 来得太慢）。
    /// 只看时间差不够：主线程卡住 / 应用挂起时根本没发轮询，时间差却照样变大。
    /// </summary>
    public static void Tick()
    {
        EnsureInit();
        float now = Time.realtimeSinceStartup;
        if (_lastTickAt >= 0f && now - _lastTickAt > TickGapResetSeconds)
            RestartWindow($"距上次检查 {now - _lastTickAt:0.0} 秒（应用挂起或主线程卡顿）");
        _lastTickAt = now;
        if (_candidates.Count < 2) return;
        float since = Mathf.Max(_lastOkAt, _activeSince);
        if (now - since > FailoverNoSuccessSeconds && _consecFails >= 1)
            SwitchNext($"{FailoverNoSuccessSeconds:0} 秒内没有一次轮询成功");
    }

    /// <summary>
    /// 应用从暂停 / 失焦恢复时由 StimulusPlayer 调用：重开 failover 计时窗口（连续失败数清零、5 秒从现在算、
    /// 首选地址探测也从现在算），免得挂起期间流逝的时间被当成「5 秒没有成功」。
    /// </summary>
    public static void NotifyResumed(string why = "应用恢复")
    {
        EnsureInit();
        RestartWindow(why);
        _lastTickAt = Time.realtimeSinceStartup;
    }

    private static void RestartWindow(string why)
    {
        float now = Time.realtimeSinceStartup;
        _activeSince = now;
        _consecFails = 0;
        _lastProbeAt = now;
        Debug.Log($"[BackendConfig] {why}：failover 计时重新开始（当前 {BaseUrl}）");
    }

    private static void SwitchNext(string why)
    {
        if (_candidates.Count < 2) { _consecFails = 0; return; }
        string old = BaseUrl;
        _active = (_active + 1) % _candidates.Count;
        _consecFails = 0;
        _activeSince = Time.realtimeSinceStartup;
        _lastProbeAt = Time.realtimeSinceStartup;
        Debug.LogWarning($"[BackendConfig] {why}，切换后端 {old} → {BaseUrl}（transport={Transport}）");
        LastSwitchFromFailure = true;
        Changed?.Invoke(old, BaseUrl);
    }

    /// <summary>首选地址探测成功：从备用地址切回首选地址。备用地址仍可用，所以 LastSwitchFromFailure = false。</summary>
    private static void RestorePreferred()
    {
        if (_active == 0) return;
        string old = BaseUrl;
        _active = 0;
        _consecFails = 0;
        _activeSince = Time.realtimeSinceStartup;
        _lastOkAt = Time.realtimeSinceStartup;
        Debug.Log($"[BackendConfig] 首选地址恢复，切回 {old} → {BaseUrl}（transport={Transport}）");
        LastSwitchFromFailure = false;
        Changed?.Invoke(old, BaseUrl);
    }

    /// <summary>
    /// 由 StimulusPlayer 挂起的协程：每秒做一次「5 秒无成功」检查；在备用地址上时每 30 秒探测一次首选地址，
    /// 通了就切回。探测用 GET /api/stimlib/playback（不带 client=vr，不算心跳）。
    /// </summary>
    public static IEnumerator ProbeLoop()
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            yield return wait;
            Tick();
            if (_active == 0 || _candidates.Count < 2) continue;
            if (Time.realtimeSinceStartup - _lastProbeAt < ProbePreferredSeconds) continue;
            _lastProbeAt = Time.realtimeSinceStartup;
            string pref = _candidates[0];
            using (var req = UnityWebRequest.Get(pref + "/api/stimlib/playback"))
            {
                req.timeout = 3;
                yield return req.SendWebRequest();
                _lastTickAt = Time.realtimeSinceStartup;     // 探测本身最多占 3 秒，不算「挂起 / 卡顿」
                if (req.result == UnityWebRequest.Result.Success && _active != 0) RestorePreferred();
            }
        }
    }

    /// <summary>
    /// 解析脚本字段里填的后端地址：留空就用 BaseUrl。
    ///
    /// 还要挡一种**很难查的情况**：Unity 把 public 字段的值序列化进场景/预制体，改代码里的
    /// 默认值**不会**动已经存好的场景。于是「运行时 new 出来的组件」用新地址、「场景里挂着的
    /// 组件」still 用旧地址，表现为控制通道通、图片/FEA/视角全断这种半通不通的样子——查过一次。
    /// 在头显上跑时，**场景字段里**指向本机回环的地址一定是这种残留，直接忽略。
    /// 显式设置的回环地址（intent / 文件 / PlayerPrefs）走 BaseUrl，不受这里影响。
    /// 编辑器里不管：用 Quest Link 调试时 127.0.0.1 是合法的。
    /// </summary>
    public static string Resolve(string fieldValue)
    {
        string v = (fieldValue ?? "").Trim();
        if (v.Length == 0) return BaseUrl;
        if (!Application.isEditor && (v.Contains("127.0.0.1") || v.Contains("localhost")))
        {
            Debug.LogWarning($"[BackendConfig] 忽略场景里残留的回环地址 {v}，改用 {BaseUrl}");
            return BaseUrl;
        }
        return v.TrimEnd('/');
    }
}
