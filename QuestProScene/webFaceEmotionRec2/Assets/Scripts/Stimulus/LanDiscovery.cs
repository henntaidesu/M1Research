// LanDiscovery.cs
// 局域网里笔记本网页（中继模式）的自动发现（规格 v3 §P1 / §P2，2026-11-25）。
//
// 笔记本上的 Vite 插件每 2 秒向各网卡的子网广播地址（及 255.255.255.255）的 UDP 9599 发一行 JSON：
//   {"m1web":1,"name":"<主机名>","url":"http://<该网卡IP>:9500","relay":true|false,"target":"<反代目标的 host>"}
// 这里在后台线程上用 UdpClient（允许广播、ReuseAddress）收包，主线程 Pump() 解析：没有 m1web == 1 的包、
// url 不是 http(s) 或是回环地址的包一律忽略；同一 url 的条目在最后一次收到信标后 10 秒内有效。
// Android 上收广播 / 组播前先拿 WifiManager.MulticastLock（需要 CHANGE_WIFI_MULTICAST_STATE、ACCESS_WIFI_STATE，
// 见 Assets/Plugins/Android/AndroidManifest.xml），停止监听时释放（省电）。
// 只由 ConnectionPanel 启停：面板打开期间，以及空闲且当前连接失败时（StimulusPlayer 设 BackgroundDiscovery）。

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using UnityEngine;

public class LanDiscovery
{
    public const int Port = 9599;
    public const float ValidSeconds = 10f;              // 收到最后一个信标后条目保留多久
    private const int MaxEntries = 16;
    private const float RestartBackoff = 5f;            // 绑定端口失败后多久再试

    [Serializable] private class Beacon { public int m1web; public string name; public string url; public bool relay; public string target; }

    public class Entry
    {
        public string name, url, host, target, from;
        public bool relay;
        public float lastSeen;                           // realtimeSinceStartup
    }

    private readonly ConcurrentQueue<KeyValuePair<string, string>> _inbox = new ConcurrentQueue<KeyValuePair<string, string>>();
    private readonly List<Entry> _entries = new List<Entry>();
    private UdpClient _udp;
    private Thread _thread;
    private volatile bool _stop;
    private volatile string _threadError = "";
    private AndroidJavaObject _mcLock;
    private float _nextStartAt;
    private string _startError = "";

    /// <summary>正在监听 UDP 9599。</summary>
    public bool Listening { get; private set; }

    /// <summary>本次开始监听的时刻（realtimeSinceStartup）；没在监听为 -1。</summary>
    public float ListeningSince { get; private set; } = -1f;

    /// <summary>最近的错误（绑定端口失败 / 收包出错）；没有为空串。</summary>
    public string Error => _startError.Length > 0 ? _startError : (_threadError ?? "");

    /// <summary>收到过的有效信标总数（日志 / 排查用）。</summary>
    public int BeaconsSeen { get; private set; }

    public void Start()
    {
        if (Listening || Time.realtimeSinceStartup < _nextStartAt) return;
        _stop = false;
        _threadError = "";
        AcquireMulticastLock();
        UdpClient udp = null;
        try
        {
            udp = new UdpClient(AddressFamily.InterNetwork);
            udp.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
            udp.EnableBroadcast = true;
            udp.Client.ReceiveTimeout = 500;            // 阻塞的 Receive 每 0.5 秒醒一次看 _stop
            udp.Client.Bind(new IPEndPoint(IPAddress.Any, Port));
            _udp = udp;
            _thread = new Thread(Run) { IsBackground = true, Name = "M1LanDiscovery" };
            _thread.Start(udp);
            Listening = true;
            ListeningSince = Time.realtimeSinceStartup;
            _startError = "";
            Debug.Log($"[LanDiscovery] 开始监听 UDP {Port}" + (_mcLock != null ? "（已获取 MulticastLock）" : ""));
        }
        catch (Exception e)
        {
            _startError = e.Message;
            _nextStartAt = Time.realtimeSinceStartup + RestartBackoff;
            try { udp?.Close(); } catch { }
            _udp = null;
            ReleaseMulticastLock();
            Debug.LogWarning($"[LanDiscovery] 无法监听 UDP {Port}：{e.Message}（{RestartBackoff:0} 秒后重试）");
        }
    }

    public void Stop()
    {
        if (!Listening) return;
        _stop = true;
        try { _udp?.Close(); } catch { }                 // 让阻塞中的 Receive 立刻抛出，线程自己退出
        _udp = null;
        _thread = null;
        Listening = false;
        ListeningSince = -1f;
        ReleaseMulticastLock();
        Debug.Log($"[LanDiscovery] 停止监听 UDP {Port}（累计有效信标 {BeaconsSeen}）");
    }

    // 后台线程：只收包、入队，不碰 Unity API
    private void Run(object o)
    {
        var udp = (UdpClient)o;
        while (!_stop)
        {
            try
            {
                var ep = new IPEndPoint(IPAddress.Any, 0);
                byte[] data = udp.Receive(ref ep);
                if (data == null || data.Length == 0 || data.Length > 2048) continue;
                _inbox.Enqueue(new KeyValuePair<string, string>(Encoding.UTF8.GetString(data), ep.Address.ToString()));
                while (_inbox.Count > 64) _inbox.TryDequeue(out _);
            }
            catch (SocketException e)
            {
                if (_stop) break;
                if (e.SocketErrorCode == SocketError.TimedOut || e.SocketErrorCode == SocketError.WouldBlock) continue;
                _threadError = e.SocketErrorCode.ToString();
                Thread.Sleep(500);
            }
            catch (ObjectDisposedException) { break; }
            catch (Exception e)
            {
                if (_stop) break;
                _threadError = e.Message;
                Thread.Sleep(500);
            }
        }
    }

    /// <summary>主线程每帧调用：解析收到的信标、清掉过期条目。</summary>
    public void Pump()
    {
        float now = Time.realtimeSinceStartup;
        while (_inbox.TryDequeue(out var kv))
        {
            string line = (kv.Key ?? "").Trim();
            int nl = line.IndexOf('\n');
            if (nl > 0) line = line.Substring(0, nl).Trim();        // 一行 JSON
            if (line.Length == 0 || line[0] != '{') continue;
            Beacon b;
            try { b = JsonUtility.FromJson<Beacon>(line); }
            catch { continue; }
            if (b == null || b.m1web != 1) continue;
            string url = (b.url ?? "").Trim().TrimEnd('/');
            if (!Uri.TryCreate(url, UriKind.Absolute, out var u) || (u.Scheme != "http" && u.Scheme != "https")) continue;
            if (u.IsLoopback) continue;                              // 指向头显自己：没有意义
            BeaconsSeen++;
            Entry e = _entries.Find(x => x.url == url);
            if (e == null)
            {
                if (_entries.Count >= MaxEntries) continue;
                e = new Entry { url = url };
                _entries.Add(e);
                Debug.Log($"[LanDiscovery] 发现 {b.name} {url}（relay={b.relay} target={b.target}，来自 {kv.Value}）");
            }
            e.name = string.IsNullOrWhiteSpace(b.name) ? u.Host : b.name.Trim();
            e.host = u.Host;
            e.relay = b.relay;
            e.target = b.target ?? "";
            e.from = kv.Value;
            e.lastSeen = now;
        }
        for (int i = _entries.Count - 1; i >= 0; i--)        // 每帧调用：不用 RemoveAll(lambda)，免得每帧分配
            if (now - _entries[i].lastSeen > ValidSeconds) _entries.RemoveAt(i);
    }

    /// <summary>当前有效的条目（最后一次信标在 10 秒内），按名字、地址排序。</summary>
    public List<Entry> Valid()
    {
        float now = Time.realtimeSinceStartup;
        var list = _entries.FindAll(x => now - x.lastSeen <= ValidSeconds);
        list.Sort((a, b) =>
        {
            int c = string.Compare(a.name, b.name, StringComparison.OrdinalIgnoreCase);
            return c != 0 ? c : string.CompareOrdinal(a.url, b.url);
        });
        return list;
    }

    // ── Android：WifiManager.MulticastLock ──
    // 没有它，很多 Android 设备的 Wi-Fi 驱动会在省电时丢掉发给本机以外的广播 / 组播包
    private void AcquireMulticastLock()
    {
        if (_mcLock != null || Application.platform != RuntimePlatform.Android || Application.isEditor) return;
        try
        {
            using (var up = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var act = up.GetStatic<AndroidJavaObject>("currentActivity"))
            using (var ctx = act.Call<AndroidJavaObject>("getApplicationContext"))
            using (var wifi = ctx.Call<AndroidJavaObject>("getSystemService", "wifi"))
            {
                if (wifi == null) { Debug.LogWarning("[LanDiscovery] 取不到 WifiManager"); return; }
                _mcLock = wifi.Call<AndroidJavaObject>("createMulticastLock", "m1web-discovery");
                _mcLock.Call("setReferenceCounted", false);
                _mcLock.Call("acquire");
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning("[LanDiscovery] 获取 MulticastLock 失败（照常监听，可能收不到广播）：" + e.Message);
            try { _mcLock?.Dispose(); } catch { }
            _mcLock = null;
        }
    }

    private void ReleaseMulticastLock()
    {
        if (_mcLock == null) return;
        try { if (_mcLock.Call<bool>("isHeld")) _mcLock.Call("release"); }
        catch (Exception e) { Debug.LogWarning("[LanDiscovery] 释放 MulticastLock 失败：" + e.Message); }
        try { _mcLock.Dispose(); } catch { }
        _mcLock = null;
    }

#if UNITY_EDITOR
    // ── 编辑器截图钩子（M1UiSnapshot）：不开端口，直接塞条目 / 监听状态 ──
    public void EditorSet(bool listening, float listeningForSec, params (string name, string url, bool relay, string target)[] entries)
    {
        float now = Time.realtimeSinceStartup;
        Listening = listening;
        ListeningSince = listening ? now - listeningForSec : -1f;
        _startError = "";
        _entries.Clear();
        foreach (var x in entries)
        {
            Uri.TryCreate(x.url, UriKind.Absolute, out var u);
            _entries.Add(new Entry { name = x.name, url = x.url, host = u != null ? u.Host : x.url, relay = x.relay,
                                     target = x.target, from = u != null ? u.Host : "", lastSeen = now });
        }
    }
#endif
}
