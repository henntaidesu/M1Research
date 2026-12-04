// ConnectionPanel.cs
// 头显内的连接设置面板（规格 v3 §P2，2026-11-25；2026-11-26 起只用 USB）。
//
// 打开：空闲卡片上的「接続設定」按钮（只在空闲时——非 sequence 模式、StimulusPlayer 没接管天空盒——可见、可点；
// 实验一开始 StimulusPlayer.Takeover 就把面板关掉）。手柄射线 + 扳机（或 A）操作，编辑器 Play 模式下用鼠标。
// 文案 ja / zh / en，跟随 StimulusPlayer 的语言（headset_lang，未连上后端前默认 ja）。
//
// 内容（自上而下）：
//   标题「接続設定」+ 右上「閉じる」
//   现在的连接：方式、地址、状态（○ 接続済み + 往復 ms / × 接続できません + 原因）
//   唯一的选项「USB（PC 経由）」：点了就测试（地址 BackendConfig.UsbUrl），通了才 SetConnection（覆盖掉 intent / 文件 /
//   PlayerPrefs 里别的回环端口，回到标准的 127.0.0.1:9500）。Wi-Fi 的「サーバー」「同じネットワークの PC」两项与
//   UDP 9599 自动发现已去掉（2026-11-26：头显不再经 Wi-Fi 连后端）。
//   底部结果行：测试中 / 连接正常 / 失败原因（加「PC で quest.ps1 up を実行してください」）
// 测试 = GET <url>/health（3 秒超时，HTTP 200 且是后端的 {"status":"ok"}）+ VerifySameBackend（GET <url>/m1web.json）：
//   电脑的网页中继到服务器（relay=true 且 target = BackendConfig.ServerAuthority），或不是中继（这台电脑就是跑着
//   start.bat 的服务器）才算通。中继到别的地址 = 数据会进别的后端，拒绝。头显没有 Wi-Fi，无法从头显核对「不是中继的
//   这台电脑就是服务器」，这一项由电脑上的 quest.ps1 doctor / up（后端归属检查）负责。测试期间不接受别的点击。
//
// 空闲卡片上的其他按钮（AttachIdleAction：头显内开始的「実験を開始」，见 StartPanel.cs，2026-12-03）的射线 / 点击
// 也由这里管，空闲卡片上只有一条激光。
//
// 尺寸：与空闲卡片同在 1.6 m（打开时空闲卡片让位），1 画布单位 = 0.85 mm；宽 1300（1.1 m ≈ 38°），高随内容。
// 文字 34–52 号（≈ 1.0–1.6°）；选项按钮高 92（≈ 2.8°）。
// Unity 旧版 Text 只在空格处换行：含空格的日文长句一律手动换行。

using System.Collections;
using System.Collections.Generic;
using System.Text.RegularExpressions;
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

    // GET <网页>/m1web.json（vite-m1web.js）：{"m1web":1,"name":<主机名>,"url":…,"relay":bool,"target":<反代目标 host>}
    [System.Serializable] private class WebInfo { public int m1web; public string name; public string url; public bool relay; public string target; }

    // 后端 /health 的 {"status":"ok"}（经网页反代原样返回）
    private static readonly Regex HealthOkRe = new Regex("\"status\"\\s*:\\s*\"ok\"", RegexOptions.CultureInvariant);

    public const float Dist = 1.6f, YOffset = -0.05f;
    public const int HealthTimeoutSec = 3;
    private const float Unit = 0.00085f;                // m / 画布单位（比空闲卡片的 0.75 mm 大一号：正文 38 号 ≈ 1.16°）
    private const float W = 1300f, PadX = 50f, PadTop = 32f, PadBottom = 34f;
    private const float CloseW = 230f, CloseH = 72f, BtnH = 92f, HeadH = 46f;
    private const int FsTitle = 52, FsInfo = 38, FsHead = 34, FsBtn = 42, FsTag = 34, FsResult = 38;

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

    private GameObject _root;
    private RectTransform _rect;
    private BoxCollider _rootCol;
    private Text _title, _curHead, _curBody, _chooseHead, _result;
    private Image _rule1, _rule2;
    private Btn _close, _btnUsb;
    private readonly List<Btn> _panelBtns = new List<Btn>();
    private float _h = 1000f;
    private LineRenderer _laser;

    // 空闲卡片上的「接続設定」按钮
    private Btn _idleBtn;
    private BoxCollider _idleCardCol;

    // 空闲卡片上的其他按钮（头显内开始的「実験を開始」，2026-12-03）：射线 / 点击也由这里管，不出现两套激光
    private class IdleAction
    {
        public Btn btn; public System.Func<bool> visible; public System.Func<string> label; public System.Action click;
    }
    private readonly List<IdleAction> _idleActions = new List<IdleAction>();
    private static readonly Color BtnGo = new Color(0.12f, 0.50f, 0.30f, 1f);
    private static readonly Color BtnGoHover = new Color(0.17f, 0.62f, 0.38f, 1f);

    private float _nextRefresh, _lastClickAt = -10f;
    private Btn _hover;

    // 测试 / 结果
    private ResKind _res = ResKind.None;
    private string _resMode = "", _resUrl = "", _resReason = "", _resOld = "";
    private long _resRtt = -1;
    private bool _resSame, _resFileNote;
    private bool _testing;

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
        _rule2 = TopImage("Rule2", new Color(1f, 1f, 1f, 0.14f));
        _result = Txt("Result", FsResult, TxtMain, TextAnchor.UpperLeft);
        _result.lineSpacing = 1.05f;
        _panelBtns.Add(_close); _panelBtns.Add(_btnUsb);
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

    /// <summary>
    /// 空闲卡片上再放一个按钮（绿色，居中主标签）：visible() 为假时隐藏，label() 是文字，点了调 click()。
    /// 必须在 AttachIdleButton 之后调用（共用卡片的碰撞体）。
    /// </summary>
    public void AttachIdleAction(RectTransform card, Vector2 center, Vector2 size, System.Func<bool> visible,
                                 System.Func<string> label, System.Action click)
    {
        var b = MakeButton(card, "idle_action", _idleActions.Count, true, 40);
        var r = (RectTransform)b.img.transform;
        r.anchorMin = r.anchorMax = new Vector2(0.5f, 0.5f);
        r.anchoredPosition = center;
        r.sizeDelta = size;
        b.col.size = new Vector3(size.x, size.y, 10f);
        _idleActions.Add(new IdleAction { btn = b, visible = visible, label = label, click = click });
        UpdateIdleButton(true);
    }

    private static bool Active(Btn b) => b != null && b.img.gameObject.activeInHierarchy;

    /// <summary>空闲卡片刷新时调用：按钮文字跟语言走；不允许打开（sequence 中）时隐藏。</summary>
    public void UpdateIdleButton(bool cardVisible)
    {
        foreach (var a in _idleActions)
        {
            bool vis = a.visible();
            if (a.btn.img.gameObject.activeSelf != vis) a.btn.img.gameObject.SetActive(vis);
            a.btn.label.text = a.label();
            if (!cardVisible || !vis) continue;
            bool h = _hover == a.btn;
            ModernUI.SetState(a.btn.img, h ? BtnGoHover : BtnGo, h);
            a.btn.ring.color = h ? RingHover : RingNone;
        }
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

    // ── 每帧 ─────────────────────────────────────────────────────────
    /// <param name="idleCardVisible">空闲卡片正显示（它上面的「接続設定」按钮可点）</param>
    public void Tick(bool idleCardVisible)
    {
        float now = Time.realtimeSinceStartup;
        if (IsOpen && !_canOpen()) Close();              // 实验开始了（防御：Takeover 时 StimulusPlayer 已经关过）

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

        bool idleBtn = !IsOpen && idleCardVisible && _idleCardCol != null
                       && (Active(_idleBtn) || _idleActions.Exists(a => Active(a.btn)));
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
                if (Active(_idleBtn) && hit.collider == _idleBtn.col) b = _idleBtn;
                else
                {
                    foreach (var a in _idleActions)
                        if (Active(a.btn) && hit.collider == a.btn.col) { b = a.btn; break; }
                    if (b == null && hit.collider != _idleCardCol) continue;
                }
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
            case "idle_action":
                foreach (var a in _idleActions)
                    if (a.btn == b) { a.click?.Invoke(); return; }
                return;
            case "close": Close(); return;
            case "usb": if (!_testing) StartTest(BackendConfig.ModeUsb, BackendConfig.UsbUrl); return;
        }
    }

    // ── 测试 GET <url>/health + /m1web.json，通了才切换 ─────────────────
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
            // 200 但不是后端的 {"status":"ok"}（别的网页）不算通
            if (ok && !HealthOkRe.IsMatch(req.downloadHandler != null ? (req.downloadHandler.text ?? "") : ""))
            {
                ok = false;
                reason = ReasonFor("bad response", mode);
            }
        }
        // 电脑的网页背后必须是服务器那个后端（中继到 ServerUrl，或自己就是跑后端的服务器）
        if (ok)
        {
            string why = null;
            yield return VerifySameBackend(url, r => why = r);
            if (!string.IsNullOrEmpty(why)) { ok = false; reason = why; }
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
            Debug.Log($"[ConnPanel] {url}/health 通（{rtt} ms）→ {mode}");
        }
        else
        {
            _res = ResKind.Fail; _resReason = reason; _resRtt = -1;
            Debug.LogWarning($"[ConnPanel] {url}/health 不通（{reason}），保持 {BackendConfig.BaseUrl}");
        }
        if (IsOpen) Refresh();
    }

    /// <summary>
    /// url（经 USB 的电脑网页）背后是不是服务器上的后端。done("") = 是；否则 done(原因)。
    /// 是：/m1web.json 报 relay=true 且 target = BackendConfig.ServerAuthority（场地笔记本 start_relay.bat）；
    /// 或 relay=false（这台电脑自己跑着后端：服务器本机 start.bat）。头显没有 Wi-Fi，核对不了「这台电脑就是服务器」，
    /// 交给电脑上 quest.ps1 doctor / up 的后端归属检查（不是服务器时 up 拒绝运行）。
    /// </summary>
    private IEnumerator VerifySameBackend(string url, System.Action<string> done)
    {
        WebInfo me = null;
        yield return FetchWebInfo(url, w => me = w);
        if (me == null)
        {
            done(L("这台电脑的网页不是本系统（没有 /m1web.json，请更新后重新运行 start.bat / start_relay.bat）",
                   "この PC の Web は本システムではありません\n（/m1web.json がありません。start.bat / start_relay.bat を確認）",
                   "this PC's web is not the M1 web (no /m1web.json; check start.bat / start_relay.bat)"));
            yield break;
        }
        if (!me.relay || BackendConfig.IsServerAuthority(me.target)) { done(""); yield break; }
        done(RelayMismatchReason(string.IsNullOrEmpty(me.target) ? "?" : me.target));
    }

    private string RelayMismatchReason(string target)
    {
        string srv = BackendConfig.ServerAuthority;
        return L($"这台电脑中继到 {target}，不是服务器 {srv}\n（数据会进别的后端）",
                 $"この PC の中継先 {target} はサーバー {srv} ではありません\n（データが別のバックエンドに入ります）",
                 $"this PC relays to {target}, not the server {srv}\n(data would go to another backend)");
    }

    /// <summary>GET &lt;baseUrl&gt;/m1web.json；拿不到或不是 m1web == 1 的 JSON（旧前端的 SPA 回退会给 index.html）时 done(null)。</summary>
    private static IEnumerator FetchWebInfo(string baseUrl, System.Action<WebInfo> done)
    {
        WebInfo w = null;
        using (var req = UnityWebRequest.Get(baseUrl + "/m1web.json"))
        {
            req.timeout = HealthTimeoutSec;
            yield return req.SendWebRequest();
            if (req.result == UnityWebRequest.Result.Success && req.responseCode == 200 && req.downloadHandler != null)
            {
                string t = (req.downloadHandler.text ?? "").Trim();
                if (t.StartsWith("{"))
                {
                    try { w = JsonUtility.FromJson<WebInfo>(t); }
                    catch { w = null; }
                    if (w != null && w.m1web != 1) w = null;
                }
            }
        }
        done(w);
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
            if (code == "502" || code == "503" || code == "504")
                return L($"HTTP {code}（电脑连不上服务器）", $"HTTP {code}（PC からサーバーに届きません）",
                         $"HTTP {code} (the PC cannot reach the server)");
            return "HTTP " + code;
        }
        if (low.Contains("timeout") || low.Contains("timed out"))
            return L($"超时（{HealthTimeoutSec} 秒）", $"タイムアウト（{HealthTimeoutSec} 秒）", $"timed out ({HealthTimeoutSec} s)");
        if (low.Contains("resolve"))
            return L("无法解析域名（DNS）", "名前解決できません（DNS）", "cannot resolve host (DNS)");
        if (low.Contains("cannot connect") || low.Contains("refused") || low.Contains("unreachable"))
            return L("连接不上（USB 隧道没建好？）", "接続できません（USB トンネル未確立？）", "cannot connect (USB tunnel not up?)");
        if (low == "bad response")
            return L("响应不是本系统", "応答が不正です", "unexpected response");
        return raw;
    }

    // ── 内容 / 布局 ─────────────────────────────────────────────────
    /// <summary>方式名。真机上只有 usb；编辑器里填了非回环地址时显示推断出的方式名。</summary>
    public string ModeLabel(string mode)
    {
        if (mode == BackendConfig.ModeUsb) return L("USB（经电脑）", "USB（PC 経由）", "USB (via PC)");
        return mode == BackendConfig.ModeServer ? L("服务器（仅编辑器）", "サーバー（エディタのみ）", "server (editor only)")
                                                : L("其他地址（仅编辑器）", "その他（エディタのみ）", "other (editor only)");
    }

    /// <summary>短名（空闲卡片一行里放得下地址）。</summary>
    public string ModeShort(string mode) => ModeLabel(mode);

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
        return s;
    }

    private string TagFor(string mode, string url, Status st)
    {
        if (_testing && _resMode == mode && _resUrl == url) return Col(L("测试中…", "テスト中…", "testing…"), TxtWarn);
        if (st.mode == mode && st.url == url) return L("当前", "現在", "current");
        return "";
    }

    private bool IsCurrent(string mode, string url, Status st) => st.mode == mode && st.url == url;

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
                s += "\n" + L("请检查 USB 线，并在电脑上运行 quest.ps1 up", "USB ケーブルを確認し、PC で quest.ps1 up を実行してください",
                              "Check the USB cable and run quest.ps1 up on the PC");
                s += "\n" + Col(L($"仍使用原来的地址：{_resOld}", $"元の接続のままです：{_resOld}", $"Still using: {_resOld}"), TxtMuted);
                return s;
            }
            default:
                return Col(L("只能经 USB 连接（不使用 Wi-Fi）。\n点击上面的按钮测试连接", "USB 経由でのみ接続します（Wi-Fi は使いません）。\n上のボタンで接続をテストできます",
                             "USB only (Wi-Fi is not used).\nTap the button above to test the connection"), TxtMuted);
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

        _chooseHead.text = L("测试连接", "接続テスト", "Test the connection");
        Put(_chooseHead.rectTransform, 0f, top, inner, HeadH);
        top += HeadH + 10f;
        string usbUrl = BackendConfig.UsbUrl;
        SetOption(_btnUsb, ModeLabel(BackendConfig.ModeUsb), TagFor(BackendConfig.ModeUsb, usbUrl, st),
                  IsCurrent(BackendConfig.ModeUsb, usbUrl, st));
        Put(_btnUsb, 0f, top, inner, BtnH);
        top += BtnH + 22f;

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
            if (b.kind == "usb")
            {
                cur = IsCurrent(BackendConfig.ModeUsb, BackendConfig.UsbUrl, st);
                testing = _testing && _resMode == BackendConfig.ModeUsb && _resUrl == BackendConfig.UsbUrl;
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
    public void EditorStatus(string mode, string url, bool connected, string error, long rttMs)
    {
        _editorStatus = new Status { mode = mode, url = url, preferred = url, connected = connected,
                                     starting = false, error = error ?? "", rttMs = rttMs };
    }

    /// <summary>测试中（不发请求）。</summary>
    public void EditorTesting(string mode, string url)
    {
        _testing = true; _res = ResKind.Testing; _resMode = mode; _resUrl = url; _resOld = CurrentStatus().url;
    }

    /// <summary>测试结果（不发请求、不切换）。</summary>
    public void EditorResult(bool ok, string mode, string url, string rawReason, long rttMs, bool fileNote = false, bool same = false)
    {
        _testing = false;
        _res = ok ? ResKind.Ok : ResKind.Fail; _resMode = mode; _resUrl = url; _resRtt = rttMs; _resSame = same;
        _resFileNote = fileNote;
        _resOld = CurrentStatus().url;
        _resReason = ok ? "" : ReasonFor(rawReason, mode);
    }

    /// <summary>测试结果：失败，原因原样显示（VerifySameBackend 的原因已经是给人看的文字）。</summary>
    public void EditorResultReason(string mode, string url, string reason)
    {
        _testing = false;
        _res = ResKind.Fail; _resMode = mode; _resUrl = url; _resRtt = -1; _resSame = false; _resFileNote = false;
        _resOld = CurrentStatus().url;
        _resReason = reason;
    }

    /// <summary>VerifySameBackend 拒绝「中继到别的地址」时的原因文字（截图用）。</summary>
    public string EditorRelayMismatchReason(string target) => RelayMismatchReason(target);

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
        if (_root != null) _root.SetActive(false);
    }
#endif
}
