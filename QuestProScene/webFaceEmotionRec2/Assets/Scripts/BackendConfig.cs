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
// ── 关闭 failover（规格 v3 §K7，2026-11-25）──
// 启动 intent extra `failover`=`off`（quest.ps1 launch -Usb 传 `--es failover off`）：本次启动只用覆盖地址，
// 不把默认（WAN）地址加进候选，USB 隧道断了也不会切到外网——等 quest.ps1 watch 重建隧道。
// 只对本次进程有效（不写 PlayerPrefs）；没有覆盖地址时候选本来就只有默认地址，不受影响。
//
// ── 连接方式（规格 v3 §P2，2026-11-25）──
// 头显只连**网页端口 9500**（服务器网页，或笔记本上中继模式的网页），绝不直连 9501。三种方式：
//   server  http://nas.makurochan.com:9500（默认）     头显 →（Wi-Fi / 外网）→ 服务器网页 → 后端
//   usb     http://127.0.0.1:9500（笔记本 quest.ps1 up 建好 adb reverse） 头显 →（USB）→ 笔记本网页 → 服务器
//   lan     http://<笔记本局域网 IP>:9500（UDP 9599 信标自动发现）       头显 →（同一 Wi-Fi）→ 笔记本网页 → 服务器
// 头显内的连接设置面板（ConnectionPanel）测 GET <url>/health 通了才调 SetConnection(mode, url)：
//   写 PlayerPrefs（BackendBaseUrl = url，server 时删除覆盖；BackendConnMode / BackendConnModeUrl = 方式与地址），
//   并在**本次进程**里立即生效（优先于本次启动的 intent / 文件，与旧的 SetBaseUrl 相同），LastSwitchFromFailure = true，
//   StimulusPlayer 照 failover 的做法中止旧地址上的在途请求。下次启动时优先级不变：intent > 文件 > PlayerPrefs > 默认。
//   面板选择覆盖掉 PlayerPrefs 里更早的地址（包括 intent 写进去的那份）。
// failover 候选 = [当前选择, 服务器默认地址]（去重），逻辑不变；intent failover=off 时只用当前选择。
//
// Transport / ConnMode：usb | lan | server。活动地址正是面板选择的地址时取面板记下的方式；
// 其余（intent / 文件 / failover 到默认地址）按地址推断：回环 = usb，nas.makurochan.com = server，其他 = lan。
// （2026-11-25 之前 Transport 只有 usb / wifi 两种。）

using System.Collections;
using System.Collections.Generic;
using System.IO;
using UnityEngine;
using UnityEngine.Networking;

public static class BackendConfig
{
    /// <summary>打包时的默认后端地址（服务器公网地址 + 网页端口）。</summary>
    public const string DefaultBaseUrl = "http://nas.makurochan.com:9500";

    /// <summary>usb 方式的地址：笔记本上的网页经 adb reverse tcp:9500 映射到头显的回环地址。</summary>
    public const string UsbUrl = "http://127.0.0.1:9500";

    /// <summary>连接方式（规格 v3 §P2）。</summary>
    public const string ModeUsb = "usb", ModeLan = "lan", ModeServer = "server";

    private const string PrefKey = "BackendBaseUrl";
    private const string PrefModeKey = "BackendConnMode";        // 面板选择的方式
    private const string PrefModeUrlKey = "BackendConnModeUrl";  // 与之对应的地址（地址变了 = 记下的方式不再适用）
    private const string IntentExtra = "backend_url";
    private const string IntentFailover = "failover";
    private const string FileName = "backend_url.txt";

    private const int FailoverConsecutiveFails = 8;      // 连续失败次数
    private const float FailoverNoSuccessSeconds = 5f;   // 多久没有一次成功
    private const float ProbePreferredSeconds = 30f;     // 在备用地址上多久试一次首选地址
    private const float TickGapResetSeconds = 3f;        // Tick 两次调用间隔超过这么久 = 挂起 / 卡顿过，重开计时窗口

    private static bool _inited;
    private static bool _intentRead;                     // 启动 intent 每个进程只读一次
    private static string _intentUrl = "";               // 本次启动 intent 带来的地址（最高优先级）
    private static bool _failoverOff;                    // 本次启动 intent failover=off：不加默认地址作备用
    private static readonly List<string> _candidates = new List<string>();
    private static int _active;
    private static string _overrideUrl = "";
    private static string _overrideSource = "";          // panel / intent / file / prefs / ""
    private static bool _panelChosen;                    // 本次进程里在连接设置面板上显式选过（优先于本次启动的 intent / 文件）
    private static string _panelUrl = "";                // 面板选的地址；"" = 服务器默认地址（不覆盖）
    private static string _prefMode = "", _prefModeUrl = "";   // PlayerPrefs 里记下的方式与地址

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
        _panelChosen = false;                            // 面板选择只在选它的那个进程里压过 intent / 文件
        _panelUrl = "";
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
        _prefMode = NormMode(PlayerPrefs.GetString(PrefModeKey, ""));
        _prefModeUrl = Normalize(PlayerPrefs.GetString(PrefModeUrlKey, ""));
        ResolveOverride(out _overrideUrl, out _overrideSource);
        if (!string.IsNullOrEmpty(_overrideUrl)) _candidates.Add(_overrideUrl);
        string def = Normalize(DefaultBaseUrl);
        // failover=off 且有覆盖地址：只用覆盖地址（没有覆盖地址时照常用默认地址）
        if (!_candidates.Contains(def) && !(_failoverOff && _candidates.Count > 0)) _candidates.Add(def);
        Debug.Log($"[BackendConfig] 后端 = {_candidates[0]}（来源 {(_overrideSource == "" ? "default" : _overrideSource)}）"
                  + (_candidates.Count > 1 ? $"，备用 {_candidates[1]}" : "")
                  + (_failoverOff ? "，failover=off（不切换到默认地址）" : "") + $"，transport={Transport}");
    }

    /// <summary>本次启动带了 intent failover=off（只用覆盖地址，不切到默认 WAN 地址）。</summary>
    public static bool FailoverOff { get { EnsureInit(); return _failoverOff; } }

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
        _failoverOff = false;
        if (Application.platform != RuntimePlatform.Android || Application.isEditor) return;
        string v = null, fo = null;
        try
        {
            using (var up = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var act = up.GetStatic<AndroidJavaObject>("currentActivity"))
            {
                if (act == null) return;
                using (var it = act.Call<AndroidJavaObject>("getIntent"))
                {
                    if (it != null)
                    {
                        v = it.Call<string>("getStringExtra", IntentExtra);
                        fo = it.Call<string>("getStringExtra", IntentFailover);
                    }
                }
            }
        }
        catch (System.Exception e)
        {
            Debug.LogWarning("[BackendConfig] 读取启动 intent 失败：" + e.Message);
            return;
        }
        if (!string.IsNullOrWhiteSpace(fo))
        {
            _failoverOff = fo.Trim().Equals("off", System.StringComparison.OrdinalIgnoreCase);
            Debug.Log($"[BackendConfig] intent failover={fo.Trim()}" + (_failoverOff ? "：本次启动不切换到默认地址" : "（不是 off，忽略）"));
        }
        if (string.IsNullOrWhiteSpace(v)) return;
        v = v.Trim();
        if (v.Equals("default", System.StringComparison.OrdinalIgnoreCase))
        {
            PlayerPrefs.DeleteKey(PrefKey);
            ClearPrefMode();
            PlayerPrefs.Save();
            Debug.Log("[BackendConfig] intent backend_url=default：已清除 PlayerPrefs 覆盖");
        }
        else if (IsValidUrl(v))
        {
            _intentUrl = Normalize(v);
            PlayerPrefs.SetString(PrefKey, _intentUrl);
            ClearPrefMode();                             // 面板记下的方式属于旧地址
            PlayerPrefs.Save();
            Debug.Log($"[BackendConfig] intent backend_url={v}：已写入 PlayerPrefs");
        }
        else Debug.LogError($"[BackendConfig] intent backend_url 不是合法的 http(s) 地址，忽略：'{v}'");
    }

    private static void ClearPrefMode()
    {
        PlayerPrefs.DeleteKey(PrefModeKey);
        PlayerPrefs.DeleteKey(PrefModeUrlKey);
    }

    /// <summary>按「本次进程的面板选择 → 本次启动的 intent → 文件 → PlayerPrefs」找覆盖地址。</summary>
    private static void ResolveOverride(out string url, out string source)
    {
        url = ""; source = "";
        // 0. 本次进程里在面板上显式选过（选服务器时 _panelUrl 为空 = 只用默认地址）
        if (_panelChosen) { url = _panelUrl; source = "panel"; return; }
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

    /// <summary>覆盖地址的来源：panel / intent / file / prefs；没有覆盖时为空串（面板选了服务器时为 panel）。</summary>
    public static string OverrideSource { get { EnsureInit(); return _overrideSource; } }

    /// <summary>连接方式 usb | lan | server（活动地址的；状态回报的 transport / conn_mode）。见文件头。</summary>
    public static string Transport => ConnMode;

    /// <summary>活动地址的连接方式：usb | lan | server。</summary>
    public static string ConnMode => ModeFor(BaseUrl);

    /// <summary>某个地址的连接方式：正是面板记下的那个地址时取面板选的方式，否则按地址推断。</summary>
    public static string ModeFor(string url)
    {
        EnsureInit();
        url = Normalize(url);
        if (_prefMode.Length > 0 && _prefModeUrl == url) return _prefMode;
        return InferMode(url);
    }

    /// <summary>按地址推断方式：回环（127.x / localhost / ::1）= usb，默认地址的主机 = server，其他 = lan。</summary>
    public static string InferMode(string url)
    {
        if (!System.Uri.TryCreate(Normalize(url), System.UriKind.Absolute, out var u)) return ModeServer;
        if (u.IsLoopback || u.Host.Equals("localhost", System.StringComparison.OrdinalIgnoreCase)) return ModeUsb;
        if (System.Uri.TryCreate(DefaultBaseUrl, System.UriKind.Absolute, out var d)
            && u.Host.Equals(d.Host, System.StringComparison.OrdinalIgnoreCase)) return ModeServer;
        return ModeLan;
    }

    private static string NormMode(string m)
    {
        m = (m ?? "").Trim().ToLowerInvariant();
        return m == ModeUsb || m == ModeLan || m == ModeServer ? m : "";
    }

    /// <summary>默认地址的主机名（nas.makurochan.com），面板上显示用。</summary>
    public static string DefaultHost =>
        System.Uri.TryCreate(DefaultBaseUrl, System.UriKind.Absolute, out var d) ? d.Host : DefaultBaseUrl;

    /// <summary>persistentDataPath/backend_url.txt 里有有效的覆盖地址（它在下次启动时优先于面板选择）。</summary>
    public static bool FileOverrideActive
    {
        get
        {
            try
            {
                string path = Path.Combine(Application.persistentDataPath, FileName);
                if (!File.Exists(path)) return false;
                string first;
                using (var sr = new StreamReader(path)) first = (sr.ReadLine() ?? "").Trim();
                return first.Length > 0 && !first.Equals("default", System.StringComparison.OrdinalIgnoreCase) && IsValidUrl(first);
            }
            catch { return false; }
        }
    }

    /// <summary>距上一次轮询成功的秒数；从未成功为 -1。</summary>
    public static float LastOkAgeSeconds => _lastOkAt < 0f ? -1f : Time.realtimeSinceStartup - _lastOkAt;

    /// <summary>
    /// 连接设置面板的显式设置（规格 v3 §P2）：调用方已确认 GET url/health 通了。
    /// 持久化（PlayerPrefs：地址 + 方式；server 且为默认地址时删除地址覆盖），本次进程立即生效
    /// （优先于本次启动的 intent / 文件），重建候选 [url, 默认地址]，LastSwitchFromFailure = true，
    /// 地址变了触发 Changed（StimulusPlayer 照 failover 的做法中止旧地址上的在途请求）。
    /// </summary>
    /// <returns>参数无效时 false（不改任何东西）</returns>
    public static bool SetConnection(string mode, string url)
    {
        mode = NormMode(mode);
        url = Normalize(url);
        if (mode.Length == 0 || !IsValidUrl(url))
        {
            Debug.LogError($"[BackendConfig] SetConnection 参数无效：mode='{mode}' url='{url}'");
            return false;
        }
        EnsureInit();
        string old = BaseUrl;
        bool isDefault = url == Normalize(DefaultBaseUrl);
        if (isDefault) PlayerPrefs.DeleteKey(PrefKey);
        else PlayerPrefs.SetString(PrefKey, url);         // 覆盖掉 PlayerPrefs 里更早的地址（含 intent 写的）
        PlayerPrefs.SetString(PrefModeKey, mode);
        PlayerPrefs.SetString(PrefModeUrlKey, url);
        PlayerPrefs.Save();
        _panelChosen = true;
        _panelUrl = isDefault ? "" : url;
        _intentRead = true;                              // 显式设置优先于本次启动的 intent
        _intentUrl = "";
        _inited = false;
        EnsureInit();
        LastSwitchFromFailure = true;                    // 显式换地址：旧地址不要了
        Debug.Log($"[BackendConfig] 连接方式设为 {mode}：{url}（之前 {old}）"
                  + (FileOverrideActive ? "；注意 backend_url.txt 在下次启动时仍优先" : ""));
        if (old != BaseUrl) Changed?.Invoke(old, BaseUrl);
        return true;
    }

    /// <summary>改后端地址并立即持久化；传空串＝恢复默认。等同于按地址推断方式的 SetConnection。</summary>
    public static void SetBaseUrl(string url)
    {
        if (string.IsNullOrWhiteSpace(url)) SetConnection(ModeServer, DefaultBaseUrl);
        else SetConnection(InferMode(url), url);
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
