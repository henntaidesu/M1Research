// BackendConfig.cs
// 后端地址的**唯一真源**：所有请求（StimNet、AssetCache、轮询、视角回传）都走 BaseUrl。
//
// ── 只用 USB（2026-11-26 起）──
// 头显只经 USB 连插着它的那台电脑上的网页（Vite 9500），网页再到后端：
//   头显 →（USB，adb reverse tcp:9500 tcp:9500）→ 127.0.0.1:9500 = 电脑上的网页 → 后端
//   电脑 = 服务器本机（start.bat，网页反代到本机 9501），或场地笔记本（start_relay.bat，网页中继到服务器网页 ServerUrl）。
// 不再经 Wi-Fi：旧的 server（Wi-Fi 直连服务器公网地址）/ lan（同一 Wi-Fi 的笔记本，UDP 9599 信标发现）两种方式、
// 以及「USB 不通时自动切到服务器公网地址」的 failover 都已去掉。USB 隧道断了就等 quest.ps1 watch 重建，
// 数据在头显上积压（blendshape 积压队列 120 秒），不会改走 Wi-Fi。
// 绝不直连 9501：电脑上的网页负责反代（Vite 把 /api、/health 反代到后端）和视角画面（/m1view，见 HeadsetViewStreamer）。
//
// ── 覆盖地址（接口约定 2026-11-22 §1.2），优先级从高到低 ──
//   0. 本次进程里在连接设置面板上点过「USB」（SetConnection）
//   1. 启动 intent extra `backend_url`（quest.ps1 launch -Usb 传 http://127.0.0.1:9500）：
//        adb shell am start -S -n com.DefaultCompany.webFaceEmotionRec2/com.unity3d.player.UnityPlayerActivity \
//            --es backend_url http://127.0.0.1:9500
//      读到后写进 PlayerPrefs BackendBaseUrl（之后从头显菜单直接启动也沿用）；值为 default 时清除覆盖。
//      必须带 -S：Activity 是 singleTask，不先杀进程的话新 intent 走 onNewIntent，getIntent() 还是旧的。
//   2. 文件 Application.persistentDataPath/backend_url.txt 的第一行
//      （adb push 到 /sdcard/Android/data/<包名>/files/backend_url.txt）。
//   3. PlayerPrefs BackendBaseUrl。
//   4. 默认 DefaultBaseUrl（= UsbUrl）。
// 真机上覆盖地址**只接受回环地址**（127.x / localhost / ::1，即仍走 USB，只是端口可以不同）；别的地址一律忽略并报错，
// PlayerPrefs 里旧版 App 存下的 Wi-Fi 地址（server / lan）启动时删掉。编辑器里不限制（Quest Link 调试时可以填任何地址）。
// 旧的 intent extra `failover`（quest.ps1 -NoFailover 传 off）不再有意义：现在永远不切换，读都不读。
//
// ── 连接设置面板（ConnectionPanel）──
// 只剩「USB（PC 経由）」一项：测 GET <UsbUrl>/health 和 <UsbUrl>/m1web.json（电脑的网页中继到 ServerUrl，或自己就跑着后端）
// 通了才调 SetConnection(usb, UsbUrl)：写 PlayerPrefs，本次进程立即生效（优先于本次启动的 intent / 文件），触发 Changed，
// StimulusPlayer 中止旧地址上的在途请求（LastSwitchFromFailure = true）。下次启动时优先级不变：intent > 文件 > PlayerPrefs > 默认。
//
// Transport / ConnMode：回环地址 = usb（真机上恒为 usb）。编辑器里填了别的地址时按地址推断 server / lan，只用于日志和状态回报。

using System.Collections.Generic;
using System.IO;
using UnityEngine;

public static class BackendConfig
{
    /// <summary>USB 方式的地址：电脑上的网页经 adb reverse tcp:9500 映射到头显的回环地址。</summary>
    public const string UsbUrl = "http://127.0.0.1:9500";

    /// <summary>打包时的默认后端地址 = USB（2026-11-26 起只用 USB）。</summary>
    public const string DefaultBaseUrl = UsbUrl;

    /// <summary>
    /// 服务器网页（公网地址 + 网页端口）。头显**不连**它；只用来核对电脑上的网页是不是中继到这台服务器
    /// （/m1web.json 的 target），以及面板上的说明。必须和后端 config.PUBLIC_BASE_URL 一致（quest.ps1 build 检查）。
    /// </summary>
    public const string ServerUrl = "http://nas.makurochan.com:9500";

    /// <summary>连接方式。真机上恒为 usb；server / lan 只会在编辑器里填了非回环地址时由 InferMode 推断出来。</summary>
    public const string ModeUsb = "usb", ModeLan = "lan", ModeServer = "server";

    private const string PrefKey = "BackendBaseUrl";
    private const string PrefModeKey = "BackendConnMode";        // 旧版面板记下的方式（现在只写 usb）
    private const string PrefModeUrlKey = "BackendConnModeUrl";
    private const string IntentExtra = "backend_url";
    private const string FileName = "backend_url.txt";

    private static bool _inited;
    private static bool _intentRead;                     // 启动 intent 每个进程只读一次
    private static string _intentUrl = "";               // 本次启动 intent 带来的地址（最高优先级）
    private static string _baseUrl = UsbUrl;
    private static string _overrideSource = "";          // panel / intent / file / prefs / ""
    private static bool _panelChosen;                    // 本次进程里在连接设置面板上显式选过（优先于本次启动的 intent / 文件）
    private static string _panelUrl = "";
    private static float _lastOkAt = -1f;

    /// <summary>活动地址变化时触发（参数：旧地址、新地址）。StimulusPlayer 用它重置对时样本、中止在途请求。</summary>
    public static event System.Action<string, string> Changed;

    /// <summary>
    /// 最近一次切换是不是因为旧地址不要了（显式改地址）。在 Changed 回调里读；为 true 时 StimulusPlayer 中止旧地址上的在途请求。
    /// 以前 failover 切回首选地址时为 false；现在没有 failover，换地址时恒为 true。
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
        _lastOkAt = -1f;
        ApplyIntentOverride();
        DropLegacyWifiPrefs();
        ResolveOverride(out string url, out _overrideSource);
        _baseUrl = string.IsNullOrEmpty(url) ? Normalize(DefaultBaseUrl) : url;
        Debug.Log($"[BackendConfig] 后端 = {_baseUrl}（来源 {(_overrideSource == "" ? "default" : _overrideSource)}，"
                  + $"transport={Transport}；只用 USB，不切换到 Wi-Fi）");
    }

    private static string Normalize(string url) => (url ?? "").Trim().TrimEnd('/');

    private static bool IsValidUrl(string v)
    {
        return System.Uri.TryCreate(v, System.UriKind.Absolute, out var u) && (u.Scheme == "http" || u.Scheme == "https");
    }

    private static bool IsLoopback(string v)
    {
        if (!System.Uri.TryCreate(Normalize(v), System.UriKind.Absolute, out var u)) return false;
        return u.IsLoopback || u.Host.Equals("localhost", System.StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>
    /// 能不能当后端地址用：合法 http(s)，且真机上必须是回环地址（= 经 USB 的电脑网页）。编辑器里不限制。
    /// 不能用时 why 是原因（日志用）。
    /// </summary>
    public static bool IsAllowedUrl(string v, out string why)
    {
        why = "";
        if (!IsValidUrl(Normalize(v))) { why = "不是合法的 http(s) 地址"; return false; }
        if (!Application.isEditor && !IsLoopback(v))
        {
            why = "不是回环地址（2026-11-26 起头显只经 USB 连电脑上的网页 127.0.0.1:9500，不再经 Wi-Fi）";
            return false;
        }
        return true;
    }

    /// <summary>
    /// 读启动 intent 的 backend_url（每个进程只读一次），可用就写进 PlayerPrefs 并记为本次启动的最高优先级；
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
            ClearPrefMode();
            PlayerPrefs.Save();
            Debug.Log("[BackendConfig] intent backend_url=default：已清除 PlayerPrefs 覆盖");
        }
        else if (IsAllowedUrl(v, out string why))
        {
            _intentUrl = Normalize(v);
            PlayerPrefs.SetString(PrefKey, _intentUrl);
            ClearPrefMode();
            PlayerPrefs.Save();
            Debug.Log($"[BackendConfig] intent backend_url={v}：已写入 PlayerPrefs");
        }
        else Debug.LogError($"[BackendConfig] intent backend_url 忽略（{why}）：'{v}'");
    }

    /// <summary>旧版 App 在 PlayerPrefs 里存的 Wi-Fi 地址（server / lan）现在不能用：删掉，免得每次启动都报错。</summary>
    private static void DropLegacyWifiPrefs()
    {
        string p = Normalize(PlayerPrefs.GetString(PrefKey, ""));
        bool changed = false;
        if (p.Length > 0 && !IsAllowedUrl(p, out string why))
        {
            Debug.LogWarning($"[BackendConfig] 删除 PlayerPrefs 里不能用的后端地址 {p}（{why}）");
            PlayerPrefs.DeleteKey(PrefKey);
            changed = true;
        }
        string m = PlayerPrefs.GetString(PrefModeKey, "");
        if (m.Length > 0 && m != ModeUsb) { ClearPrefMode(); changed = true; }
        if (changed) PlayerPrefs.Save();
    }

    private static void ClearPrefMode()
    {
        PlayerPrefs.DeleteKey(PrefModeKey);
        PlayerPrefs.DeleteKey(PrefModeUrlKey);
    }

    /// <summary>按「本次进程的面板选择 → 本次启动的 intent → 文件 → PlayerPrefs」找覆盖地址（只认 IsAllowedUrl）。</summary>
    private static void ResolveOverride(out string url, out string source)
    {
        url = ""; source = "";
        if (_panelChosen) { url = _panelUrl; source = "panel"; return; }
        if (!string.IsNullOrEmpty(_intentUrl)) { url = _intentUrl; source = "intent"; return; }
        try
        {
            string path = Path.Combine(Application.persistentDataPath, FileName);
            if (File.Exists(path))
            {
                string first = "";
                using (var sr = new StreamReader(path)) first = (sr.ReadLine() ?? "").Trim();
                if (first.Length > 0 && !first.Equals("default", System.StringComparison.OrdinalIgnoreCase))
                {
                    if (IsAllowedUrl(first, out string why)) { url = Normalize(first); source = "file"; return; }
                    Debug.LogError($"[BackendConfig] {path} 第一行忽略（{why}）：'{first}'");
                }
            }
        }
        catch (System.Exception e)
        {
            Debug.LogWarning("[BackendConfig] 读取 " + FileName + " 失败：" + e.Message);
        }
        string p = Normalize(PlayerPrefs.GetString(PrefKey, ""));
        if (p.Length > 0 && IsAllowedUrl(p, out _)) { url = p; source = "prefs"; }
    }

    /// <summary>当前的后端地址（电脑上的网页），末尾不带斜杠。</summary>
    public static string BaseUrl { get { EnsureInit(); return _baseUrl; } }

    /// <summary>与 BaseUrl 相同（以前 failover 时首选地址和活动地址可能不同）。</summary>
    public static string PreferredUrl => BaseUrl;

    /// <summary>覆盖地址的来源：panel / intent / file / prefs；没有覆盖时为空串。</summary>
    public static string OverrideSource { get { EnsureInit(); return _overrideSource; } }

    /// <summary>连接方式（状态回报的 transport / conn_mode）。真机上恒为 usb。</summary>
    public static string Transport => ConnMode;

    public static string ConnMode => InferMode(BaseUrl);

    /// <summary>按地址推断方式：回环 = usb，服务器主机 = server，其他 = lan（后两种只会在编辑器里出现）。</summary>
    public static string InferMode(string url)
    {
        if (IsLoopback(url)) return ModeUsb;
        if (System.Uri.TryCreate(Normalize(url), System.UriKind.Absolute, out var u)
            && u.Host.Equals(ServerHost, System.StringComparison.OrdinalIgnoreCase)) return ModeServer;
        return ModeLan;
    }

    /// <summary>服务器的主机名（nas.makurochan.com），面板上显示用。</summary>
    public static string ServerHost =>
        System.Uri.TryCreate(ServerUrl, System.UriKind.Absolute, out var d) ? d.Host : ServerUrl;

    /// <summary>
    /// 服务器网页的 host[:port]，小写（nas.makurochan.com:9500）。与电脑网页 /m1web.json 的 target
    /// （vite-m1web.js targetHost = URL.host）同一格式：默认端口不写。
    /// </summary>
    public static string ServerAuthority =>
        System.Uri.TryCreate(ServerUrl, System.UriKind.Absolute, out var d) ? d.Authority.ToLowerInvariant() : "";

    /// <summary>hostPort（/m1web.json 的 target）是不是服务器：电脑网页中继到它 = 数据进服务器上的后端。</summary>
    public static bool IsServerAuthority(string hostPort)
    {
        string h = (hostPort ?? "").Trim().TrimEnd('/').ToLowerInvariant();
        return h.Length > 0 && h == ServerAuthority;
    }

    /// <summary>persistentDataPath/backend_url.txt 里有可用的覆盖地址（它在下次启动时优先于面板选择）。</summary>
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
                return first.Length > 0 && !first.Equals("default", System.StringComparison.OrdinalIgnoreCase)
                       && IsAllowedUrl(first, out _);
            }
            catch { return false; }
        }
    }

    /// <summary>距上一次轮询成功的秒数；从未成功为 -1。</summary>
    public static float LastOkAgeSeconds => _lastOkAt < 0f ? -1f : Time.realtimeSinceStartup - _lastOkAt;

    /// <summary>
    /// 连接设置面板的显式设置：调用方已确认 GET url/health 通了。持久化（PlayerPrefs：地址 + 方式；默认地址时删除地址覆盖），
    /// 本次进程立即生效（优先于本次启动的 intent / 文件），LastSwitchFromFailure = true，地址变了触发 Changed。
    /// </summary>
    /// <returns>参数无效 / 不是允许的地址时 false（不改任何东西）</returns>
    public static bool SetConnection(string mode, string url)
    {
        mode = (mode ?? "").Trim().ToLowerInvariant();
        url = Normalize(url);
        if (mode != ModeUsb || !IsAllowedUrl(url, out string why))
        {
            Debug.LogError($"[BackendConfig] SetConnection 参数无效：mode='{mode}' url='{url}'（只接受 usb + 回环地址）");
            return false;
        }
        EnsureInit();
        string old = BaseUrl;
        bool isDefault = url == Normalize(DefaultBaseUrl);
        if (isDefault) PlayerPrefs.DeleteKey(PrefKey);
        else PlayerPrefs.SetString(PrefKey, url);
        PlayerPrefs.SetString(PrefModeKey, mode);
        PlayerPrefs.SetString(PrefModeUrlKey, url);
        PlayerPrefs.Save();
        _panelChosen = true;
        _panelUrl = url;
        _intentRead = true;                              // 显式设置优先于本次启动的 intent
        _intentUrl = "";
        _inited = false;
        EnsureInit();
        LastSwitchFromFailure = true;                    // 显式换地址：旧地址不要了
        Debug.Log($"[BackendConfig] 连接设为 {mode}：{url}（之前 {old}）"
                  + (FileOverrideActive ? "；注意 backend_url.txt 在下次启动时仍优先" : ""));
        if (old != BaseUrl) Changed?.Invoke(old, BaseUrl);
        return true;
    }

    /// <summary>StimulusPlayer 每次轮询结束调用：记下最近一次成功的时间（url 是这次请求实际用的地址，换地址前的结果不算）。</summary>
    public static void ReportPoll(string url, bool ok)
    {
        EnsureInit();
        if (ok && Normalize(url) == BaseUrl) _lastOkAt = Time.realtimeSinceStartup;
    }

    /// <summary>
    /// 解析脚本字段里填的后端地址：留空就用 BaseUrl。
    ///
    /// 还要挡一种**很难查的情况**：Unity 把 public 字段的值序列化进场景/预制体，改代码里的
    /// 默认值**不会**动已经存好的场景。于是「运行时 new 出来的组件」用新地址、「场景里挂着的
    /// 组件」still 用旧地址，表现为控制通道通、图片/blendshape/视角全断这种半通不通的样子——查过一次。
    /// 场景里残留的局域网 IP / 旧服务器地址同样会被打进 APK，而且绕过 BaseUrl 的一切（连接设置面板、intent），
    /// 数据悄悄发到别处。这些字段按约定只在编辑器里临时填，所以真机上**任何**非空值都忽略，一律用 BaseUrl
    /// （每个值只警告一次）。编辑器里照用字段的值（Quest Link 调试）。
    /// </summary>
    public static string Resolve(string fieldValue)
    {
        string v = (fieldValue ?? "").Trim();
        if (v.Length == 0) return BaseUrl;
        if (!Application.isEditor && Normalize(v) != BaseUrl)
        {
            if (_ignoredFieldUrls.Count < 16 && _ignoredFieldUrls.Add(v))
                Debug.LogWarning($"[BackendConfig] 忽略场景字段里的后端地址 {v}，改用 {BaseUrl}（真机上只用 BaseUrl）");
            return BaseUrl;
        }
        return v.TrimEnd('/');
    }

    private static readonly HashSet<string> _ignoredFieldUrls = new HashSet<string>();
}
