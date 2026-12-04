// StartPanel.cs
// 头显内开始实验（2026-12-03，约定 §2.17）：空闲卡片上的「実験を開始」→ 本面板选被试 →「開始」，不用电脑上的网页。
//
// 显示条件（StimulusPlayer.CanShowStart）：连着后端、空闲（非 sequence、没接管天空盒），且 App 数据目录里有本机令牌
//   Application.persistentDataPath/m1_local_token.txt（电脑上的 quest.ps1 up / launch 推过来，后端重启换令牌时 watch 重推）。
//   中继模式（场地笔记本 start_relay.bat）本机没有后端、没有令牌：不显示（quest.ps1 会删掉头显上的旧令牌）。
// 后端：GET /api/stimlib/headset/start_options、POST /api/stimlib/headset/start {subject_id | new:true, instance_id}，
//   都要登录：请求头 X-Local-Token 带上面的令牌（这两个接口不在 auth._PUBLIC_EXACT 里：含受试者 ID、能开始实验）。
//   开始的一律是单人模式（solo）；已有被试沿用上一场的用途（formal / pilot / norming），新被试自动编号、用途 pilot——
//   都由后端决定，这里只显示。开始前检查不通过 → 400 + failed_checks，逐项显示（后端原文，给实验员看）。
// 内容（自上而下）：标题「実験を開始」+ 右上「閉じる」；「新しい被験者」（整行，带自动编号）；已有被试两列
//   （最近一场倒序，最多 8 人；更多的只提示人数）；所要时间 / 评价次数 / 选中的被试；「開始」（选了被试才可点；
//   读取失败时变成「再読み込み」）；结果行（读取中 / 开始中 / 失败原因）。
// 刺激预缓存：后端读选项时顺带让头显预缓存本场要用的刺激（网页上的「预缓存」头显里点不到），回 cache_total / cache_done /
//   dl_id / dl_progress / cache_error。没下完时信息区显示进度、「開始」变灰（显示「刺激を準備中」），每 3 秒静默重读一次选项。
// 开始成功后后端进入 sequence，下一次轮询 StimulusPlayer.Takeover 关掉本面板。
// 外观、尺寸、射线操作与 ConnectionPanel 相同（1.6 m，1 画布单位 = 0.85 mm，宽 1300；扳机 / A 点击，编辑器里用鼠标）。
// 摆放（2026-12-03 用户反馈「太下面了」）：面板比空闲卡片高得多，按「中心在眼高」摆时选被试和「開始」落在视线下方约 10°；
//   而且人坐着时头常常略微上仰（实测头的朝向比地平线高约 10°），水平眼高的东西看起来就偏下。所以打开时按当时头的俯仰角
//   （限 0–20°，不低于水平）定一个注视点，让「选被试 → 開始」这一块的中点落在注视点上，面板朝向眼睛（随俯仰略微后仰）。
//   之后内容变高（读完被试列表、显示检查结果）时保持这一块不动；转头超过 45° 才重新摆。
// Unity 旧版 Text 只在空格处换行：含空格的日文长句一律手动换行。

using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Text;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.Networking;
using UnityEngine.UI;

public class StartPanel
{
    public const string TokenFileName = "m1_local_token.txt";
    public const string TokenHeader = "X-Local-Token";
    private const int MaxSubjects = 8;                  // 与后端 HEADSET_START_MAX_SUBJECTS 一致
    private const int OptionsTimeoutSec = 6, StartTimeoutSec = 20;
    private const float CachePollSec = 3f;              // 刺激没下完时重读选项的间隔

    // GET start_options 的回包（数字字段后端保证不是 null：JsonUtility 不认 null 数字）
    [System.Serializable] private class SubjectInfo { public string id; public int n_sessions; public long last_ms; public string purpose; public string status; }
    [System.Serializable]
    private class Options
    {
        public bool ok; public string busy; public SubjectInfo[] subjects; public int more; public string new_id;
        public string protocol; public float est_minutes; public int trials;
        // 预缓存进度（2026-12-03）：本场带媒体的刺激 / 头显上已有当前 sha 的个数；正在下载的 id 与进度（未知 -1）；最近的预缓存错误
        public int cache_total; public int cache_done; public string dl_id; public float dl_progress = -1f; public string cache_error;
    }
    // 失败回包：{ok:false, error, failed_checks?:[{key, level, msg, confirmed}]}
    [System.Serializable] private class Check { public string key; public string level; public string msg; public bool confirmed; }
    [System.Serializable] private class ErrBody { public bool ok; public string error; public Check[] failed_checks; }

    private class Btn
    {
        public Image img, ring; public BoxCollider col; public Text label, tag;
        public string kind; public int idx; public bool center;
    }

    private enum Res { None, Loading, LoadFail, Starting, StartFail, Started }

    public const float Dist = 1.6f, YOffset = -0.05f;   // YOffset 只在拿不到眼睛位置时用（旧摆法）
    private const float MinPitch = 0f, MaxPitch = 20f;  // 注视点的俯仰角范围（度，向上为正）
    private const float Unit = 0.00085f;
    private const float W = 1300f, PadX = 50f, PadTop = 32f, PadBottom = 34f;
    private const float CloseW = 230f, CloseH = 72f, BtnH = 78f, StartH = 96f, HeadH = 46f, RowGap = 10f, ColGap = 16f;
    private const int FsTitle = 52, FsInfo = 36, FsHead = 34, FsBtn = 42, FsTag = 32, FsResult = 34;

    // 外观（与 ConnectionPanel 同一套；「開始」用绿色）
    private static readonly Color Bg = new Color(0.05f, 0.06f, 0.08f, 0.94f);
    private static readonly Color BtnIdle = new Color(0.15f, 0.17f, 0.22f, 1f);
    private static readonly Color BtnHover = new Color(0.25f, 0.30f, 0.39f, 1f);
    private static readonly Color BtnSel = new Color(0.16f, 0.36f, 0.72f, 1f);
    private static readonly Color BtnSelHover = new Color(0.24f, 0.46f, 0.86f, 1f);
    private static readonly Color BtnGo = new Color(0.12f, 0.50f, 0.30f, 1f);
    private static readonly Color BtnGoHover = new Color(0.17f, 0.62f, 0.38f, 1f);
    private static readonly Color BtnOff = new Color(0.12f, 0.13f, 0.16f, 1f);
    private static readonly Color RingHover = new Color(0.55f, 0.76f, 1f, 1f);
    private static readonly Color RingNone = new Color(1f, 1f, 1f, 0f);
    private static readonly Color TxtMain = new Color(0.95f, 0.96f, 0.98f, 1f);
    private static readonly Color TxtMuted = new Color(0.62f, 0.66f, 0.74f, 1f);
    private static readonly Color TxtOff = new Color(0.42f, 0.45f, 0.52f, 1f);
    private static readonly Color TxtOk = new Color(0.45f, 0.87f, 0.55f, 1f);
    private static readonly Color TxtWarn = new Color(1f, 0.76f, 0.38f, 1f);

    private readonly MonoBehaviour _host;
    private readonly OVRCameraRig _rig;
    private readonly Camera _eye;
    private readonly System.Func<string> _lang;
    private readonly System.Action<GameObject, float, float> _placeInFront;
    private readonly System.Func<Transform> _eyeAnchor;
    private readonly System.Func<bool> _canOpen;

    private GameObject _root;
    private RectTransform _rect;
    private BoxCollider _rootCol;
    private Text _title, _head, _more, _info, _result;
    private Image _rule1, _rule2;
    private Btn _close, _btnNew, _btnStart;
    private readonly Btn[] _btnSub = new Btn[MaxSubjects];
    private readonly List<Btn> _panelBtns = new List<Btn>();
    private LineRenderer _laser;
    private Btn _hover;
    private float _nextRefresh, _lastClickAt = -10f, _nextPoll;
    // 摆放：注视点与朝向（Place 记下）；焦点区（「新しい被験者」到「開始」）在画布里离顶边的距离与画布总高（Refresh 记下）
    private Vector3 _aimPoint;
    private Quaternion _aimRot = Quaternion.identity;
    private bool _aimed;
    private float _focusTop, _focusBot, _h;

    private Options _opts;
    private bool _loading, _starting;
    private Res _res = Res.None;
    private string _err = "";
    private Check[] _checks;
    private string _selId = "";          // 选中的已有被试（"" = 没选）
    private bool _selNew;                // 选中「新しい被験者」

    public bool IsOpen => _root != null && _root.activeSelf;

    private string L(string zh, string ja, string en) => StimText.L(_lang(), zh, ja, en);

    // ── 本机令牌（quest.ps1 推到 App 数据目录）──────────────────────
    private static float _tokAt = -10f;
    private static bool _tokHas;

    public static string TokenPath => Path.Combine(Application.persistentDataPath, TokenFileName);

    /// <summary>App 数据目录里有本机令牌（每秒最多查一次文件）。没有 = 不显示「実験を開始」。</summary>
    public static bool HasToken
    {
        get
        {
            float now = Time.realtimeSinceStartup;
            if (now - _tokAt >= 1f || now < _tokAt)
            {
                _tokAt = now;
                try { _tokHas = File.Exists(TokenPath) && new FileInfo(TokenPath).Length > 0; }
                catch { _tokHas = false; }
            }
            return _tokHas;
        }
    }

    // 每次请求都重读：后端重启后 quest.ps1 会推新令牌
    private static string ReadToken()
    {
        try { return File.ReadAllText(TokenPath).Trim(); }
        catch { return ""; }
    }

    public StartPanel(MonoBehaviour host, OVRCameraRig rig, Camera eye, System.Func<string> lang,
                      System.Action<GameObject, float, float> placeInFront, System.Func<Transform> eyeAnchor,
                      System.Func<bool> canOpen)
    {
        _host = host; _rig = rig; _eye = eye; _lang = lang; _placeInFront = placeInFront; _eyeAnchor = eyeAnchor;
        _canOpen = canOpen;
        Build();

        var lgo = new GameObject("StimPlayerStartPointer");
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
        _root = new GameObject("StimPlayerStartPanel");
        var canvas = _root.AddComponent<Canvas>();
        canvas.renderMode = RenderMode.WorldSpace;
        canvas.worldCamera = _eye;
        _rect = _root.GetComponent<RectTransform>();
        _rect.sizeDelta = new Vector2(W, 1000f);
        _root.transform.localScale = Vector3.one * Unit;
        _rootCol = _root.AddComponent<BoxCollider>();   // 射线停在面板表面

        var bg = NewImage(_rect, "Bg", Bg, 40f);
        var bgr = bg.rectTransform;
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;

        _title = Txt("Title", FsTitle, TxtMain, TextAnchor.MiddleLeft);
        _close = MakeButton(_rect, "close", 0, true, FsTag + 6);
        _rule1 = TopImage("Rule1", new Color(1f, 1f, 1f, 0.14f));
        _head = Txt("Head", FsHead, TxtMuted, TextAnchor.MiddleLeft);
        _btnNew = MakeButton(_rect, "new", 0, false, FsBtn);
        for (int i = 0; i < MaxSubjects; i++) _btnSub[i] = MakeButton(_rect, "sub", i, false, FsBtn);
        _more = Txt("More", FsHead, TxtMuted, TextAnchor.MiddleLeft);
        _rule2 = TopImage("Rule2", new Color(1f, 1f, 1f, 0.14f));
        _info = Txt("Info", FsInfo, TxtMain, TextAnchor.UpperLeft);
        _info.lineSpacing = 1.05f;
        _btnStart = MakeButton(_rect, "start", 0, true, FsBtn + 4);
        _result = Txt("Result", FsResult, TxtMain, TextAnchor.UpperLeft);
        _result.lineSpacing = 1.05f;
        _panelBtns.Add(_close); _panelBtns.Add(_btnNew);
        _panelBtns.AddRange(_btnSub);
        _panelBtns.Add(_btnStart);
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

    private static void Show(Btn b, bool on)
    {
        if (b.img.gameObject.activeSelf != on) b.img.gameObject.SetActive(on);
    }

    private static float FitHeight(Text t, float w)
    {
        t.rectTransform.sizeDelta = new Vector2(w, 10f);
        return Mathf.Ceil(t.preferredHeight) + 4f;
    }

    // ── 打开 / 关闭 ─────────────────────────────────────────────────
    public void Open()
    {
        if (_root == null || IsOpen || !_canOpen()) return;
        _hover = null;
        _lastClickAt = Time.realtimeSinceStartup;          // 点开面板的那一下扳机不能落到面板的按钮上
        _opts = null; _err = ""; _checks = null; _selId = ""; _selNew = false;
        _res = Res.None;
        Refresh();
        Place();
        _root.SetActive(true);
        Debug.Log("[StartPanel] 打开头显内开始");
        Load();
    }

    public void Close()
    {
        if (_laser != null) _laser.enabled = false;
        _hover = null;
        if (!IsOpen) return;
        _root.SetActive(false);
        Debug.Log("[StartPanel] 关闭头显内开始");
    }

    // 按当前头的朝向定注视点（见文件头「摆放」）；拿不到眼睛位置时退回旧摆法
    private void Place()
    {
        Transform eye = _eyeAnchor();
        if (eye == null)
        {
            _aimed = false;
            _placeInFront(_root, Dist, YOffset);
            return;
        }
        Vector3 f = eye.forward;
        Vector3 flat = new Vector3(f.x, 0f, f.z);
        float horiz = flat.magnitude;
        flat = horiz > 1e-3f ? flat / horiz : Vector3.forward;
        float pitch = Mathf.Clamp(Mathf.Atan2(f.y, Mathf.Max(horiz, 1e-3f)) * Mathf.Rad2Deg, MinPitch, MaxPitch);
        float r = pitch * Mathf.Deg2Rad;
        Vector3 dir = flat * Mathf.Cos(r) + Vector3.up * Mathf.Sin(r);
        _aimPoint = eye.position + dir * Dist;
        _aimRot = Quaternion.LookRotation(dir, Vector3.up);
        _aimed = true;
        ApplyAnchor();
    }

    // 让焦点区的中点落在注视点上（面板自己的上方向）；Refresh 改了高度后再调一次
    private void ApplyAnchor()
    {
        if (!_aimed || _root == null) return;
        float up = (_h * 0.5f - (_focusTop + _focusBot) * 0.5f) * Unit;   // 焦点区中点在面板中心上方多少米
        _root.transform.rotation = _aimRot;
        _root.transform.position = _aimPoint - (_aimRot * Vector3.up) * up;
    }

    private bool Busy => _loading || _starting || _res == Res.Started;

    private bool HasSelection => _selNew || _selId.Length > 0;

    /// <summary>本场要用的刺激都已在头显上（cache_total = 0：流程读不出 / 没有带媒体的刺激，交给后端的开始前检查判断）。</summary>
    private bool CacheReady => _opts != null && _opts.cache_done >= _opts.cache_total;

    private bool CanStart => _opts != null && string.IsNullOrEmpty(_opts.busy) && HasSelection && !Busy && CacheReady;

    private bool Enabled(Btn b)
    {
        switch (b.kind)
        {
            case "close": return true;
            case "new":
            case "sub": return _opts != null && !Busy;
            case "start": return (_res == Res.LoadFail && !_loading) || CanStart;
        }
        return false;
    }

    // ── 每帧 ─────────────────────────────────────────────────────────
    public void Tick()
    {
        if (!IsOpen)
        {
            if (_laser.enabled) _laser.enabled = false;
            _hover = null;
            return;
        }
        if (!_canOpen()) { Close(); return; }             // 实验开始了（防御：Takeover 时 StimulusPlayer 已经关过）
        float now = Time.realtimeSinceStartup;
        if (now >= _nextRefresh) { _nextRefresh = now + 0.5f; Refresh(); }
        // 刺激还没下完（或有实验在收尾）：静默重读选项，进度和「開始」跟着变
        if (_opts != null && (!CacheReady || !string.IsNullOrEmpty(_opts.busy)) && !_loading && !_starting
            && _res != Res.Started && now >= _nextPoll)
        {
            _nextPoll = now + CachePollSec;
            Load(true);
        }
        Transform eye = _eyeAnchor();
        if (eye != null)
        {
            Vector3 fwd = eye.forward; fwd.y = 0f;
            Vector3 rf = _root.transform.forward; rf.y = 0f;   // 面板随俯仰后仰：只比水平方向
            if (fwd.sqrMagnitude > 1e-4f && rf.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, rf.normalized) > 45f)
                Place();
        }

        if (!GetRay(out Ray ray, out bool click, out bool ctrl)) { _laser.enabled = false; return; }
        Btn hover = null;
        Vector3 end = ray.origin + ray.direction * 3f;
        float best = float.MaxValue, bestBtn = float.MaxValue;
        foreach (var hit in Physics.RaycastAll(ray, 50f))
        {
            Btn b = null;
            foreach (var x in _panelBtns)
                if (x.col == hit.collider && x.img.gameObject.activeInHierarchy) { b = x; break; }
            if (b == null && hit.collider != _rootCol) continue;
            if (hit.distance < best) { best = hit.distance; end = hit.point; }
            if (b != null && hit.distance < bestBtn) { bestBtn = hit.distance; hover = b; }
        }
        if (hover != null && !Enabled(hover)) hover = null;
        _laser.enabled = ctrl;
        if (_laser.enabled) { _laser.SetPosition(0, ray.origin); _laser.SetPosition(1, end); }
        if (hover != _hover)
        {
            _hover = hover;
            RefreshButtons();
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
            case "close": Close(); return;
            case "new":
                if (_opts == null || Busy) return;
                _selNew = true; _selId = "";
                if (_res == Res.StartFail) { _res = Res.None; _err = ""; _checks = null; }
                Refresh();
                return;
            case "sub":
                if (_opts == null || Busy || _opts.subjects == null || b.idx >= _opts.subjects.Length) return;
                _selNew = false; _selId = _opts.subjects[b.idx].id ?? "";
                if (_res == Res.StartFail) { _res = Res.None; _err = ""; _checks = null; }
                Refresh();
                return;
            case "start":
                if (_res == Res.LoadFail) { Load(); return; }
                if (CanStart) _host.StartCoroutine(StartRoutine());
                return;
        }
    }

    // ── 网络 ─────────────────────────────────────────────────────────
    // quiet：轮询进度用，不显示「読み込み中」、不清掉开始失败的原因；失败时保留上次的选项，下一轮再试
    private void Load(bool quiet = false)
    {
        if (_loading) return;
        _nextPoll = Time.realtimeSinceStartup + CachePollSec;
        _host.StartCoroutine(LoadRoutine(quiet));
    }

    private IEnumerator LoadRoutine(bool quiet)
    {
        _loading = true;
        if (!quiet)
        {
            _res = Res.Loading; _err = ""; _checks = null;
            Refresh();
        }
        string tok = ReadToken();
        using (var req = UnityWebRequest.Get(BackendConfig.BaseUrl + "/api/stimlib/headset/start_options"))
        {
            req.timeout = OptionsTimeoutSec;
            if (tok.Length > 0) req.SetRequestHeader(TokenHeader, tok);
            yield return req.SendWebRequest();
            string body = req.downloadHandler != null ? (req.downloadHandler.text ?? "") : "";
            Options o = null;
            if (req.responseCode == 200 && body.TrimStart().StartsWith("{"))
            {
                try { o = JsonUtility.FromJson<Options>(body); }
                catch { o = null; }
            }
            if (o != null && o.ok)
            {
                bool wasReady = CacheReady;
                _opts = o;
                if (!quiet) _res = Res.None;
                // 刺激刚下完：之前因为没下完而开始失败的原因不再适用
                else if (!wasReady && CacheReady && _res == Res.StartFail) { _res = Res.None; _err = ""; _checks = null; }
                // 之前选的被试不在新列表里了：取消选择
                if (!_selNew && _selId.Length > 0 && FindSubject(_selId) < 0) _selId = "";
                if (!quiet)
                    Debug.Log($"[StartPanel] 被试 {(o.subjects != null ? o.subjects.Length : 0)} 人（另 {o.more}），新编号 {o.new_id}，" +
                              $"刺激 {o.cache_done}/{o.cache_total}");
            }
            else if (quiet)
            {
                Debug.LogWarning($"[StartPanel] 重读选项失败（保留上次的）：HTTP {req.responseCode} {req.error}");
            }
            else
            {
                _res = Res.LoadFail;
                _err = req.responseCode == 200 ? L("回应不是本系统", "応答が不正です", "unexpected response")
                                               : ErrText(req, body, out _);
                Debug.LogWarning($"[StartPanel] 读取开始选项失败：HTTP {req.responseCode} {req.error} {Trunc(body, 200)}");
            }
        }
        _loading = false;
        if (IsOpen) Refresh();
    }

    private IEnumerator StartRoutine()
    {
        _starting = true;
        _res = Res.Starting; _err = ""; _checks = null;
        Refresh();
        var sb = new StringBuilder(128);
        sb.Append('{');
        if (_selNew) sb.Append("\"new\":true");
        else sb.Append("\"subject_id\":\"").Append(StimNet.Esc(_selId)).Append('"');
        sb.Append(",\"instance_id\":\"").Append(StimulusPlayer.InstanceId).Append("\"}");
        string what = _selNew ? "new" : _selId;
        string tok = ReadToken();
        using (var req = new UnityWebRequest(BackendConfig.BaseUrl + "/api/stimlib/headset/start", "POST"))
        {
            req.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(sb.ToString()));
            req.downloadHandler = new DownloadHandlerBuffer();
            req.SetRequestHeader("Content-Type", "application/json");
            if (tok.Length > 0) req.SetRequestHeader(TokenHeader, tok);
            req.timeout = StartTimeoutSec;
            yield return req.SendWebRequest();
            string body = req.downloadHandler != null ? (req.downloadHandler.text ?? "") : "";
            if (req.responseCode == 200)
            {
                _res = Res.Started;
                Debug.Log($"[StartPanel] 已开始：{what}");
            }
            else
            {
                _res = Res.StartFail;
                _err = ErrText(req, body, out _checks);
                Debug.LogWarning($"[StartPanel] 开始失败（{what}）：HTTP {req.responseCode} {req.error} {Trunc(body, 300)}");
            }
        }
        _starting = false;
        if (IsOpen) Refresh();
    }

    private static string Trunc(string s, int n) => string.IsNullOrEmpty(s) || s.Length <= n ? (s ?? "") : s.Substring(0, n) + "…";

    private int FindSubject(string id)
    {
        if (_opts == null || _opts.subjects == null) return -1;
        for (int i = 0; i < _opts.subjects.Length; i++)
            if (_opts.subjects[i] != null && _opts.subjects[i].id == id) return i;
        return -1;
    }

    /// <summary>失败回包 → 给人看的原因；开始前检查不通过时 checks = 逐项。</summary>
    private string ErrText(UnityWebRequest req, string body, out Check[] checks)
    {
        checks = null;
        long code = req.responseCode;
        if (code == 0)
            return L("连不上后端：", "サーバーに接続できません：", "cannot reach the backend: ") + (req.error ?? "");
        if (code == 401)
            return L("电脑上的本机令牌已过期（后端重启过）。\n确认电脑上的 quest.ps1 up 窗口在运行，几秒后再试",
                     "PC の認証情報が古くなっています（サーバーが再起動しました）。\nPC の quest.ps1 up の画面が動いているか確認し、\n数秒後にもう一度お試しください",
                     "The PC's local token is stale (the backend restarted).\nCheck that quest.ps1 up is running on the PC and retry in a few seconds");
        if (code == 404)
            return L("后端是旧版本（没有头显开始接口）：请在电脑上重新运行 start.bat",
                     "サーバーが古いバージョンです。\nPC で start.bat を実行し直してください",
                     "The backend is too old (no headset start API): rerun start.bat on the PC");
        string msg = "";
        if (body.TrimStart().StartsWith("{"))
        {
            try
            {
                var e = JsonUtility.FromJson<ErrBody>(body);
                if (e != null)
                {
                    msg = e.error ?? "";
                    if (e.failed_checks != null && e.failed_checks.Length > 0) checks = e.failed_checks;
                }
            }
            catch { }
        }
        if (code == 502 || code == 503 || code == 504)
            return L($"HTTP {code}（电脑的网页连不上后端）", $"HTTP {code}（PC の Web からサーバーに届きません）",
                     $"HTTP {code} (the PC's web cannot reach the backend)");
        return string.IsNullOrEmpty(msg) ? "HTTP " + code : msg;
    }

    // ── 内容 / 布局 ─────────────────────────────────────────────────
    private static string Hex(Color c) => "#" + ColorUtility.ToHtmlStringRGB(c);
    private static string Col(string s, Color c) => $"<color={Hex(c)}>{s}</color>";

    private string PurposeName(string p)
    {
        switch (p)
        {
            case "formal": return L("正式", "本番", "formal");
            case "norming": return L("刺激评定", "刺激評定", "norming");
            default: return L("试行", "試行", "pilot");
        }
    }

    private string SubjectTag(SubjectInfo s)
    {
        string date = "";
        if (s.last_ms > 0)
        {
            try { date = System.DateTimeOffset.FromUnixTimeMilliseconds(s.last_ms).ToLocalTime().ToString("MM/dd") + " · "; }
            catch { date = ""; }
        }
        return date + PurposeName(s.purpose) + " · " + L($"{s.n_sessions} 场", $"{s.n_sessions} 回", $"{s.n_sessions}×");
    }

    private string InfoText()
    {
        var sb = new StringBuilder(256);
        if (_opts == null) return "";
        if (_opts.est_minutes > 0f || _opts.trials > 0)
        {
            string mins = Mathf.Max(1, Mathf.RoundToInt(_opts.est_minutes)).ToString();
            sb.Append(L($"所需时间：约 {mins} 分钟　评价：{_opts.trials} 次", $"所要時間：約 {mins} 分　評価：{_opts.trials} 回",
                        $"Duration: about {mins} min · Ratings: {_opts.trials}"));
            sb.Append('\n');
        }
        string cache = CacheText();
        if (cache.Length > 0) sb.Append(cache).Append('\n');
        sb.Append(Col(L("单人模式：没有实验员，按头显里的说明自己进行", "1 人モード：実験者なしで、画面の説明に沿って進めます",
                        "Solo mode: no experimenter; follow the instructions in the headset"), TxtMuted));
        sb.Append('\n');
        if (_selNew)
            sb.Append(L("已选：", "選択中：", "Selected: ")).Append(Col(L("新被试 ", "新しい被験者 ", "new participant ")
                      + (_opts.new_id ?? ""), TxtOk)).Append(L("（试行）", "（試行）", " (pilot)"));
        else if (_selId.Length > 0)
        {
            int i = FindSubject(_selId);
            string pur = i >= 0 ? PurposeName(_opts.subjects[i].purpose) : "";
            sb.Append(L("已选：", "選択中：", "Selected: ")).Append(Col(_selId, TxtOk))
              .Append(pur.Length > 0 ? L($"（{pur}）", $"（{pur}）", $" ({pur})") : "");
        }
        else sb.Append(Col(L("请先选择被试", "被験者を選んでください", "Choose a participant first"), TxtMuted));
        if (!string.IsNullOrEmpty(_opts.busy))
            sb.Append('\n').Append(Col(L("现在有实验在运行或在收尾，请稍后再试", "ほかの実験が実行中です。しばらくしてからお試しください",
                                         "Another run is in progress; try again shortly"), TxtWarn));
        return sb.ToString();
    }

    // 刺激预缓存的进度行（cache_total = 0 时不显示）
    private string CacheText()
    {
        if (_opts == null || _opts.cache_total <= 0) return "";
        int done = Mathf.Clamp(_opts.cache_done, 0, _opts.cache_total), total = _opts.cache_total;
        if (CacheReady)
            return Col(L($"刺激：已就绪（{total}/{total}）", $"刺激：準備できました（{total}/{total}）", $"Stimuli: ready ({total}/{total})"), TxtOk);
        var sb = new StringBuilder(160);
        sb.Append(L($"刺激下载中：{done}/{total}", $"刺激をダウンロード中：{done}/{total}", $"Downloading stimuli: {done}/{total}"));
        if (!string.IsNullOrEmpty(_opts.dl_id))
        {
            sb.Append(L("（正在下载 ", "（", " (")).Append(_opts.dl_id);
            if (_opts.dl_progress >= 0f) sb.Append(' ').Append(Mathf.RoundToInt(Mathf.Clamp01(_opts.dl_progress) * 100f)).Append('%');
            sb.Append(L("）", "）", ")"));
        }
        string s = Col(sb.ToString(), TxtWarn);
        if (!string.IsNullOrEmpty(_opts.cache_error))
            s += "\n" + Col(L("下载出错（会自动重试）：", "ダウンロードエラー（自動で再試行します）：", "Download error (retrying): ")
                            + Trunc(_opts.cache_error, 80), TxtWarn);
        return s;
    }

    private string ResultText()
    {
        switch (_res)
        {
            case Res.Loading:
                return Col(L("正在读取…", "読み込み中…", "Loading…"), TxtMuted);
            case Res.LoadFail:
                return Col(L("× 读取失败：", "× 読み込めませんでした：", "× Could not load: ") + _err, TxtWarn)
                       + "\n" + Col(L("点下面的按钮重新读取", "下のボタンで読み込み直せます", "Tap the button below to retry"), TxtMuted);
            case Res.Starting:
                return Col(L("正在开始…（检查需要几秒）", "開始しています…（確認に数秒かかります）", "Starting… (checks take a few seconds)"), TxtWarn);
            case Res.Started:
                return Col(L("○ 已开始，马上进入说明", "○ 開始しました。まもなく説明が始まります", "○ Started. The instructions will appear shortly"), TxtOk);
            case Res.StartFail:
            {
                var sb = new StringBuilder(256);
                if (_checks != null && _checks.Length > 0)
                {
                    sb.Append(Col(L("× 开始前检查未通过：", "× 開始前のチェックに通りませんでした：", "× Pre-start checks failed:"), TxtWarn));
                    int n = 0;
                    foreach (var c in _checks)
                    {
                        if (c == null) continue;
                        if (++n > 6) { sb.Append("\n…"); break; }
                        sb.Append("\n・").Append(string.IsNullOrEmpty(c.msg) ? c.key : c.msg);
                    }
                }
                else sb.Append(Col(L("× 没能开始：", "× 開始できませんでした：", "× Could not start: ") + _err, TxtWarn));
                sb.Append('\n').Append(Col(L("（给实验员看的详情；电脑网页 ⑤ 也能看到）", "（実験者向けの詳細です。PC の Web の ⑤ でも確認できます）",
                                             "(details for the experimenter; also shown in step 5 of the PC web)"), TxtMuted));
                return sb.ToString();
            }
            default:
                if (_opts != null && !CacheReady)
                    return Col(L("刺激下载完后就能点「开始」（不用摘下头显）", "刺激のダウンロードが終わると「開始」を押せます",
                                 "Start becomes available when the stimuli have downloaded"), TxtMuted);
                return Col(L("选好被试后点「开始」", "被験者を選んで「開始」を押してください", "Choose a participant, then press Start"), TxtMuted);
        }
    }

    private void Refresh()
    {
        if (_root == null) return;
        float inner = W - 2 * PadX;
        float left = -W / 2f + PadX;
        float top = PadTop;

        _title.text = L("开始实验", "実験を開始", "Start the experiment");
        _close.label.text = L("关闭", "閉じる", "Close");
        float titleW = inner - CloseW - 20f;
        Put(_title.rectTransform, left + titleW / 2f, top, titleW, CloseH);
        Put(_close, W / 2f - PadX - CloseW / 2f, top, CloseW, CloseH);
        top += CloseH + 14f;
        Put(_rule1.rectTransform, 0f, top, inner, 3f);
        top += 3f + 14f;

        _head.text = L("选择被试", "被験者を選んでください", "Choose the participant");
        Put(_head.rectTransform, 0f, top, inner, HeadH);
        _focusTop = top;
        top += HeadH + 6f;

        int n = _opts != null && _opts.subjects != null ? Mathf.Min(_opts.subjects.Length, MaxSubjects) : 0;
        Show(_btnNew, _opts != null);
        if (_opts != null)
        {
            _btnNew.label.text = L("新被试", "新しい被験者", "New participant");
            _btnNew.tag.text = (_opts.new_id ?? "") + " · " + PurposeName("pilot");
            Put(_btnNew, 0f, top, inner, BtnH);
            top += BtnH + RowGap;
            float cw = (inner - ColGap) / 2f;
            for (int i = 0; i < MaxSubjects; i++)
            {
                var b = _btnSub[i];
                bool on = i < n && _opts.subjects[i] != null;
                Show(b, on);
                if (!on) continue;
                b.label.text = _opts.subjects[i].id ?? "";
                b.tag.text = SubjectTag(_opts.subjects[i]);
                int row = i / 2, colIdx = i % 2;
                float cx = colIdx == 0 ? -inner / 2f + cw / 2f : inner / 2f - cw / 2f;
                Put(b, cx, top + row * (BtnH + RowGap), cw, BtnH);
            }
            if (n > 0) top += ((n + 1) / 2) * (BtnH + RowGap);
            string more = _opts.more > 0
                ? L($"另有 {_opts.more} 名被试没列出（请在电脑网页上开始）", $"ほか {_opts.more} 人は表示していません（PC の Web から開始してください）",
                    $"{_opts.more} more not listed (start them from the PC web)")
                : (n == 0 ? L("还没有被试的记录", "これまでの被験者はいません", "No participants yet") : "");
            _more.text = more;
            if (more.Length > 0)
            {
                Put(_more.rectTransform, 0f, top, inner, HeadH);
                top += HeadH;
            }
            else Put(_more.rectTransform, 0f, top, inner, 0f);
        }
        else
        {
            for (int i = 0; i < MaxSubjects; i++) Show(_btnSub[i], false);
            _more.text = "";
            Put(_more.rectTransform, 0f, top, inner, 0f);
        }
        top += 8f;

        Put(_rule2.rectTransform, 0f, top, inner, 3f);
        top += 3f + 14f;
        _info.text = InfoText();
        if (_info.text.Length > 0)
        {
            float hi = FitHeight(_info, inner);
            Put(_info.rectTransform, 0f, top, inner, hi);
            top += hi + 14f;
        }
        else Put(_info.rectTransform, 0f, top, inner, 0f);

        _btnStart.label.text = _res == Res.LoadFail ? L("重新读取", "読み込み直す", "Reload")
                             : (_starting ? L("正在开始…", "開始しています…", "Starting…")
                             : (_opts != null && !CacheReady ? L("刺激准备中…", "刺激を準備中…", "Preparing stimuli…") : L("开始", "開始", "Start")));
        Put(_btnStart, 0f, top, inner, StartH);
        _focusBot = top + StartH;
        top += StartH + 16f;

        _result.text = ResultText();
        float hr = FitHeight(_result, inner);
        Put(_result.rectTransform, 0f, top, inner, hr);
        top += hr + PadBottom;

        _rect.sizeDelta = new Vector2(W, top);
        _rootCol.size = new Vector3(W, top, 2f);
        _h = top;
        ApplyAnchor();
        RefreshButtons();
    }

    private void RefreshButtons()
    {
        foreach (var b in _panelBtns)
        {
            if (!b.img.gameObject.activeSelf) continue;
            bool en = Enabled(b);
            bool hov = en && b == _hover;
            bool sel = (b.kind == "new" && _selNew) || (b.kind == "sub" && !_selNew && _opts != null && _opts.subjects != null
                        && b.idx < _opts.subjects.Length && _opts.subjects[b.idx] != null && _opts.subjects[b.idx].id == _selId
                        && _selId.Length > 0);
            Color c;
            if (b.kind == "start") c = en ? (hov ? BtnGoHover : BtnGo) : BtnOff;
            else if (sel) c = hov ? BtnSelHover : BtnSel;
            else c = en ? (hov ? BtnHover : BtnIdle) : BtnOff;
            ModernUI.SetState(b.img, c, hov);
            b.ring.color = hov ? RingHover : RingNone;
            b.label.color = en || sel ? TxtMain : TxtOff;
            b.label.fontStyle = sel ? FontStyle.Bold : FontStyle.Normal;
            if (b.tag != null) b.tag.color = sel ? TxtMain : TxtMuted;
        }
    }
}
