// ConnectionPanel.cs
// 头显内的连接设置面板（规格 v3 §P2，2026-11-25）。
//
// 打开：空闲卡片上的「接続設定」按钮（只在空闲时——非 sequence 模式、StimulusPlayer 没接管天空盒——可见、可点；
// 实验一开始 StimulusPlayer.Takeover 就把面板关掉）。手柄射线 + 扳机（或 A）操作，编辑器 Play 模式下用鼠标。
// 文案 ja / zh / en，跟随 StimulusPlayer 的语言（headset_lang，未连上后端前默认 ja）。
//
// 内容（自上而下）：
//   标题「接続設定」+ 右上「閉じる」
//   现在的连接：方式、地址、状态（○ 接続済み + 往復 ms / × 接続できません + 原因；failover 在用备用地址时加一行说明）
//   选项：「USB（PC 経由）」「Wi-Fi：サーバー（nas.makurochan.com）」
//         「Wi-Fi：同じネットワークの PC」+ 自动发现列表（名字 + IP，信标 10 秒内有效，最多 4 项）；
//         开始监听 4 秒内没发现显示「探しています…」，之后显示「見つかりません（会場の Wi-Fi が…）」
//   底部结果行：测试中 / 切换成功 / 失败原因（USB 失败时加「PC で quest.ps1 up を実行してください」）
// 选择 → GET <url>/health（3 秒超时，HTTP 200 = 通）→ 通了才 BackendConfig.SetConnection（写 PlayerPrefs、立即切换、
// 中止旧地址上的在途请求）；不通保持原地址并显示原因。测试期间不接受别的选择。
// 自动发现（LanDiscovery，UDP 9599）：面板打开期间 + 空闲且当前连接失败时（BackgroundDiscovery）监听，都不需要时 3 秒后停止。
//
// 尺寸：与空闲卡片同在 1.6 m（打开时空闲卡片让位），1 画布单位 = 0.85 mm；宽 1300（1.1 m ≈ 38°），
// 高随内容（约 950–1150 ≈ 29–34°）。文字 34–52 号（≈ 1.0–1.6°）；选项按钮高 92（≈ 2.8°），发现列表按钮高 84。
// Unity 旧版 Text 只在空格处换行：含空格的日文长句一律手动换行（否则会在「Wi-Fi が」这类空格处断成很短的一行）。

using System.Collections;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.Networking;
using UnityEngine.UI;

public class ConnectionPanel
{
    /// <summary>当前连接的状态（由 StimulusPlayer 提供）。</summary>
    public struct Status
    {
        public string mode, url, preferred, error;
        public bool connected, starting;
        public long rttMs;                              // 最近一次成功轮询的往返时间；&lt; 0 = 没有
    }

    private class Btn
    {
        public Image img, ring; public BoxCollider col; public Text label, tag;
        public string kind; public int idx; public bool center;
    }

    private enum ResKind { None, Testing, Ok, Fail }

    public const float Dist = 1.6f, YOffset = -0.05f;
    public const int HealthTimeoutSec = 3;
    private const float Unit = 0.00085f;                // m / 画布单位（比空闲卡片的 0.75 mm 大一号：正文 38 号 ≈ 1.16°）
    private const float W = 1300f, PadX = 50f, PadTop = 32f, PadBottom = 34f;
    private const float CloseW = 230f, CloseH = 72f, BtnH = 92f, EntryH = 84f, BtnGap = 12f, HeadH = 46f, LanHeadH = 52f;
    private const int FsTitle = 52, FsInfo = 38, FsHead = 34, FsBtn = 42, FsTag = 34, FsNote = 36, FsResult = 38;
    private const int MaxEntries = 4;
    private const float SearchGrace = 4f;               // 开始监听后这么久内没发现：显示「探しています…」而不是「見つかりません」
    private const float StopListenAfter = 3f;

    // 外观（与自评面板 / 说明卡片同一套）
    private static readonly Color Bg = new Color(0.05f, 0.06f, 0.08f, 0.94f);
    private static readonly Color BtnIdle = new Color(0.15f, 0.17f, 0.22f, 1f);
    private static readonly Color BtnHover = new Color(0.25f, 0.30f, 0.39f, 1f);
    private static readonly Color BtnCur = new Color(0.16f, 0.36f, 0.72f, 1f);
    private static readonly Color BtnCurHover = new Color(0.24f, 0.46f, 0.86f, 1f);
    private static readonly Color RingHover = new Color(0.55f, 0.76f, 1f, 1f);
    private static readonly Color RingNone = new Color(1f, 1f, 1f, 0f);
    private static readonly Color RingTest = new Color(1f, 0.76f, 0.38f, 1f);
    private static readonly Color TxtMain = new Color(0.95f, 0.96f, 0.98f, 1f);
    private static readonly Color TxtMuted = new Color(0.62f, 0.66f, 0.74f, 1f);
    private static readonly Color TxtOk = new Color(0.45f, 0.87f, 0.55f, 1f);
    private static readonly Color TxtWarn = new Color(1f, 0.76f, 0.38f, 1f);

    private readonly MonoBehaviour _host;
    private readonly OVRCameraRig _rig;
    private readonly Camera _eye;
    private readonly System.Func<string> _lang;
    private readonly System.Action<GameObject, float, float> _placeInFront;
    private readonly System.Func<Status> _status;
    private readonly System.Func<bool> _canOpen;
    private readonly System.Func<Transform> _eyeAnchor;
    private readonly LanDiscovery _disc = new LanDiscovery();

    private GameObject _root;
    private RectTransform _rect;
    private BoxCollider _rootCol;
    private Text _title, _curHead, _curBody, _chooseHead, _lanHead, _lanState, _none, _result;
    private Image _rule1, _rule2;
    private Btn _close, _btnUsb, _btnServer;
    private readonly List<Btn> _entryBtns = new List<Btn>();
    private readonly List<Btn> _panelBtns = new List<Btn>();
    private List<LanDiscovery.Entry> _shown = new List<LanDiscovery.Entry>();   // 当前列表里显示的条目（按钮 idx 对应）
    private float _h = 1000f;
    private LineRenderer _laser;

    // 空闲卡片上的「接続設定」按钮
    private Btn _idleBtn;
    private BoxCollider _idleCardCol;

    private float _nextRefresh, _lastWantListen = -100f, _lastClickAt = -10f;
    private Btn _hover;

    // 测试 / 结果
    private ResKind _res = ResKind.None;
    private string _resMode = "", _resUrl = "", _resReason = "", _resOld = "";
    private long _resRtt = -1;
    private bool _resSame, _resFileNote;
    private bool _testing;

    /// <summary>空闲且当前连接失败时也监听信标（StimulusPlayer 每次刷新空闲卡片时设置）。</summary>
    public bool BackgroundDiscovery { get; set; }

    public bool IsOpen => _root != null && _root.activeSelf;
    public GameObject Root => _root;

    private string L(string zh, string ja, string en) => StimText.L(_lang(), zh, ja, en);

    public ConnectionPanel(MonoBehaviour host, OVRCameraRig rig, Camera eye, System.Func<string> lang,
                           System.Action<GameObject, float, float> placeInFront, System.Func<Transform> eyeAnchor,
                           System.Func<Status> status, System.Func<bool> canOpen)
    {
        _host = host; _rig = rig; _eye = eye; _lang = lang; _placeInFront = placeInFront; _eyeAnchor = eyeAnchor;
        _status = status; _canOpen = canOpen;
        Build();

        var lgo = new GameObject("StimPlayerConnPointer");
        _laser = lgo.AddComponent<LineRenderer>();
        _laser.widthMultiplier = 0.005f; _laser.positionCount = 2; _laser.useWorldSpace = true;
        var sh = Shader.Find("Sprites/Default") ?? Shader.Find("Unlit/Color");
        if (sh != null) _laser.material = new Material(sh);
        _laser.startColor = _laser.endColor = new Color(0.4f, 0.7f, 1f, 0.9f);
        _laser.enabled = false;
    }

    // ── 构建 ─────────────────────────────────────────────────────────
    private void Build()
    {
        _root = new GameObject("StimPlayerConnPanel");
        var canvas = _root.AddComponent<Canvas>();
        canvas.renderMode = RenderMode.WorldSpace;
        canvas.worldCamera = _eye;
        _rect = _root.GetComponent<RectTransform>();
        _rect.sizeDelta = new Vector2(W, _h);
        _root.transform.localScale = Vector3.one * Unit;
        _rootCol = _root.AddComponent<BoxCollider>();   // 射线停在面板表面（激光不穿过面板）

        var bg = NewImage(_rect, "Bg", Bg, 40f);
        var bgr = bg.rectTransform;
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;

        _title = Txt("Title", FsTitle, TxtMain, TextAnchor.MiddleLeft);
        _close = MakeButton(_rect, "close", 0, true, FsTag + 4);
        _rule1 = TopImage("Rule1", new Color(1f, 1f, 1f, 0.14f));
        _curHead = Txt("CurHead", FsHead, TxtMuted, TextAnchor.MiddleLeft);
        _curBody = Txt("CurBody", FsInfo, TxtMain, TextAnchor.UpperLeft);
        _curBody.lineSpacing = 1.05f;
        _chooseHead = Txt("ChooseHead", FsHead, TxtMuted, TextAnchor.MiddleLeft);
        _btnUsb = MakeButton(_rect, "usb", 0, false, FsBtn);
        _btnServer = MakeButton(_rect, "server", 0, false, FsBtn);
        _lanHead = Txt("LanHead", FsBtn - 2, TxtMain, TextAnchor.MiddleLeft);
        _lanState = Txt("LanState", FsTag, TxtMuted, TextAnchor.MiddleRight);
        for (int i = 0; i < MaxEntries; i++) _entryBtns.Add(MakeButton(_rect, "lan", i, false, FsBtn - 2));
        _none = Txt("NoneFound", FsNote, TxtWarn, TextAnchor.UpperLeft);
        _rule2 = TopImage("Rule2", new Color(1f, 1f, 1f, 0.14f));
        _result = Txt("Result", FsResult, TxtMain, TextAnchor.UpperLeft);
        _result.lineSpacing = 1.05f;
        _panelBtns.Add(_close); _panelBtns.Add(_btnUsb); _panelBtns.Add(_btnServer); _panelBtns.AddRange(_entryBtns);
        _root.SetActive(false);
    }

    private Text Txt(string name, int size, Color c, TextAnchor a)
    {
        var t = StimUi.MakeText(_rect, "", size, Vector2.zero, new Vector2(100f, 50f), c, a);
        t.name = name;
        TopAnchor(t.rectTransform);
        return t;
    }

    private Image TopImage(string name, Color c)
    {
        var img = NewImage(_rect, name, c, 0f);
        TopAnchor(img.rectTransform);
        return img;
    }

    private static void TopAnchor(RectTransform rt)
    {
        rt.anchorMin = rt.anchorMax = new Vector2(0.5f, 1f);
        rt.pivot = new Vector2(0.5f, 0.5f);
    }

    private static Image NewImage(RectTransform parent, string name, Color color, float radius)
    {
        var go = new GameObject(name);
        go.transform.SetParent(parent, false);
        go.AddComponent<RectTransform>();
        var img = go.AddComponent<Image>();
        if (radius > 0f) ModernUI.Round(img, radius);
        img.color = color;
        img.raycastTarget = false;
        return img;
    }

    // 按钮：圆角底 + 描边 + 左对齐主标签 + 右对齐小标签（center = 只有居中的主标签）
    private Btn MakeButton(RectTransform parent, string kind, int idx, bool center, int fs)
    {
        var go = new GameObject($"Btn_{kind}_{idx}");
        go.transform.SetParent(parent, false);
        var r = go.AddComponent<RectTransform>();
        TopAnchor(r);
        r.sizeDelta = new Vector2(100f, 100f);
        var img = go.AddComponent<Image>();
        ModernUI.Round(img, 20f);
        img.color = BtnIdle;
        img.raycastTarget = false;
        var col = go.AddComponent<BoxCollider>();

        var rg = new GameObject("Ring");
        rg.transform.SetParent(r, false);
        var rr = rg.AddComponent<RectTransform>();
        rr.anchorMin = Vector2.zero; rr.anchorMax = Vector2.one; rr.offsetMin = rr.offsetMax = Vector2.zero;
        var ring = rg.AddComponent<Image>();
        ModernUI.Ring(ring, 20f, Mathf.RoundToInt(5f * 64f / 20f));
        ring.color = RingNone;
        ring.raycastTarget = false;

        var label = StimUi.MakeText(r, "", fs, Vector2.zero, Vector2.one, TxtMain,
                                    center ? TextAnchor.MiddleCenter : TextAnchor.MiddleLeft);
        label.name = "Label";
        Stretch(label.rectTransform, center ? 8f : 28f, center ? 8f : 28f);
        Text tag = null;
        if (!center)
        {
            tag = StimUi.MakeText(r, "", FsTag, Vector2.zero, Vector2.one, TxtMuted, TextAnchor.MiddleRight);
            tag.name = "Tag";
            Stretch(tag.rectTransform, 28f, 28f);
        }
        return new Btn { img = img, ring = ring, col = col, label = label, tag = tag, kind = kind, idx = idx, center = center };
    }

    private static void Stretch(RectTransform rt, float padL, float padR)
    {
        rt.anchorMin = Vector2.zero; rt.anchorMax = Vector2.one;
        rt.offsetMin = new Vector2(padL, 0f); rt.offsetMax = new Vector2(-padR, 0f);
    }

    // 上沿锚定的布局：top = 距面板上沿，cx = 相对面板中心
    private static void Put(RectTransform rt, float cx, float top, float w, float h)
    {
        rt.anchoredPosition = new Vector2(cx, -top - h / 2f);
        rt.sizeDelta = new Vector2(w, h);
    }

    private static void Put(Btn b, float cx, float top, float w, float h)
    {
        Put((RectTransform)b.img.transform, cx, top, w, h);
        b.col.size = new Vector3(w, h, 10f);
    }

    // 文字按宽度换行后需要的高度
    private static float FitHeight(Text t, float w)
    {
        t.rectTransform.sizeDelta = new Vector2(w, 10f);
        return Mathf.Ceil(t.preferredHeight) + 4f;
    }

    /// <summary>
    /// 在空闲卡片上放「接続設定」按钮（卡片画布坐标，中心原点）；同时给卡片加一个碰撞体，射线指着卡片时显示激光。
    /// </summary>
    public void AttachIdleButton(RectTransform card, Vector2 center, Vector2 size)
    {
        _idleBtn = MakeButton(card, "idle", 0, true, 38);
        var r = (RectTransform)_idleBtn.img.transform;
        r.anchorMin = r.anchorMax = new Vector2(0.5f, 0.5f);
        r.anchoredPosition = center;
        r.sizeDelta = size;
        _idleBtn.col.size = new Vector3(size.x, size.y, 10f);
        _idleCardCol = card.gameObject.AddComponent<BoxCollider>();
        _idleCardCol.size = new Vector3(card.sizeDelta.x, card.sizeDelta.y, 2f);
        UpdateIdleButton(true);
    }

    /// <summary>空闲卡片刷新时调用：按钮文字跟语言走；不允许打开（sequence 中）时隐藏。</summary>
    public void UpdateIdleButton(bool cardVisible)
    {
        if (_idleBtn == null) return;
        bool show = _canOpen();
        if (_idleBtn.img.gameObject.activeSelf != show) _idleBtn.img.gameObject.SetActive(show);
        _idleBtn.label.text = L("连接设置", "接続設定", "Connection");
        if (!cardVisible || !show) return;
        bool hov = _hover == _idleBtn;
        ModernUI.SetState(_idleBtn.img, hov ? BtnCurHover : BtnCur, hov);
        _idleBtn.ring.color = hov ? RingHover : RingNone;
    }

    // ── 打开 / 关闭 ─────────────────────────────────────────────────
    public void Open()
    {
        if (_root == null || IsOpen || !_canOpen()) return;
        if (!_testing) { _res = ResKind.None; }
        _hover = null;
        Refresh();
        _placeInFront(_root, Dist, YOffset);
        _root.SetActive(true);
        Debug.Log("[ConnPanel] 打开连接设置");
    }

    public void Close()
    {
        if (_laser != null) _laser.enabled = false;
        _hover = null;
        if (!IsOpen) return;
        _root.SetActive(false);
        Debug.Log("[ConnPanel] 关闭连接设置");
    }

    /// <summary>App 退出 / 暂停：停止监听（释放 MulticastLock），需要时 Tick 会重新开始。</summary>
    public void StopDiscovery() => _disc.Stop();

    /// <summary>当前有效的发现条目（空闲卡片提示用）。</summary>
    public List<LanDiscovery.Entry> Discovered => _disc.Valid();

    // ── 每帧 ─────────────────────────────────────────────────────────
    /// <param name="idleCardVisible">空闲卡片正显示（它上面的「接続設定」按钮可点）</param>
    public void Tick(bool idleCardVisible)
    {
        float now = Time.realtimeSinceStartup;
        if (IsOpen && !_canOpen()) Close();              // 实验开始了（防御：Takeover 时 StimulusPlayer 已经关过）

        // 自动发现：面板打开 / 空闲且连接失败时监听，都不需要了 3 秒后停
        _disc.Pump();
        if (IsOpen || (BackgroundDiscovery && idleCardVisible))
        {
            _lastWantListen = now;
            if (!_disc.Listening) _disc.Start();
        }
        else if (_disc.Listening && now - _lastWantListen > StopListenAfter) _disc.Stop();

        if (IsOpen)
        {
            if (now >= _nextRefresh) { _nextRefresh = now + 0.25f; Refresh(); }
            Transform eye = _eyeAnchor();
            if (eye != null)
            {
                Vector3 fwd = eye.forward; fwd.y = 0f;
                if (fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _root.transform.forward) > 45f)
                    _placeInFront(_root, Dist, YOffset);
            }
        }

        bool idleBtn = !IsOpen && idleCardVisible && _idleBtn != null && _idleBtn.img.gameObject.activeInHierarchy;
        if (!IsOpen && !idleBtn) { if (_laser.enabled) _laser.enabled = false; _hover = null; return; }
        if (!GetRay(out Ray ray, out bool click, out bool ctrl)) { _laser.enabled = false; return; }

        // RaycastAll：只认本面板（或空闲卡片）的碰撞体；激光停在最近的那个上
        Btn hover = null;
        bool hitOurs = false;
        Vector3 end = ray.origin + ray.direction * 3f;
        float best = float.MaxValue, bestBtn = float.MaxValue;
        foreach (var hit in Physics.RaycastAll(ray, 50f))
        {
            Btn b = null;
            if (IsOpen)
            {
                foreach (var x in _panelBtns)
                    if (x.col == hit.collider && x.img.gameObject.activeInHierarchy) { b = x; break; }
                if (b == null && hit.collider != _rootCol) continue;
            }
            else
            {
                if (hit.collider == _idleBtn.col) b = _idleBtn;
                else if (hit.collider != _idleCardCol) continue;
            }
            hitOurs = true;
            if (hit.distance < best) { best = hit.distance; end = hit.point; }
            if (b != null && hit.distance < bestBtn) { bestBtn = hit.distance; hover = b; }
        }
        _laser.enabled = ctrl && (IsOpen || hitOurs);
        if (_laser.enabled) { _laser.SetPosition(0, ray.origin); _laser.SetPosition(1, end); }
        if (hover != _hover)
        {
            _hover = hover;
            if (IsOpen) RefreshButtons(); else UpdateIdleButton(true);
        }
        if (click && hover != null && now - _lastClickAt > 0.3f)
        {
            _lastClickAt = now;
            ModernUI.Press(hover.img);
            OnButton(hover);
        }
    }

    private bool GetRay(out Ray ray, out bool click, out bool ctrl)
    {
        ray = default; click = false;
        ctrl = RatingPanel.ControllerConnected && _rig != null;
        if (ctrl)
        {
            var c = OVRInput.GetConnectedControllers();
            Transform aim = (c & OVRInput.Controller.RTouch) != 0 ? _rig.rightHandAnchor : _rig.leftHandAnchor;
            if (aim == null) return false;
            ray = new Ray(aim.position, aim.forward);
            click = OVRInput.GetDown(OVRInput.Button.PrimaryIndexTrigger)
                 || OVRInput.GetDown(OVRInput.Button.SecondaryIndexTrigger)
                 || OVRInput.GetDown(OVRInput.Button.One);
            return true;
        }
        if (!Application.isEditor || _eye == null || Mouse.current == null) return false;
        ray = _eye.ScreenPointToRay(Mouse.current.position.ReadValue());
        click = Mouse.current.leftButton.wasPressedThisFrame;
        return true;
    }

    private void OnButton(Btn b)
    {
        switch (b.kind)
        {
            case "idle": Open(); return;
            case "close": Close(); return;
        }
        if (_testing) return;                            // 测试中不接受别的选择
        switch (b.kind)
        {
            case "usb": StartTest(BackendConfig.ModeUsb, BackendConfig.UsbUrl); break;
            case "server": StartTest(BackendConfig.ModeServer, BackendConfig.DefaultBaseUrl); break;
            case "lan":
                if (b.idx < _shown.Count) StartTest(BackendConfig.ModeLan, _shown[b.idx].url);
                break;
        }
    }

    // ── 测试 GET <url>/health，通了才切换 ────────────────────────────
    private void StartTest(string mode, string url)
    {
        if (_testing) return;
        _host.StartCoroutine(TestRoutine(mode, url.Trim().TrimEnd('/')));
    }

    private IEnumerator TestRoutine(string mode, string url)
    {
        _testing = true;
        _res = ResKind.Testing; _resMode = mode; _resUrl = url; _resReason = ""; _resRtt = -1;
        _resOld = BackendConfig.BaseUrl;
        Refresh();
        Debug.Log($"[ConnPanel] 测试 {mode} {url}/health");
        bool ok;
        string reason;
        long rtt;
        using (var req = UnityWebRequest.Get(url + "/health"))
        {
            req.timeout = HealthTimeoutSec;
            long t0 = StimNet.NowMs();
            yield return req.SendWebRequest();
            rtt = StimNet.NowMs() - t0;
            ok = req.result == UnityWebRequest.Result.Success && req.responseCode == 200;
            reason = ok ? "" : ReasonFor(req.result == UnityWebRequest.Result.ProtocolError || req.result == UnityWebRequest.Result.Success
                                         ? "HTTP " + req.responseCode : req.error, mode);
        }
        _testing = false;
        if (ok && !_canOpen())
        {
            // 测试期间实验开始了：不在运行中换地址
            ok = false;
            reason = L("实验已开始，未切换", "実験が始まったため切り替えませんでした", "The experiment started; not switched");
        }
        if (ok)
        {
            _resSame = url == BackendConfig.BaseUrl && BackendConfig.ConnMode == mode;
            BackendConfig.SetConnection(mode, url);
            _resFileNote = BackendConfig.FileOverrideActive;
            _res = ResKind.Ok; _resRtt = rtt;
            Debug.Log($"[ConnPanel] {url}/health 通（{rtt} ms）→ 切换到 {mode}");
        }
        else
        {
            _res = ResKind.Fail; _resReason = reason; _resRtt = -1;
            Debug.LogWarning($"[ConnPanel] {url}/health 不通（{reason}），保持 {BackendConfig.BaseUrl}");
        }
        if (IsOpen) Refresh();
    }

    /// <summary>把 UnityWebRequest 的错误 / HTTP 状态码换成给人看的原因（中继模式下的 502 / 504 = 笔记本到不了服务器）。</summary>
    public string ReasonFor(string raw, string mode)
    {
        raw = (raw ?? "").Trim();
        if (raw.Length == 0) return L("未知错误", "不明なエラー", "unknown error");
        string low = raw.ToLowerInvariant();
        if (low.StartsWith("http "))
        {
            string code = raw.Substring(5);
            if ((code == "502" || code == "503" || code == "504") && mode != BackendConfig.ModeServer)
                return L($"HTTP {code}（电脑连不上服务器）", $"HTTP {code}（PC からサーバーに届きません）",
                         $"HTTP {code} (the PC cannot reach the server)");
            return "HTTP " + code;
        }
        if (low.Contains("timeout") || low.Contains("timed out"))
            return L($"超时（{HealthTimeoutSec} 秒）", $"タイムアウト（{HealthTimeoutSec} 秒）", $"timed out ({HealthTimeoutSec} s)");
        if (low.Contains("resolve"))
            return L("无法解析域名（DNS）", "名前解決できません（DNS）", "cannot resolve host (DNS)");
        if (low.Contains("cannot connect") || low.Contains("refused") || low.Contains("unreachable"))
            return L("连接不上", "接続できません", "cannot connect");
        if (low == "bad response")
            return L("响应不是本系统", "応答が不正です", "unexpected response");
        return raw;
    }

    // ── 内容 / 布局 ─────────────────────────────────────────────────
    public string ModeLabel(string mode)
    {
        switch (mode)
        {
            case BackendConfig.ModeUsb: return L("USB（经电脑）", "USB（PC 経由）", "USB (via PC)");
            case BackendConfig.ModeLan: return L("Wi-Fi：同一网络的电脑", "Wi-Fi：同じネットワークの PC", "Wi-Fi: PC on the same network");
            default:
                string h = BackendConfig.DefaultHost;
                return L($"Wi-Fi：服务器（{h}）", $"Wi-Fi：サーバー（{h}）", $"Wi-Fi: server ({h})");
        }
    }

    /// <summary>短名（空闲卡片一行里放得下地址）。</summary>
    public string ModeShort(string mode)
    {
        switch (mode)
        {
            case BackendConfig.ModeUsb: return L("USB（经电脑）", "USB（PC 経由）", "USB (via PC)");
            case BackendConfig.ModeLan: return L("Wi-Fi・同一网络的电脑", "Wi-Fi・同じネットワークの PC", "Wi-Fi, PC on this network");
            default: return L("Wi-Fi・服务器", "Wi-Fi・サーバー", "Wi-Fi, server");
        }
    }

    private static string Hex(Color c) => "#" + ColorUtility.ToHtmlStringRGB(c);
    private static string Col(string s, Color c) => $"<color={Hex(c)}>{s}</color>";

    private Status CurrentStatus()
    {
#if UNITY_EDITOR
        if (_editorStatus.HasValue) return _editorStatus.Value;
#endif
        return _status();
    }

    private string CurrentText(Status st)
    {
        string sep = L("：", "：", ": ");
        string s = L("方式", "方式", "Mode") + sep + ModeLabel(st.mode) + "\n"
                 + L("地址", "アドレス", "Address") + sep + st.url + "\n"
                 + L("状态", "状態", "Status") + sep;
        if (st.connected)
            s += Col(L("○ 已连接", "○ 接続済み", "○ connected"), TxtOk)
               + (st.rttMs >= 0 ? L($"　往返 {st.rttMs} ms", $"　往復 {st.rttMs} ms", $" · RTT {st.rttMs} ms") : "");
        else if (st.starting)
            s += L("连接中…", "接続中…", "connecting…");
        else
            s += Col(L("× 连接失败", "× 接続できません", "× not connected"), TxtWarn)
               + (string.IsNullOrEmpty(st.error) ? "" : L("　", "　", " - ") + ReasonFor(st.error, st.mode));
        // failover：设定的地址不通，正在用备用（服务器）地址
        if (!string.IsNullOrEmpty(st.preferred) && st.preferred != st.url)
            s += "\n" + Col(L("※ 设定的地址不通，暂时改用上面的地址\n　设定的地址：",
                              "※ 設定した接続先に届かないため、一時的に切り替えています\n　設定した接続先：",
                              "* Chosen address unreachable; using the one above for now\n  Chosen: ") + st.preferred, TxtMuted);
        return s;
    }

    private string TagFor(string mode, string url, Status st)
    {
        if (_testing && _resMode == mode && _resUrl == url) return Col(L("测试中…", "テスト中…", "testing…"), TxtWarn);
        if (st.mode == mode && st.url == url) return L("当前", "現在", "current");
        return "";
    }

    private bool IsCurrent(string mode, string url, Status st) => st.mode == mode && st.url == url;

    private string LanStateText()
    {
        if (_disc.Error.Length > 0 && !_disc.Listening)
            return Col(L("无法接收（UDP 9599）", "受信できません（UDP 9599）", "cannot listen (UDP 9599)"), TxtWarn);
        return _disc.Listening ? L("搜索中…", "探しています…", "searching…") : "";
    }

    private bool Searching => _disc.Listening && _disc.ListeningSince >= 0f
                              && Time.realtimeSinceStartup - _disc.ListeningSince < SearchGrace;

    private string ResultText(Status st)
    {
        switch (_res)
        {
            case ResKind.Testing:
                return L($"正在测试连接…\n{_resUrl}/health", $"接続をテストしています…\n{_resUrl}/health",
                         $"Testing the connection…\n{_resUrl}/health");
            case ResKind.Ok:
            {
                string rtt = _resRtt >= 0 ? L($"（往返 {_resRtt} ms）", $"（往復 {_resRtt} ms）", $" (RTT {_resRtt} ms)") : "";
                string s = Col(_resSame ? L("○ 连接正常", "○ 接続を確認しました", "○ Connection OK")
                                        : L("○ 已切换：", "○ 切り替えました：", "○ Switched to ") + ModeLabel(_resMode), TxtOk) + rtt;
                if (_resFileNote)
                    s += "\n" + Col(L("※ 有 backend_url.txt，重启后仍以它为准", "※ backend_url.txt があるため、再起動後はそちらが優先されます",
                                      "* backend_url.txt exists and takes priority after a restart"), TxtMuted);
                return s;
            }
            case ResKind.Fail:
            {
                string s = Col(L("× 无法连接：", "× 接続できません：", "× Cannot connect: ") + _resReason, TxtWarn);
                string hint = _resMode == BackendConfig.ModeUsb
                    ? L("请在电脑上运行 quest.ps1 up", "PC で quest.ps1 up を実行してください", "Run quest.ps1 up on the PC")
                    : _resMode == BackendConfig.ModeLan
                        ? L("请检查电脑的 start_relay.bat 与防火墙", "PC の start_relay.bat とファイアウォールを確認してください",
                            "Check start_relay.bat and the firewall on the PC")
                        : L("请检查头显的 Wi-Fi 连接", "ヘッドセットの Wi-Fi 接続を確認してください", "Check the headset's Wi-Fi connection");
                s += "\n" + hint;
                s += "\n" + Col(L($"仍使用原来的地址：{_resOld}", $"元の接続のままです：{_resOld}", $"Still using: {_resOld}"), TxtMuted);
                return s;
            }
            default:
                return Col(L("选择后先测试连接，连通了才切换", "選ぶと接続をテストし、つながったときだけ切り替えます",
                             "Choosing an option tests it first and switches only if it works"), TxtMuted);
        }
    }

    private void SetOption(Btn b, string label, string tag, bool current)
    {
        b.label.text = label;
        if (b.tag != null) b.tag.text = tag;
        b.label.fontStyle = current ? FontStyle.Bold : FontStyle.Normal;
    }

    private void Refresh()
    {
        if (_root == null) return;
        var st = CurrentStatus();
        float inner = W - 2 * PadX;
        float left = -W / 2f + PadX;
        float top = PadTop;

        _title.text = L("连接设置", "接続設定", "Connection");
        _close.label.text = L("关闭", "閉じる", "Close");
        float titleW = inner - CloseW - 20f;
        Put(_title.rectTransform, left + titleW / 2f, top, titleW, CloseH);
        Put(_close, W / 2f - PadX - CloseW / 2f, top, CloseW, CloseH);
        top += CloseH + 14f;
        Put(_rule1.rectTransform, 0f, top, inner, 3f);
        top += 3f + 14f;

        _curHead.text = L("当前连接", "現在の接続", "Current connection");
        Put(_curHead.rectTransform, 0f, top, inner, HeadH);
        top += HeadH;
        _curBody.text = CurrentText(st);
        float hb = FitHeight(_curBody, inner);
        Put(_curBody.rectTransform, 0f, top, inner, hb);
        top += hb + 18f;

        _chooseHead.text = L("请选择连接方式", "接続方法を選んでください", "Choose how to connect");
        Put(_chooseHead.rectTransform, 0f, top, inner, HeadH);
        top += HeadH + 10f;
        string usbUrl = BackendConfig.UsbUrl, srvUrl = BackendConfig.DefaultBaseUrl.TrimEnd('/');
        SetOption(_btnUsb, ModeLabel(BackendConfig.ModeUsb), TagFor(BackendConfig.ModeUsb, usbUrl, st),
                  IsCurrent(BackendConfig.ModeUsb, usbUrl, st));
        Put(_btnUsb, 0f, top, inner, BtnH);
        top += BtnH + BtnGap;
        SetOption(_btnServer, ModeLabel(BackendConfig.ModeServer), TagFor(BackendConfig.ModeServer, srvUrl, st),
                  IsCurrent(BackendConfig.ModeServer, srvUrl, st));
        Put(_btnServer, 0f, top, inner, BtnH);
        top += BtnH + 22f;

        _shown = _disc.Valid();
        if (_shown.Count > MaxEntries) _shown.RemoveRange(MaxEntries, _shown.Count - MaxEntries);
        _lanHead.text = ModeLabel(BackendConfig.ModeLan);
        // 右侧「探しています…」：刚开始监听、列表还空时下面那行已经在说「探しています」，这里不重复
        _lanState.text = _shown.Count == 0 && Searching ? "" : LanStateText();
        Put(_lanHead.rectTransform, left + inner * 0.33f, top, inner * 0.66f, LanHeadH);
        Put(_lanState.rectTransform, W / 2f - PadX - inner * 0.17f, top, inner * 0.34f, LanHeadH);
        top += LanHeadH + 6f;
        for (int i = 0; i < _entryBtns.Count; i++)
        {
            var b = _entryBtns[i];
            bool on = i < _shown.Count;
            if (b.img.gameObject.activeSelf != on) b.img.gameObject.SetActive(on);
            if (!on) continue;
            var e = _shown[i];
            string extra = e.relay
                ? (string.IsNullOrEmpty(e.target) ? "" : Col(L($"  中继 → {e.target}", $"  中継 → {e.target}", $"  relay → {e.target}"), TxtMuted))
                : Col(L("  非中继（本机后端）", "  中継なし（この PC のバックエンド）", "  no relay (local backend)"), TxtWarn);
            string tag = TagFor(BackendConfig.ModeLan, e.url, st);
            SetOption(b, e.name + $"<size={FsTag - 4}>{extra}</size>", e.host + (tag.Length > 0 ? "　" + tag : ""),
                      IsCurrent(BackendConfig.ModeLan, e.url, st));
            Put(b, 0f, top, inner, EntryH);
            top += EntryH + 10f;
        }
        bool noneVis = _shown.Count == 0;
        _none.gameObject.SetActive(noneVis);
        if (noneVis)
        {
            if (Searching || (!_disc.Listening && _disc.Error.Length == 0))
            {
                _none.text = L("正在搜索同一网络中的电脑…", "同じネットワークの PC を探しています…", "Looking for PCs on this network…");
                _none.color = TxtMuted;
            }
            else
            {
                _none.text = L("未找到\n（会场的 Wi-Fi 可能禁止设备之间通信。\n请改用 USB 或服务器连接）",
                               "見つかりません\n（会場の Wi-Fi が端末間通信を禁止している可能性があります。\nUSB かサーバー接続を使ってください）",
                               "None found (the venue Wi-Fi may block device-to-device traffic.\nUse USB or the server connection)");
                _none.color = TxtWarn;
            }
            float hn = FitHeight(_none, inner - 28f);
            Put(_none.rectTransform, 14f, top, inner - 28f, hn);
            top += hn + 10f;
        }
        top += 8f;
        Put(_rule2.rectTransform, 0f, top, inner, 3f);
        top += 3f + 14f;
        _result.text = ResultText(st);
        float hr = FitHeight(_result, inner);
        Put(_result.rectTransform, 0f, top, inner, hr);
        top += hr + PadBottom;

        _h = top;
        _rect.sizeDelta = new Vector2(W, _h);
        _rootCol.size = new Vector3(W, _h, 2f);
        RefreshButtons();
    }

    private void RefreshButtons()
    {
        var st = CurrentStatus();
        foreach (var b in _panelBtns)
        {
            if (!b.img.gameObject.activeSelf) continue;
            bool hov = b == _hover;
            bool cur = false, testing = false, disabled = false;
            if (b.kind != "close")
            {
                string mode = b.kind == "usb" ? BackendConfig.ModeUsb : b.kind == "server" ? BackendConfig.ModeServer : BackendConfig.ModeLan;
                string url = b.kind == "usb" ? BackendConfig.UsbUrl
                           : b.kind == "server" ? BackendConfig.DefaultBaseUrl.TrimEnd('/')
                           : (b.idx < _shown.Count ? _shown[b.idx].url : "");
                cur = IsCurrent(mode, url, st);
                testing = _testing && _resMode == mode && _resUrl == url;
                disabled = _testing && !testing;
            }
            if (disabled) hov = false;
            ModernUI.SetState(b.img, cur ? (hov ? BtnCurHover : BtnCur) : (hov ? BtnHover : BtnIdle), hov);
            b.ring.color = testing ? RingTest : (hov ? RingHover : RingNone);
            b.label.color = disabled ? TxtMuted : TxtMain;
            if (b.tag != null) b.tag.color = cur ? TxtMain : TxtMuted;
        }
    }

    // ── 编辑器截图钩子（M1UiSnapshot；只在编辑器里编译）────────────────
#if UNITY_EDITOR
    private Status? _editorStatus;

    /// <summary>用假的当前连接状态（不碰 BackendConfig / PlayerPrefs）。</summary>
    public void EditorStatus(string mode, string url, bool connected, string error, long rttMs, string preferred = null)
    {
        _editorStatus = new Status { mode = mode, url = url, preferred = preferred ?? url, connected = connected,
                                     starting = false, error = error ?? "", rttMs = rttMs };
    }

    /// <summary>发现列表 / 监听状态（不开端口）。</summary>
    public void EditorDiscovery(bool listening, float listeningForSec, params (string name, string url, bool relay, string target)[] entries)
        => _disc.EditorSet(listening, listeningForSec, entries);

    /// <summary>测试中（不发请求）。</summary>
    public void EditorTesting(string mode, string url)
    {
        _testing = true; _res = ResKind.Testing; _resMode = mode; _resUrl = url; _resOld = CurrentStatus().url;
    }

    /// <summary>测试结果（不发请求、不切换）。</summary>
    public void EditorResult(bool ok, string mode, string url, string rawReason, long rttMs, bool fileNote = false)
    {
        _testing = false;
        _res = ok ? ResKind.Ok : ResKind.Fail; _resMode = mode; _resUrl = url; _resRtt = rttMs; _resSame = false;
        _resFileNote = fileNote;
        _resOld = CurrentStatus().url;
        _resReason = ok ? "" : ReasonFor(rawReason, mode);
    }

    /// <summary>打开面板（不检查 canOpen）并按当前假数据刷新。</summary>
    public void EditorOpen()
    {
        Refresh();
        _placeInFront(_root, Dist, YOffset);
        _root.SetActive(true);
        Refresh();
    }

    public void EditorHoverIdle(bool hover) { _hover = hover ? _idleBtn : null; UpdateIdleButton(true); }

    public void EditorReset()
    {
        _editorStatus = null;
        _testing = false;
        _res = ResKind.None;
        _hover = null;
        _disc.EditorSet(false, 0f);
        if (_root != null) _root.SetActive(false);
    }
#endif
}
