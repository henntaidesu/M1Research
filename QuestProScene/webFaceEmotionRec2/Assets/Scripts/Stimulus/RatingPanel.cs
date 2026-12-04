// RatingPanel.cs
// 自评面板（从 StimulusPlayer 搬出），两种模式由 stimulus.rating 决定：
//
//   full   SAM 面板：效价、唤醒、7 类情绪、强度，点「决定 / 确定」提交。
//          情绪是否必选 / 强度是否出现 / 档数由后端 rating_opts 决定：
//          va_points 5（默认）| 9，intensity_points 3（默认）| 5；没有这两个字段（旧后端）= 9 / 5。
//          5 档 / 3 档（2026-12-03 用户要求）：每个按钮直接写含义（「とても不快」…「とても快」），不显示数字、
//          不要两端锚点行；9 档 / 5 档照旧显示数字 + 两端（与中点）锚点。
//   quick  事件类 / 模仿类试次用的快速面板：N×N 情感网格（N = va_points；x = 效价 1..N 左→右，
//          y = 唤醒 1..N 下→上）+ 7 个情绪按钮。选了格子、且（require_label7 时）选了情绪
//          就自动提交，没有确定按钮。最后一次点击后留 0.5 秒让受试者看到高亮 / 改选，再提交。
//   none   后端直接跳过自评阶段，不会走到这里。
//
// POST /api/stimlib/rating 的 body 带 mode（full | quick）；quick 的 intensity 恒为 0，full 里选了 neutral（特になし）也记 0。
// body 的 valence / arousal / intensity 是第几档（1..档数），同时带 va_points / intensity_points（这次显示的档数），
// 后端据此换成 1–9 / 1–5 的等价值记盘。
// 2026-12-04（用户要求）：rating_opts.ask_arousal = false 时不显示「気持ちの高ぶり」一行（arousal 交 0）；
// 档位文字一律单行（不拆两行），full 面板加宽到 RowW 1840（≈ 46°，5 个按钮各 ≈ 346 单位）。
// 文字一律 verticalOverflow = Overflow（2026-12-03）：头显字体的行高比编辑器大，行标题（高 52、字号 46）与锚点
// （高 44、字号 40）放不下一整行，Legacy Text 会把整行裁掉——真机上只剩数字、看不到「不快－快」等说明。
// 交互：手柄射线（扳机 / A 键点击）或编辑器里的鼠标。
// 真机上没有连着的 Touch 手柄时（手柄休眠 / 没电），面板上提示「请拿起手柄」（C14），
// 状态回报里的 controller 字段同时告诉网页。
// 提交成功后触发 OnSubmitted(stimId)，StimulusPlayer 据此在阶段变化前忽略同一刺激的 rating 阶段（C5）。
//
// ── 布局（2026-11-23 为日本受试者重做；数字都按 2 m 处 1° ≈ 38 画布单位换算）──
//   画布比例沿用旧版：2400 单位 = panelWidth（2.2 m），即 1 单位 ≈ 0.917 mm。
//   full：宽 1672（≈ 42°），高 1310（≈ 33°；不问强度时 ≈ 26°），中心在眼高下方 0.105 m（≈ −3.0°），
//         上沿约 +13.5°、下沿约 −19.5°：不转头即可看到 / 指到所有控件。
//         标题（问题）→ 不快－快 → 覚醒度 → 感情 → 強さ → 底栏（状态 / 提示 + 右下角「決定」）。
//         每行标题左对齐在该行上方；量表两端的锚点文字放在第 1 / 最后一个按钮正下方。
//         所有行等宽、左右边对齐；量表按钮 150×140（中间 ≈ 3.9°×3.7°，两端因斜视 ≈ 3.6°×3.4°），间距 28（≈ 0.7°）；
//         情绪 7 个一行（≈ 5°×3.5°），按情感环形顺序排，「特になし」单独隔开。
//   quick：宽 1898（≈ 47°），高 1360（≈ 34.5°）。网格格子 90（≈ 2.2°）、间距 26（≈ 0.65°）；
//         中间一行 / 一列略亮，标出中性点（中心格不加描边，免得像默认选中）；轴标签紧贴网格四边（上「興奮」、下「落ち着き」、左「不快」、右「快」）。
//         右边一列 7 个情绪按钮（≈ 9°×3.2°）；底栏提示「选好会自动记录」，与网格下方的轴标签隔开 44 单位；
//         待自动提交时底栏显示「即将记录…（可重选）」，缺情绪的提示靠右、落在情绪列下方。
//   强度一行：选了「特になし」时整行变灰、不可点、不必答，标题注明「回答不要」，提交 intensity = 0。
//   规格 v3 §K5（2026-11-25）：唤醒度标题「気持ちの高ぶり（覚醒度）」；愉快度 / 唤醒度第 5 个按钮正下方加中点标签
//   （「どちらでもない」/「ふつう」），与两端锚点同一行、居中；练习试次（trial_class = practice）在面板最上方加一行
//   蓝底药丸「練習です（解析には使いません）」，面板向上下各长半行（full 由 LayoutFull 排；quick 把所有子元素整体下移）。
//   状态：未选 = 深灰；悬停 = 提亮 + 浅蓝描边 + 放大 4%；选中 = 蓝底 + 白描边 + 粗体字（不只靠颜色）。
//   「決定」在必答项没填齐时显示为灰色（仍可点：点了照旧给出缺什么的提示，提交规则不变）。

using System.Collections.Generic;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.UI;

public class RatingPanel
{
    private class Btn
    {
        public Image img, ring; public BoxCollider col; public string kind; public int idx; public Text label; public bool quick;
        public Color idle;          // 未选中、未悬停时的底色（网格中线略亮）
        public Color idleRing;      // 未选中、未悬停时的描边（目前都是 RingNone）
    }

    // ── 外观 ──
    private static readonly Color PanelBg = new Color(0.05f, 0.06f, 0.08f, 0.92f);
    private static readonly Color BtnIdle = new Color(0.15f, 0.17f, 0.22f, 1f);
    private static readonly Color BtnAxis = new Color(0.19f, 0.215f, 0.275f, 1f);       // 网格中线
    private static readonly Color BtnHover = new Color(0.25f, 0.30f, 0.39f, 1f);
    private static readonly Color BtnSel = ModernUI.Accent;
    private static readonly Color BtnSelHover = new Color(0.38f, 0.63f, 1f, 1f);
    private static readonly Color RingHover = new Color(0.55f, 0.76f, 1f, 1f);
    private static readonly Color RingSel = Color.white;
    private static readonly Color RingNone = new Color(1f, 1f, 1f, 0f);
    private static readonly Color RingOff = new Color(1f, 1f, 1f, 0.28f);
    private static readonly Color OkOn = new Color(0.09f, 0.55f, 0.27f, 1f);             // 白字对比度 ≈ 4.6:1
    private static readonly Color OkOnHover = new Color(0.12f, 0.66f, 0.33f, 1f);
    private static readonly Color OkOff = new Color(0.12f, 0.13f, 0.16f, 1f);
    private static readonly Color OkOffHover = new Color(0.19f, 0.21f, 0.26f, 1f);
    private static readonly Color TxtMain = new Color(0.95f, 0.96f, 0.98f, 1f);
    private static readonly Color TxtHead = new Color(0.90f, 0.92f, 0.97f, 1f);
    private static readonly Color TxtAnchor = new Color(0.74f, 0.78f, 0.86f, 1f);
    private static readonly Color TxtMuted = new Color(0.58f, 0.62f, 0.70f, 1f);
    private static readonly Color TxtWarn = new Color(1f, 0.76f, 0.38f, 1f);

    // ── 尺寸（画布单位）──
    private const float RefUnits = 2400f;           // panelWidth 对应的画布单位（与旧版同一比例）
    public const float PanelYOffset = -0.105f;      // 面板中心相对眼高（m）：2 m 处 ≈ −3.0°
    private const float PadX = 48f, PadTop = 30f, PadBottom = 30f;
    private const float RowW = 1840f;               // full 各行等宽（2026-12-04 由 1576 加宽：档位文字单行放得下）
    private const float BtnH = 140f, Gap = 28f, NeutralGap = 60f;
    private const float TitleH = 68f, HeadH = 52f, HeadGap = 6f, AnchorH = 44f, AnchorGap = 4f, SectionGap = 24f;
    private const float FooterGap = 22f, OkW = 360f;
    private const float QuitW = 380f;               // 底栏左边「実験をやめる」（2026-12-04）
    private static readonly Color TxtQuit = new Color(1f, 0.62f, 0.58f, 1f);
    private static readonly Color RingQuit = new Color(1f, 0.55f, 0.50f, 0.45f);
    private const int FsTitle = 58, FsHead = 46, FsBtn = 44, FsAnchor = 40, FsStatus = 44, FsAxis = 42, FsQHead = 40;
    private const int FsWord = 40;                  // 5 档 / 3 档按钮上的文字（单行；最长 8 个全角字 ≈ 320 单位）
    private const int MaxVA = 9, MaxI = 5;          // 按钮按最多档数建好，显示时只用前 N 个
    private const float BtnRadius = 22f, CellRadius = 14f;
    // QSideW 190：英文 Unpleasant / Pleasant 两端同一字号也放得下（ja / zh 只占一部分，文字仍紧贴网格）
    // QFooterGap：网格下方轴标签与底栏提示拉开，免得两行读成一段（提示指的是情绪列 / 自动记录，不是唤醒轴）
    private const float Cell = 90f, CellGap = 26f, QSideW = 190f, QSideGap = 12f, QColGap = 40f, QColW = 340f,
                        QBandH = 50f, QFooterH = 56f, QFooterGap = 44f;
    private static readonly Color TxtAxis = new Color(0.70f, 0.81f, 0.97f, 1f);         // 网格轴标签（与情绪列标题区分）

    private const float QuickSubmitDelay = 0.5f;

    // 练习提示（面板顶部一行药丸）与中点标签
    private const float PracticeH = 72f, PracticeGap = 14f, MidW = 340f;
    private const int FsPractice = 40;
    private static readonly Color PracticeBg = new Color(0.16f, 0.36f, 0.72f, 1f);

    private readonly MonoBehaviour _host;
    private readonly OVRCameraRig _rig;
    private readonly Camera _eye;
    private readonly System.Func<string> _lang;
    private readonly System.Action<GameObject, float, float> _placeInFront;
    /// <summary>按给定朝向（世界 yaw，度）摆面板：(root, 距离, 相对眼高, yaw)。Show 给了 frontYaw 时用它（2026-12-04）</summary>
    public System.Action<GameObject, float, float, float> PlaceAtYawFn;
    private readonly float _panelDistance;
    private readonly float _unit;                   // 每画布单位多少米

    private GameObject _fullRoot, _quickRoot;
    private RectTransform _fullRect, _quickRect;
    private Text _fullTitle, _fullStatus, _quickTitle, _quickStatus;
    private Text _hV, _hA, _hE, _hI, _aVLo, _aVHi, _aALo, _aAHi, _aILo, _aIHi, _qVLo, _qVHi, _aVMid, _aAMid;
    private Image _fullPractice, _quickPractice;          // 练习提示药丸（文字是它的子物体）
    private bool _practice;
    private float _quickBaseH;                           // quick 不带练习提示时的高度
    private readonly List<RectTransform> _quickKids = new List<RectTransform>();
    private readonly List<Vector2> _quickKidPos = new List<Vector2>();
    private bool _quickShifted;
    private readonly List<Btn> _btns = new List<Btn>();
    private readonly List<Btn> _rowV = new List<Btn>(), _rowA = new List<Btn>(), _rowE = new List<Btn>(), _rowI = new List<Btn>();
    private Btn _ok;
    private Btn _quitBtn;                   // 「実験をやめる」（full 底栏左边；点了交给 OnQuit，StimulusPlayer 弹确认框）
    private float _fullH = 1240f, _quickH = 1300f;
    private LineRenderer _laser;

    private readonly List<Btn> _grid = new List<Btn>();          // quick 网格格子，idx = a*9 + v（a, v 从 0 起）
    private float _qGx0, _qGridTop, _qSpan;                       // quick 网格左沿 x / 上沿 top / 边长（不带练习提示时）
    private int _gridN = MaxVA;                                    // quick 网格当前排成 N×N

    private string _mode = "full";
    private int _nVA = MaxVA, _nI = MaxI;   // 这次显示的档数（愉快度 / 激动程度、强度）
    private bool _askArousal = true;        // 这次问不问激动程度（rating_opts.ask_arousal）
    private bool _allowNeutral = true;      // 情绪一行有没有「特になし」（rating_opts.allow_neutral，2026-12-04）
    private bool WordedVA => _nVA <= 5;     // 5 档：按钮写含义，不要锚点行
    private bool WordedI => _nI <= 3;       // 3 档：同上
    private int _selV, _selA, _selE = -1, _selI;
    private bool _askIntensity, _needLabel7;
    private string _ratingFor = "";
    private float _shownAt;
    private bool _submitting;
    private float _quickSubmitAt = -1f;
    private bool _ctrlHint;                  // 状态行正显示「请拿起手柄」
    private bool _statusWarn;                // 状态行正显示提示（橙色）而不是默认说明（灰色）

    /// <summary>自评提交成功（HTTP 200）后调用，参数是 stimulus_id。</summary>
    public System.Action<string> OnSubmitted;

    /// <summary>受试者点了「実験をやめる」（2026-12-04）：StimulusPlayer 弹 QuitPanel 确认框。</summary>
    public System.Action OnQuit;

    /// <summary>暂时不接受任何输入、不画射线（QuitPanel 确认框开着时由 StimulusPlayer 置位；quick 的自动提交也等着）。</summary>
    public bool Suspended;

    public bool Visible => (_fullRoot != null && _fullRoot.activeSelf) || (_quickRoot != null && _quickRoot.activeSelf);

    /// <summary>可见面板上沿相对眼高的高度（m，面板所在距离处）；没有面板可见时 NaN。暂停提示据此摆在面板上方。</summary>
    public float TopEdgeOffsetM
    {
        get
        {
            if (_fullRoot != null && _fullRoot.activeSelf) return PanelYOffset + _fullH * _unit * 0.5f;
            if (_quickRoot != null && _quickRoot.activeSelf) return PanelYOffset + _quickH * _unit * 0.5f;
            return float.NaN;
        }
    }

    public float Distance => _panelDistance;

    /// <summary>当前可见的面板根物体（full / quick），都不可见时 null。</summary>
    public GameObject VisibleRoot =>
        _fullRoot != null && _fullRoot.activeSelf ? _fullRoot : (_quickRoot != null && _quickRoot.activeSelf ? _quickRoot : null);

    /// <summary>不接受点击（射线照常显示）。单人模式暂停中由 StimulusPlayer 置位：那时长按扳机 / A 是「继续」，不能顺手点了评分。
    /// 「実験をやめる」不受影响（暂停中也能退出）。</summary>
    public bool InputBlocked;

    /// <summary>是否连着至少一个 Touch 手柄。</summary>
    public static bool ControllerConnected =>
        (OVRInput.GetConnectedControllers() & (OVRInput.Controller.RTouch | OVRInput.Controller.LTouch)) != 0;

    private string L(string zh, string ja, string en) => StimText.L(_lang(), zh, ja, en);

    public RatingPanel(MonoBehaviour host, OVRCameraRig rig, Camera eye, float panelWidth, float panelDistance,
                       System.Func<string> lang, System.Action<GameObject, float, float> placeInFront)
    {
        _host = host; _rig = rig; _eye = eye; _lang = lang; _placeInFront = placeInFront;
        _panelDistance = panelDistance;
        _unit = panelWidth / RefUnits;
        BuildFull();
        BuildQuick();

        var lgo = new GameObject("StimPlayerPointer");
        _laser = lgo.AddComponent<LineRenderer>();
        _laser.widthMultiplier = 0.005f; _laser.positionCount = 2; _laser.useWorldSpace = true;
        var sh = Shader.Find("Sprites/Default") ?? Shader.Find("Unlit/Color");
        if (sh != null) _laser.material = new Material(sh);
        _laser.startColor = _laser.endColor = new Color(0.4f, 0.7f, 1f, 0.9f);
        _laser.enabled = false;
    }

    private RectTransform MakeRoot(string name, Vector2 size, out GameObject root)
    {
        root = new GameObject(name);
        var canvas = root.AddComponent<Canvas>();
        canvas.renderMode = RenderMode.WorldSpace;
        canvas.worldCamera = _eye;
        var rect = root.GetComponent<RectTransform>();
        rect.sizeDelta = size;
        root.transform.localScale = Vector3.one * _unit;

        var bg = new GameObject("Bg");
        bg.transform.SetParent(rect, false);
        var bgr = bg.AddComponent<RectTransform>();
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;
        var bgi = bg.AddComponent<Image>();
        ModernUI.Round(bgi, 40f);
        bgi.color = PanelBg;
        bgi.raycastTarget = false;
        return rect;
    }

    // 画布坐标：x 以面板中心为 0；y 用「距上沿的距离 top」给出，h 为元素高
    private static void Put(RectTransform r, float panelH, float cx, float top, float w, float h)
    {
        r.anchoredPosition = new Vector2(cx, panelH / 2f - top - h / 2f);
        r.sizeDelta = new Vector2(w, h);
    }

    private static void Put(Text t, float panelH, float cx, float top, float w, float h) => Put(t.rectTransform, panelH, cx, top, w, h);

    private static void Put(Btn b, float panelH, float cx, float top, float w, float h)
    {
        var r = (RectTransform)b.img.transform;
        Put(r, panelH, cx, top, w, h);
        b.col.size = new Vector3(w, h, 10f);
        b.label.rectTransform.sizeDelta = new Vector2(w - 8f, h);
    }

    /// <summary>n 个按钮铺满 [x0, x0+width]；extraGapBefore 号位置前的间距改为 bigGap（-1 = 无）。返回每个按钮的 (中心 x, 宽)。</summary>
    private static Vector2[] RowSlots(int n, float x0, float width, float gap, int extraGapBefore = -1, float bigGap = 0f)
    {
        float gaps = (n - 1) * gap + (extraGapBefore > 0 ? bigGap - gap : 0f);
        float w = (width - gaps) / n;
        var s = new Vector2[n];
        float x = x0;
        for (int i = 0; i < n; i++)
        {
            if (i > 0) x += i == extraGapBefore ? bigGap : gap;
            s[i] = new Vector2(x + w / 2f, w);
            x += w;
        }
        return s;
    }

    private Text Txt(RectTransform parent, string name, int size, Color c, TextAnchor a = TextAnchor.MiddleCenter)
    {
        var t = StimUi.MakeText(parent, "", size, Vector2.zero, new Vector2(100, 50), c, a);
        t.name = name;
        t.verticalOverflow = VerticalWrapMode.Overflow;   // 见文件头：真机字体行高大，Truncate 会把整行裁掉
        return t;
    }

    // ── full：SAM 面板（控件只建一次，位置由 LayoutFull 按是否问强度排）──
    private void BuildFull()
    {
        _fullRect = MakeRoot("StimPlayerRating", new Vector2(RowW + 2 * PadX, _fullH), out _fullRoot);
        var r = _fullRect;
        _fullPractice = MakePracticePill(r);
        _fullTitle = Txt(r, "Title", FsTitle, TxtMain);
        _hV = Txt(r, "LblV", FsHead, TxtHead, TextAnchor.MiddleLeft);
        _aVLo = Txt(r, "AncVLo", FsAnchor, TxtAnchor, TextAnchor.UpperLeft);
        _aVMid = Txt(r, "AncVMid", FsAnchor, TxtAnchor, TextAnchor.UpperCenter);
        _aVHi = Txt(r, "AncVHi", FsAnchor, TxtAnchor, TextAnchor.UpperRight);
        for (int i = 0; i < MaxVA; i++) _rowV.Add(MakeButton(r, "valence", i, (i + 1).ToString(), BtnRadius, false));
        _hA = Txt(r, "LblA", FsHead, TxtHead, TextAnchor.MiddleLeft);
        _aALo = Txt(r, "AncALo", FsAnchor, TxtAnchor, TextAnchor.UpperLeft);
        _aAMid = Txt(r, "AncAMid", FsAnchor, TxtAnchor, TextAnchor.UpperCenter);
        _aAHi = Txt(r, "AncAHi", FsAnchor, TxtAnchor, TextAnchor.UpperRight);
        for (int i = 0; i < MaxVA; i++) _rowA.Add(MakeButton(r, "arousal", i, (i + 1).ToString(), BtnRadius, false));
        _hE = Txt(r, "LblE", FsHead, TxtHead, TextAnchor.MiddleLeft);
        foreach (int k in StimText.DisplayOrder) _rowE.Add(MakeButton(r, "emotion", k, "", BtnRadius, false));
        _hI = Txt(r, "LblI", FsHead, TxtHead, TextAnchor.MiddleLeft);
        _aILo = Txt(r, "AncILo", FsAnchor, TxtAnchor, TextAnchor.UpperLeft);
        _aIHi = Txt(r, "AncIHi", FsAnchor, TxtAnchor, TextAnchor.UpperRight);
        for (int i = 0; i < MaxI; i++) _rowI.Add(MakeButton(r, "intensity", i, (i + 1).ToString(), BtnRadius, false));
        _ok = MakeButton(r, "confirm", 0, "", BtnRadius, false);
        _ok.label.name = "LblOk";
        _quitBtn = MakeButton(r, "quit", 0, "", BtnRadius, false);
        _quitBtn.label.name = "LblQuit";
        _quitBtn.label.color = TxtQuit;
        _quitBtn.idleRing = RingQuit;
        _fullStatus = Txt(r, "Status", FsStatus, TxtMuted, TextAnchor.MiddleRight);
        LayoutFull(true, false);
        _fullRoot.SetActive(false);
    }

    // 练习提示药丸：蓝底圆角 + 白字（宽度在 SetPractice 里按文字定）
    private Image MakePracticePill(RectTransform parent)
    {
        var go = new GameObject("Practice");
        go.transform.SetParent(parent, false);
        go.AddComponent<RectTransform>();
        var img = go.AddComponent<Image>();
        ModernUI.Round(img, PracticeH / 2f);
        img.color = PracticeBg;
        img.raycastTarget = false;
        var t = StimUi.MakeText((RectTransform)go.transform, "", FsPractice, Vector2.zero, new Vector2(100f, PracticeH), Color.white);
        t.name = "PracticeText";
        go.SetActive(false);
        return img;
    }

    private string PracticeText => L("这是练习（不用于分析）", "練習です（解析には使いません）", "Practice (not used in the analysis)");

    // 药丸放在面板顶部 top 处、居中，宽度 = 文字宽 + 左右各 36
    private void PlacePractice(Image pill, float panelH, float top, bool show)
    {
        pill.gameObject.SetActive(show);
        if (!show) return;
        var t = pill.GetComponentInChildren<Text>(true);
        t.text = PracticeText;
        float w = Mathf.Max(360f, t.preferredWidth + 72f);
        Put((RectTransform)pill.transform, panelH, 0f, top, w, PracticeH);
        t.rectTransform.sizeDelta = new Vector2(w - 16f, PracticeH);
        t.rectTransform.anchoredPosition = new Vector2(0f, 3f);   // CJK 字体上沿留白大，视觉上略偏下：抬 3 单位
    }

    private void LayoutFull(bool withIntensity, bool practice)
    {
        float x0 = -RowW / 2f, xr = RowW / 2f;
        float top = PadTop;
        float ancVA = WordedVA ? 0f : AnchorGap + AnchorH;     // 5 档：含义写在按钮上，不要锚点行
        float ancI = WordedI ? 0f : AnchorGap + AnchorH;
        int nScales = _askArousal ? 2 : 1;                    // 不问唤醒度：只有不快－快一行
        float H = PadTop + (practice ? PracticeH + PracticeGap : 0f) + TitleH + 12f
                + nScales * (HeadH + HeadGap + BtnH + ancVA + SectionGap)
                + HeadH + HeadGap + BtnH
                + (withIntensity ? SectionGap + HeadH + HeadGap + BtnH + ancI : 0f)
                + FooterGap + BtnH + PadBottom;
        _fullH = H;
        _fullRect.sizeDelta = new Vector2(RowW + 2 * PadX, H);

        PlacePractice(_fullPractice, H, top, practice);
        if (practice) top += PracticeH + PracticeGap;
        Put(_fullTitle, H, 0f, top, RowW, TitleH);
        top += TitleH + 12f;

        // n = 这次显示的档数：只排前 n 个按钮，其余隐藏（隐藏的按钮不参与射线命中，见 Tick）
        void Scale(Text head, Text lo, Text mid, Text hi, List<Btn> row, int n, bool worded)
        {
            Put(head, H, 0f, top, RowW, HeadH);
            top += HeadH + HeadGap;
            var s = RowSlots(n, x0, RowW, Gap);
            for (int i = 0; i < row.Count; i++)
            {
                row[i].img.gameObject.SetActive(i < n);
                if (i < n) Put(row[i], H, s[i].x, top, s[i].y, BtnH);
            }
            top += BtnH;
            lo.gameObject.SetActive(!worded);
            hi.gameObject.SetActive(!worded);
            if (mid != null) mid.gameObject.SetActive(!worded);
            if (worded) return;
            top += AnchorGap;
            // 两端锚点各占到中点标签之前（留 20 单位），不与中点标签重叠
            float sideW = (RowW - MidW) / 2f - 20f;
            Put(lo, H, x0 + sideW / 2f, top, sideW, AnchorH);  // 左端对齐第 1 个按钮的左边
            Put(hi, H, xr - sideW / 2f, top, sideW, AnchorH);  // 右端对齐最后一个按钮的右边
            if (mid != null) Put(mid, H, s[n / 2].x, top, MidW, AnchorH);   // 中间按钮（9 个里的 5）正下方
            top += AnchorH;
        }

        Scale(_hV, _aVLo, _aVMid, _aVHi, _rowV, _nVA, WordedVA);
        top += SectionGap;
        if (_askArousal)
        {
            Scale(_hA, _aALo, _aAMid, _aAHi, _rowA, _nVA, WordedVA);
            top += SectionGap;
        }
        else
        {
            foreach (var t in new[] { _hA, _aALo, _aAMid, _aAHi }) t.gameObject.SetActive(false);
            foreach (var b in _rowA) b.img.gameObject.SetActive(false);
        }

        Put(_hE, H, 0f, top, RowW, HeadH);
        top += HeadH + HeadGap;
        // 不给「特になし」（allow_neutral = false）：隐藏它（DisplayOrder 里排在最后），其余 6 个均分整行
        int nE = 0;
        foreach (var b in _rowE) if (_allowNeutral || b.idx != StimText.NeutralIndex) nE++;
        var se = _allowNeutral ? RowSlots(nE, x0, RowW, Gap, nE - 1, NeutralGap) : RowSlots(nE, x0, RowW, Gap);
        for (int i = 0, k = 0; i < _rowE.Count; i++)
        {
            bool on = _allowNeutral || _rowE[i].idx != StimText.NeutralIndex;
            _rowE[i].img.gameObject.SetActive(on);
            if (on) { Put(_rowE[i], H, se[k].x, top, se[k].y, BtnH); k++; }
        }
        top += BtnH;

        if (withIntensity)
        {
            top += SectionGap;
            Scale(_hI, _aILo, null, _aIHi, _rowI, _nI, WordedI);
        }

        top += FooterGap;
        Put(_ok, H, xr - OkW / 2f, top, OkW, BtnH);
        // 底栏：[実験をやめる] [提示（右对齐，贴着「決定」）] [決定]
        Put(_quitBtn, H, x0 + QuitW / 2f, top, QuitW, BtnH);
        float stW = RowW - OkW - QuitW - 72f;
        Put(_fullStatus, H, x0 + QuitW + 36f + stW / 2f, top, stW, BtnH);
    }

    // ── quick：9×9 情感网格 + 右侧一列 7 个情绪按钮 ──
    // 网格格子 idx = (arousal-1)*9 + (valence-1)；唤醒 9 在最上面。
    private void BuildQuick()
    {
        float span = 9 * Cell + 8 * CellGap;                                   // 1018
        float W = PadX + QSideW + QSideGap + span + QSideGap + QSideW + QColGap + QColW + PadX;
        float H = PadTop + TitleH + 6f + QBandH + 4f + span + 4f + QBandH + QFooterGap + QFooterH + PadBottom;
        _quickH = H;
        _quickRect = MakeRoot("StimPlayerRatingQuick", new Vector2(W, H), out _quickRoot);
        var r = _quickRect;

        float gx0 = -W / 2f + PadX + QSideW + QSideGap, gcx = gx0 + span / 2f;  // 网格左沿 / 中心 x
        float colCx = W / 2f - PadX - QColW / 2f;
        float top = PadTop;

        _quickTitle = Txt(r, "Title", FsTitle, TxtMain);
        Put(_quickTitle, H, 0f, top, W - 2 * PadX, TitleH);
        top += TitleH + 6f;

        // 上方一栏：唤醒高（网格正上方居中）+ 情绪列标题
        var aHi = Txt(r, "QLblAHi", FsAxis, TxtAxis);
        Put(aHi, H, gcx, top, span, QBandH);
        var qh = Txt(r, "QLblE", FsQHead, TxtHead);
        Put(qh, H, colCx, top, QColW + 2 * QColGap - 8f, QBandH);
        top += QBandH + 4f;

        float gridTop = top;
        _qGx0 = gx0; _qGridTop = gridTop; _qSpan = span;
        for (int a = 0; a < 9; a++)
            for (int v = 0; v < 9; v++)
            {
                var b = MakeButton(r, "grid", a * 9 + v, "", CellRadius, true);
                float cx = gx0 + Cell / 2f + v * (Cell + CellGap);
                float t = gridTop + (8 - a) * (Cell + CellGap);                 // 唤醒 9 在最上面
                Put(b, H, cx, t, Cell, Cell);
                if (a == 4 || v == 4) b.idle = BtnAxis;                          // 中线略亮：标出中性点
                // 中心格不加描边：描边像「已选中 / 默认值」，受试者可能只选情绪、等一个不会来的自动提交
                _grid.Add(b);
            }

        // 情绪列：与网格等高，「特になし」前隔开
        var slots = RowSlots(7, 0f, span, CellGap, 6, CellGap * 2f);
        for (int p = 0; p < 7; p++)
        {
            var b = MakeButton(r, "qemotion", StimText.DisplayOrder[p], "", BtnRadius, true);
            Put(b, H, colCx, gridTop + slots[p].x - slots[p].y / 2f, QColW, slots[p].y);
        }
        top += span + 4f;

        // 效价：网格左右两侧、垂直居中，紧贴网格（Russell 情感网格的标准摆法）。
        // 两端放不下时两边一起缩到同一字号（FitSideLabels），不各自 best-fit 成一大一小
        float midTop = gridTop + span / 2f - 60f;
        _qVLo = Txt(r, "QLblVLo", FsAxis, TxtAxis, TextAnchor.MiddleRight);
        Put(_qVLo, H, gx0 - QSideGap - QSideW / 2f, midTop, QSideW, 120f);
        _qVHi = Txt(r, "QLblVHi", FsAxis, TxtAxis, TextAnchor.MiddleLeft);
        Put(_qVHi, H, gx0 + span + QSideGap + QSideW / 2f, midTop, QSideW, 120f);

        // 下方一栏：唤醒低（网格正下方居中）
        var aLo = Txt(r, "QLblALo", FsAxis, TxtAxis);
        Put(aLo, H, gcx, top, span, QBandH);
        top += QBandH + QFooterGap;

        _quickStatus = Txt(r, "Status", FsStatus, TxtMuted);
        Put(_quickStatus, H, 0f, top, W - 2 * PadX, QFooterH);

        // 练习提示：不另排一遍网格，而是面板加高 PracticeH + PracticeGap、其余子元素整体下移（LayoutQuick）
        _quickBaseH = H;
        foreach (Transform ch in r)
        {
            if (ch.name == "Bg") continue;                                    // 背景是拉伸锚点，跟着面板走
            var rt = (RectTransform)ch;
            _quickKids.Add(rt);
            _quickKidPos.Add(rt.anchoredPosition);
        }
        _quickPractice = MakePracticePill(r);
        _quickRoot.SetActive(false);
    }

    // Put 的 y = H/2 − top − h/2：面板加高 d、所有 top 加 d ⇒ 每个子元素下移 d/2
    private void LayoutQuick(bool practice)
    {
        float d = practice ? PracticeH + PracticeGap : 0f;
        float H = _quickBaseH + d;
        _quickH = H;
        _quickRect.sizeDelta = new Vector2(_quickRect.sizeDelta.x, H);
        bool regrid = _gridN != _nVA;
        if (regrid) PlaceGrid(_nVA);
        if (practice != _quickShifted || regrid)
        {
            for (int i = 0; i < _quickKids.Count; i++) _quickKids[i].anchoredPosition = _quickKidPos[i] - new Vector2(0f, d / 2f);
            _quickShifted = practice;
        }
        PlacePractice(_quickPractice, H, PadTop, practice);
    }

    // 网格排成 n×n：边长不变（格子随 n 变大 / 变小），idx 编码仍是 a*9 + v，只显示 a, v < n 的格子；
    // 位置按不带练习提示的面板高度算，写回 _quickKidPos（LayoutQuick 再统一下移）
    private void PlaceGrid(int n)
    {
        _gridN = n;
        float c = (_qSpan - (n - 1) * CellGap) / n;
        int mid = n / 2;
        foreach (var b in _grid)
        {
            int a = b.idx / 9, v = b.idx % 9;
            bool on = a < n && v < n;
            b.img.gameObject.SetActive(on);
            if (!on) continue;
            Put(b, _quickBaseH, _qGx0 + c / 2f + v * (c + CellGap), _qGridTop + (n - 1 - a) * (c + CellGap), c, c);
            b.idle = a == mid || v == mid ? BtnAxis : BtnIdle;             // 中线略亮：标出中性点
            var rt = (RectTransform)b.img.transform;
            int k = _quickKids.IndexOf(rt);
            if (k >= 0) _quickKidPos[k] = rt.anchoredPosition;
        }
    }

    private Btn MakeButton(RectTransform parent, string kind, int idx, string label, float radius, bool quick)
    {
        var go = new GameObject($"Btn_{kind}_{idx}");
        go.transform.SetParent(parent, false);
        var r = go.AddComponent<RectTransform>();
        r.sizeDelta = new Vector2(100f, 100f);
        var img = go.AddComponent<Image>();
        ModernUI.Round(img, radius);
        img.color = kind == "confirm" ? OkOff : BtnIdle;
        img.raycastTarget = false;
        var col = go.AddComponent<BoxCollider>();

        // 描边（选中 / 悬停）：与按钮同一圆角，叠在底色之上、文字之下
        var rg = new GameObject("Ring");
        rg.transform.SetParent(r, false);
        var rr = rg.AddComponent<RectTransform>();
        rr.anchorMin = Vector2.zero; rr.anchorMax = Vector2.one; rr.offsetMin = rr.offsetMax = Vector2.zero;
        var ring = rg.AddComponent<Image>();
        float ringUnits = kind == "grid" ? 5f : 6f;
        ModernUI.Ring(ring, radius, Mathf.RoundToInt(ringUnits * 64f / radius));
        ring.color = RingNone;
        ring.raycastTarget = false;

        var t = StimUi.MakeText(r, label, FsBtn, Vector2.zero, new Vector2(92f, 100f), TxtMain);
        t.verticalOverflow = VerticalWrapMode.Overflow;   // 两行的档位文字不被裁掉（见文件头）
        var b = new Btn { img = img, ring = ring, col = col, kind = kind, idx = idx, label = t, quick = quick,
                          idle = kind == "confirm" ? OkOff : BtnIdle, idleRing = RingNone };
        _btns.Add(b);
        return b;
    }

    // ── 显示 / 隐藏 ──
    /// <param name="mode">full | quick（其它值按 full）</param>
    /// <param name="practice">练习试次：面板顶部显示「練習です（解析には使いません）」</param>
    /// <param name="vaPoints">愉快度 / 激动程度档数（rating_opts.va_points）：5 | 9，其它值（含旧后端的 0）= 9</param>
    /// <param name="intPoints">强度档数（rating_opts.intensity_points）：3 | 5，其它值 = 5</param>
    /// <param name="askArousal">问不问激动程度（rating_opts.ask_arousal；quick 网格总是两个维度都问）</param>
    /// <param name="allowNeutral">情绪一行给不给「特になし」（rating_opts.allow_neutral；quick 的情绪列总是 7 个）</param>
    public void Show(string stimId, string mode, bool requireLabel7, bool askIntensity, bool practice = false,
                     int vaPoints = 0, int intPoints = 0, bool askArousal = true, bool allowNeutral = true,
                     float frontYaw = float.NaN)
    {
        mode = mode == "quick" ? "quick" : "full";
        int nVA = vaPoints == 5 ? 5 : MaxVA, nI = intPoints == 3 ? 3 : MaxI;
        bool askA = mode == "quick" || askArousal;
        bool allowN = mode == "quick" || allowNeutral;
        if (Visible && _ratingFor == stimId && _mode == mode && _practice == practice && _nVA == nVA && _nI == nI
            && _askArousal == askA && _allowNeutral == allowN) return;
        HideRoots();
        _mode = mode;
        _ratingFor = stimId;
        _practice = practice;
        _nVA = nVA; _nI = nI;
        _askArousal = askA;
        _allowNeutral = allowN;
        _selV = 0; _selA = 0; _selE = -1; _selI = 0; _submitting = false; _quickSubmitAt = -1f; _ctrlHint = false;
        _needLabel7 = requireLabel7;
        _askIntensity = mode == "full" && askIntensity;
        string[] labels = StimText.Labels(_lang());
        GameObject root;

        if (mode == "full")
        {
            root = _fullRoot;
            LayoutFull(_askIntensity, practice);
            _fullTitle.text = L("刚才的场景让你感觉如何？", "今見た場面で、どのように感じましたか？",
                                "How did the scene make you feel?");
            _hV.text = L("愉快度", "不快－快", "Pleasantness");   // ja 与下面量表同向：左 = 不快、右 = 快
            _aVLo.text = L("非常不愉快", "とても不快", "Very unpleasant");
            _aVMid.text = L("中性", "どちらでもない", "Neither");
            _aVHi.text = L("非常愉快", "とても快", "Very pleasant");
            _hA.text = L("情绪激动程度（唤醒度）", "気持ちの高ぶり（覚醒度）", "Arousal (how worked up you felt)");
            _aALo.text = L("非常平静", "とても落ち着いている", "Very calm");
            _aAMid.text = L("一般", "ふつう", "Moderate");
            _aAHi.text = L("非常激动", "とても興奮している", "Very excited");
            _hE.text = _needLabel7
                ? L("最接近你感受的情绪", "感じた感情に最も近いもの", "Emotion closest to what you felt")
                : L("最接近你感受的情绪（可不选）", "感じた感情に最も近いもの（任意）", "Emotion closest to what you felt (optional)");
            UpdateIntensityHeader();
            _aILo.text = L("非常弱", "とても弱い", "Very weak");
            _aIHi.text = L("非常强", "とても強い", "Very strong");
            _hI.gameObject.SetActive(_askIntensity);
            foreach (var t in new[] { _aILo, _aIHi }) t.gameObject.SetActive(_askIntensity && !WordedI);
        }
        else
        {
            root = _quickRoot;
            LayoutQuick(practice);
            // 与 full 的标题同样问「刚才看的场景」，不问「此刻」：自评在刺激结束后才出现，两种面板的标签要量同一件事
            _quickTitle.text = L("选出最接近你刚才观看时感受的格子", "今見た場面で感じた気持ちに近いマスを選んでください",
                                 "Pick the cell closest to how the scene made you feel");
            _qVLo.text = L("不愉快", "不快", "Unpleasant");
            _qVHi.text = L("愉快", "快", "Pleasant");
            FitSideLabels();
            SetLabel(root, "QLblAHi", L("激动", "興奮している", "Excited"));
            SetLabel(root, "QLblALo", L("平静", "落ち着いている", "Calm"));
            SetLabel(root, "QLblE", _needLabel7
                ? L("感受到的情绪", "感じた感情", "Felt emotion")
                : L("感受到的情绪（可不选）", "感じた感情（任意）", "Felt emotion (optional)"));
        }
        RestoreHint();
        foreach (var b in _btns)
        {
            if (b.kind == "intensity") b.img.gameObject.SetActive(_askIntensity && b.idx < _nI);
            if (b.kind == "emotion" || b.kind == "qemotion") b.label.text = labels[b.idx];
            if (b.kind == "confirm") b.label.text = L("确定", "決定", "Confirm");
            if (b.kind == "quit") b.label.text = QuitPanel.QuitLabel(_lang());
            if (b.kind == "valence" || b.kind == "arousal" || b.kind == "intensity") SetScaleLabel(b);
        }
        // 给了本试次全景的正前方（frontYaw）就固定摆在那里，不按弹出那一刻的头部朝向摆（2026-12-04 用户：
        // 「固定住前方，弹出的选择框不需要跟随着移动」）；摆好后面板不动，直到收起
        if (!float.IsNaN(frontYaw) && PlaceAtYawFn != null) PlaceAtYawFn(root, _panelDistance, PanelYOffset, frontYaw);
        else _placeInFront(root, _panelDistance, PanelYOffset);
        root.SetActive(true);
        _shownAt = Time.realtimeSinceStartup;
        RefreshButtons(null);
    }

    // ── 档位按钮上的文字：5 档 / 3 档写含义（左 → 右与原量表同向），9 档 / 5 档写数字 ──
    // 2026-12-04：一律单行（用户要求「按钮文本不要分行」）；按钮各 ≈ 346 单位，字号 40 时最长 8 个全角字
    private string[] ValenceWords => new[] {
        L("非常不愉快", "とても不快", "Very unpleasant"),
        L("有点不愉快", "やや不快", "Unpleasant"),
        L("中性", "どちらでもない", "Neutral"),
        L("有点愉快", "やや快", "Pleasant"),
        L("非常愉快", "とても快", "Very pleasant") };

    private string[] ArousalWords => new[] {
        L("非常平静", "とても落ち着いた", "Very calm"),
        L("有点平静", "やや落ち着いた", "Calm"),
        L("一般", "ふつう", "Moderate"),
        L("有点激动", "やや高ぶった", "Excited"),
        L("非常激动", "とても高ぶった", "Very excited") };

    private string[] IntensityWords => new[] {
        L("弱", "弱い", "Weak"), L("中等", "中くらい", "Moderate"), L("强", "強い", "Strong") };

    private void SetScaleLabel(Btn b)
    {
        bool worded = b.kind == "intensity" ? WordedI : WordedVA;
        string[] words = !worded ? null
                       : b.kind == "valence" ? ValenceWords : b.kind == "arousal" ? ArousalWords : IntensityWords;
        if (words != null && b.idx < words.Length) { b.label.text = words[b.idx]; b.label.fontSize = FsWord; }
        else { b.label.text = (b.idx + 1).ToString(); b.label.fontSize = FsBtn; }
    }

    // 选了「特になし / 中性 / Neutral」：没有「那种情绪」可评强度 → 强度一行变灰、不可点、不必答，提交 intensity = 0
    //（0 与「未问强度」同值，见 prepare_trial_dataset.py；label7 = neutral 可区分）
    private bool IntensitySkipped => _askIntensity && _selE == StimText.NeutralIndex;

    private void UpdateIntensityHeader()
    {
        if (_hI == null) return;
        bool skip = _selE == StimText.NeutralIndex;
        _hI.text = skip
            ? L("情绪强度（选了「中性」，无需回答）", "感情の強さ（「特になし」のため回答不要）", "Intensity (not needed for Neutral)")
            : L("这种情绪的强度", "その感情の強さ", "How strong was that emotion?");
        _hI.color = skip ? TxtMuted : TxtHead;
        Color anc = skip ? new Color(TxtMuted.r, TxtMuted.g, TxtMuted.b, 0.6f) : TxtAnchor;
        if (_aILo != null) _aILo.color = anc;
        if (_aIHi != null) _aIHi.color = anc;
    }

    // quick 网格左右的效价标签：两边用同一字号，放不下时一起缩小（最小 30）
    private void FitSideLabels()
    {
        int size = FsAxis;
        foreach (var t in new[] { _qVLo, _qVHi }) { t.resizeTextForBestFit = false; t.fontSize = FsAxis; }
        float avail = QSideW - 6f;
        while (size > 30 && Mathf.Max(_qVLo.preferredWidth, _qVHi.preferredWidth) > avail)
        {
            size -= 2;
            _qVLo.fontSize = _qVHi.fontSize = size;
        }
    }

    private static void SetLabel(GameObject root, string name, string text)
    {
        foreach (Transform ch in root.transform)
        {
            if (ch.name != name) continue;
            var t = ch.GetComponent<Text>();
            if (t != null) t.text = text;
        }
    }

    private void HideRoots()
    {
        if (_fullRoot != null && _fullRoot.activeSelf) _fullRoot.SetActive(false);
        if (_quickRoot != null && _quickRoot.activeSelf) _quickRoot.SetActive(false);
    }

    public void Hide()
    {
        HideRoots();
        _ratingFor = "";
        _quickSubmitAt = -1f;
        if (_laser != null) _laser.enabled = false;
    }

    // ── 状态行：默认是灰色的操作说明；缺项 / 手柄 / 提交失败时换成橙色提示 ──
    private Text StatusText => _mode == "quick" ? _quickStatus : _fullStatus;

    /// <param name="alignRight">quick 面板：提示指向右边的情绪列时靠右对齐，落在情绪列正下方</param>
    private void SetStatus(string text, bool warn, bool alignRight = false)
    {
        var t = StatusText;
        t.text = text;
        t.color = warn ? TxtWarn : TxtMuted;
        if (_mode == "quick") t.alignment = alignRight ? TextAnchor.MiddleRight : TextAnchor.MiddleCenter;
        _statusWarn = warn;
    }

    private void RestoreHint()
    {
        string hint = _mode == "quick"
            ? (_needLabel7
                ? L("选好格子和情绪后会自动记录", "マスと感情を選ぶと自動で記録されます",
                    "Saved automatically once you pick a cell and an emotion")
                : L("选好格子后会自动记录", "マスを選ぶと自動で記録されます", "Saved automatically once you pick a cell"))
            : L("选好后请按「确定」", "選び終わったら「決定」を押してください", "When you're done, press Confirm");
        SetStatus(hint, false);
    }

    // ── 每帧：射线 / 鼠标交互 ──
    public void Tick()
    {
        if (!Visible) return;
        if (Suspended)
        {
            if (_laser != null) _laser.enabled = false;
            return;
        }
        if (_quickSubmitAt > 0f && Time.realtimeSinceStartup >= _quickSubmitAt) { _quickSubmitAt = -1f; Submit(); }

        bool ctrl = ControllerConnected;
        if (!ctrl && !Application.isEditor)
        {
            // 真机上没有手柄就没法点：提示受试者拿起手柄（Mouse.current 在头显上是 null）
            if (!_ctrlHint)
            {
                _ctrlHint = true;
                SetStatus(ControllerHintText, true);
            }
            if (_laser != null) _laser.enabled = false;
            return;
        }
        if (_ctrlHint) { _ctrlHint = false; RestoreHint(); }
        Ray ray; bool click;
        if (ctrl)
        {
            var c = OVRInput.GetConnectedControllers();
            Transform aim = (c & OVRInput.Controller.RTouch) != 0 ? _rig.rightHandAnchor : _rig.leftHandAnchor;
            if (aim == null) return;
            ray = new Ray(aim.position, aim.forward);
            click = OVRInput.GetDown(OVRInput.Button.PrimaryIndexTrigger)
                 || OVRInput.GetDown(OVRInput.Button.SecondaryIndexTrigger)
                 || OVRInput.GetDown(OVRInput.Button.One);
        }
        else
        {
            if (_eye == null || Mouse.current == null) return;
            ray = _eye.ScreenPointToRay(Mouse.current.position.ReadValue());
            click = Mouse.current.leftButton.wasPressedThisFrame;
        }
        // RaycastAll：场景里可能还有别的面板挡在射线上，只认本面板（当前模式）的按钮
        bool quick = _mode == "quick";
        Btn hover = null;
        Vector3 end = ray.origin + ray.direction * 3f;
        float best = float.MaxValue;
        foreach (var hit in Physics.RaycastAll(ray, 50f))
        {
            foreach (var b in _btns)
            {
                if (b.quick != quick || !b.img.gameObject.activeInHierarchy) continue;
                if (b.kind == "intensity" && IntensitySkipped) continue;   // 灰掉的强度按钮不响应悬停 / 点击
                if (b.col == hit.collider && hit.distance < best) { best = hit.distance; hover = b; end = hit.point; }
            }
        }
        if (_laser != null)
        {
            _laser.enabled = ctrl;
            if (ctrl) { _laser.SetPosition(0, ray.origin); _laser.SetPosition(1, end); }
        }
        RefreshButtons(hover);
        // 单人模式暂停中（InputBlocked）只有「実験をやめる」能点
        if (click && hover != null && (!InputBlocked || hover.kind == "quit")) { ModernUI.Press(hover.img); OnButton(hover); }
    }

    private string ControllerHintText => L("请拿起手柄，扣一下扳机", "コントローラーを手に取り、トリガーを引いてください",
                                           "Pick up a controller and pull the trigger");

    private void OnButton(Btn b)
    {
        if (b.kind == "quit")                   // 提交中也可以退出（确认框由 StimulusPlayer 弹）
        {
            OnQuit?.Invoke();
            return;
        }
        // 提交中（请求在路上）不接受改选：否则面板会亮出新的选择、随后显示「記録しました」，记下的却是改之前的值
        // （审查 2026-11-26）。失败后 _submitting 复位，可以照常改选再提交。
        if (_submitting)
        {
            SetStatus(L("正在记录…", "記録中です…", "Saving…"), false);
            return;
        }
        switch (b.kind)
        {
            case "valence": _selV = b.idx + 1; break;
            case "arousal": _selA = b.idx + 1; break;
            case "emotion": _selE = _selE == b.idx ? -1 : b.idx; break;
            case "intensity": if (IntensitySkipped) return; _selI = b.idx + 1; break;
            case "confirm": Submit(); return;
            case "grid": _selV = b.idx % 9 + 1; _selA = b.idx / 9 + 1; break;
            case "qemotion": _selE = _selE == b.idx ? -1 : b.idx; break;
        }
        if (b.kind == "emotion")
        {
            if (IntensitySkipped) _selI = 0;   // 改选「特になし」时清掉已选的强度，避免灰掉的格子里还亮着一个
            UpdateIntensityHeader();
        }
        RefreshButtons(b);
        if (_mode == "quick")
        {
            // 自动提交：格子已选且（需要时）情绪已选；改选会重新计时
            bool ready = _selV > 0 && _selA > 0 && (!_needLabel7 || _selE >= 0);
            _quickSubmitAt = ready && !_submitting ? Time.realtimeSinceStartup + QuickSubmitDelay : -1f;
            if (_ctrlHint) { }
            else if (ready && !_submitting)
                // 自动提交前的这一小段时间里告诉受试者「马上记录，还能改」
                SetStatus(L("即将记录…（如需修改，请重新选择）", "記録します…（変更する場合は選び直してください）",
                            "Saving… (pick again to change)"), false);
            else if (!ready && _selV > 0 && _needLabel7)
                SetStatus(L("请在右边一列选一个情绪", "右の列から感情を1つ選んでください", "Now pick an emotion on the right"),
                          true, alignRight: true);
            else RestoreHint();
        }
        else if (_statusWarn && !_ctrlHint)
        {
            // 已经提示过缺什么：补上之后提示跟着更新，全齐了回到默认说明
            string err = ValidationError();
            if (err == null) RestoreHint(); else SetStatus(err, true);
        }
    }

    private void RefreshButtons(Btn hover)
    {
        int cellSel = _selV > 0 && _selA > 0 ? (_selA - 1) * 9 + (_selV - 1) : -1;
        bool ready = ValidationError() == null;
        foreach (var b in _btns)
        {
            bool hov = b == hover;
            if (b.kind == "quit")
            {
                ModernUI.SetState(b.img, hov ? BtnHover : BtnIdle, hov);
                b.ring.color = hov ? RingHover : RingQuit;
                b.label.color = TxtQuit;
                b.label.fontStyle = FontStyle.Normal;
                continue;
            }
            if (b.kind == "confirm")
            {
                ModernUI.SetState(b.img, ready ? (hov ? OkOnHover : OkOn) : (hov ? OkOffHover : OkOff), hov);
                b.ring.color = hov ? RingHover : (ready ? RingNone : RingOff);   // 未就绪：淡描边，仍看得出是按钮
                b.label.color = ready ? TxtMain : TxtMuted;
                b.label.fontStyle = ready ? FontStyle.Bold : FontStyle.Normal;
                continue;
            }
            bool sel = (b.kind == "valence" && b.idx + 1 == _selV) || (b.kind == "arousal" && b.idx + 1 == _selA)
                    || ((b.kind == "emotion" || b.kind == "qemotion") && b.idx == _selE)
                    || (b.kind == "intensity" && b.idx + 1 == _selI)
                    || (b.kind == "grid" && b.idx == cellSel);
            if (b.kind == "intensity" && IntensitySkipped)
            {
                Color dim = b.idle; dim.a *= 0.35f;
                ModernUI.SetState(b.img, dim, false);
                b.ring.color = RingNone;
                b.label.color = TxtMuted;
                b.label.fontStyle = FontStyle.Normal;
                continue;
            }
            ModernUI.SetState(b.img, sel ? (hov ? BtnSelHover : BtnSel) : (hov ? BtnHover : b.idle), hov);
            b.ring.color = sel ? RingSel : (hov ? RingHover : b.idleRing);
            b.label.color = TxtMain;
            b.label.fontStyle = sel ? FontStyle.Bold : FontStyle.Normal;
        }
    }

    // 提交前的检查：缺什么就返回给受试者的提示，齐了返回 null
    private string ValidationError()
    {
        if (!_askArousal && _selV == 0)
            return L("请选择愉快度", "「不快－快」を選んでください", "Please rate pleasantness");
        // 不问激动程度时 _selA 永远是 0：只在问的时候检查两维（2026-12-04 真机上「決定」一直按不下去）
        if (_askArousal && (_selV == 0 || _selA == 0))
            return L("请选择愉快度和情绪激动程度", "「不快－快」と「気持ちの高ぶり」を選んでください",
                     "Please rate both pleasantness and arousal");
        if (_needLabel7 && _selE < 0)
            return L("请选择一个情绪", "感情を1つ選んでください", "Please select an emotion");
        if (_askIntensity && _selE >= 0 && !IntensitySkipped && _selI == 0)
            return L("请选择情绪强度", "感情の強さを選んでください", "Please select intensity");
        return null;
    }

    private void Submit()
    {
        if (_submitting) return;
        string err = ValidationError();
        if (err != null)
        {
            SetStatus(err, true);
            return;
        }
        _submitting = true;
        Text status = StatusText;
        int ms = Mathf.RoundToInt((Time.realtimeSinceStartup - _shownAt) * 1000f);
        string label = _selE >= 0 ? StimText.EmotionKeys[_selE] : "";
        string json = "{\"stimulus_id\":\"" + StimNet.Esc(_ratingFor) + "\",\"valence\":" + _selV
                    + ",\"arousal\":" + (_askArousal ? _selA : 0)
                    + ",\"label7\":\"" + label + "\",\"intensity\":" + (_askIntensity && !IntensitySkipped ? _selI : 0)
                    + ",\"rating_ms\":" + ms + ",\"mode\":\"" + _mode + "\""
                    // 这次显示的档数：后端据此把第几档换成 1–9 / 1–5 的等价值（旧后端忽略这两个字段）
                    + ",\"va_points\":" + _nVA + ",\"intensity_points\":" + _nI
                    // 实例绑定（规格 v3 §H）：与状态回报 / blendshape 同一个 instance_id，后端拒收别的实例的评分（409）
                    + ",\"instance_id\":\"" + StimulusPlayer.InstanceId + "\"}";
        string ratedId = _ratingFor;
        _host.StartCoroutine(StimNet.Post("/api/stimlib/rating", json, (code, text) =>
        {
            _submitting = false;
            if (code == 200)
            {
                status.text = L("已记录", "記録しました", "Recorded");
                status.color = TxtMuted;
                Hide();
                OnSubmitted?.Invoke(ratedId);
            }
            else
            {
                status.text = L("提交失败，请重试", "送信できませんでした。もう一度お試しください", "Failed, please retry");
                status.color = TxtWarn;
                if (status == StatusText) _statusWarn = true;
                Debug.LogWarning($"[StimPlayer] 自评提交失败 [{code}] {text}");
            }
        }));
    }

#if UNITY_EDITOR
    // ── 编辑器截图钩子（Assets/Editor/M1UiSnapshot.cs 用；只在编辑器里编译，设备上不存在）──
    // 走真实的 OnButton / RefreshButtons / ValidationError，布局与文案改动会直接反映到截图里。

    public GameObject EditorFullRoot => _fullRoot;
    public GameObject EditorQuickRoot => _quickRoot;

    private Btn EditorFind(string kind, int idx)
    {
        foreach (var b in _btns) if (b.kind == kind && b.idx == idx) return b;
        return null;
    }

    /// <summary>模拟点一下按钮（confirm 不行：会发网络请求）。quick 模式的自动提交只在 Tick 里触发，这里不会提交。</summary>
    public bool EditorClick(string kind, int idx)
    {
        var b = EditorFind(kind, idx);
        if (b == null || kind == "confirm") return false;
        OnButton(b);
        return true;
    }

    /// <summary>射线悬停在某个按钮上（kind 为 null = 不悬停）。</summary>
    public void EditorHover(string kind, int idx) => RefreshButtons(kind == null ? null : EditorFind(kind, idx));

    /// <summary>显示「拿起手柄」提示（真机上没有 Touch 手柄时 Tick 里的那条路径）。</summary>
    public void EditorShowControllerHint()
    {
        _ctrlHint = true;
        SetStatus(ControllerHintText, true);
    }

    /// <summary>按「确定」但没填全时的提示（不发请求）；已填全返回 false。</summary>
    public bool EditorShowValidation()
    {
        string err = ValidationError();
        if (err == null) return false;
        SetStatus(err, true);
        return true;
    }
#endif
}
