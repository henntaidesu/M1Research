// QuitPanel.cs
// 受试者中途退出（2026-12-04，约定 §2.20）：用户要求「可以中途退出的按钮」，随时可退、已采的数据保留。
//
// 两个入口，同一个确认框：
//   1. 评分面板底栏左边的「実験をやめる」（RatingPanel 的 kind "quit" → RatingPanel.OnQuit；单人模式暂停中也能点）；
//   2. 暂停提示条右边的「実験をやめる」（本类的 offer）：正式实验暂停中（受试者长按 B/Y、或其它原因）且评分面板不在时显示，
//      评分面板在时用面板上的那个。
// 确认框：「実験をやめますか？」「ここまでの記録は保存されます。」[続ける] [やめる]（「やめる」红色）。
//   「やめる」→ OnConfirm（StimulusPlayer 打点 subject_quit → 后端按 participant_request 停止，数据保留，
//   结束语换成「実験を終了しました。ご協力ありがとうございました。…」）；框里改成「終了しています…」，
//   后端进入 done 后 StimulusPlayer 关掉本框。10 秒后还在实验里 → 提示再按一次，按钮恢复。
//   「続ける」→ 关掉，回到原来的画面。
// 确认框开着时：评分面板不接受输入（RatingPanel.Suspended），指导语翻页、单人模式长按继续都不响应（StimulusPlayer）。
// 摆放：确认框在 1.8 m（比评分面板 2.0 m 近，叠在它前面），朝向 = 打开它的那个面板（评分面板 / 暂停提示条）的朝向；
//   offer 按钮与暂停提示条同一比例（1 画布单位 = 1 mm）、同一高度，紧贴在它右边。
// 外观、射线操作与 StartPanel 相同（深色圆角、扳机 / A 点击，编辑器里用鼠标）。

using System.Collections.Generic;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.UI;

public class QuitPanel
{
    private class Btn
    {
        public Image img, ring; public BoxCollider col; public Text label; public string kind;
        public Color idle, hover;
    }

    public const float Dist = 1.8f, YOffset = -0.05f;
    private const float Unit = 0.00085f;                 // 确认框：1 画布单位 = 0.85 mm（与 StartPanel 相同）
    private const float W = 1100f, H = 480f, PadX = 50f, PadTop = 44f, PadBottom = 40f;
    private const float TitleH = 76f, BodyH = 110f, BtnH = 104f, BtnGap = 40f;
    private const float OfferUnit = 0.001f;              // offer：与暂停提示条同一比例（1 mm）
    private const float OfferW = 420f, OfferH = 104f, OfferGap = 24f;
    private const int FsTitle = 56, FsBody = 42, FsBtn = 46, FsOffer = 44;
    private const float SendTimeoutSec = 10f;
    private const float ClickGuardSec = 0.3f;            // 打开后这么久内的点击不算（同一下扳机不会穿到确认框里）

    private static readonly Color Bg = new Color(0.05f, 0.06f, 0.08f, 0.96f);
    private static readonly Color BtnIdle = new Color(0.15f, 0.17f, 0.22f, 1f);
    private static readonly Color BtnHover = new Color(0.25f, 0.30f, 0.39f, 1f);
    private static readonly Color BtnQuit = new Color(0.62f, 0.16f, 0.16f, 1f);       // 白字对比度 ≈ 6.5:1
    private static readonly Color BtnQuitHover = new Color(0.76f, 0.22f, 0.22f, 1f);
    private static readonly Color RingHover = new Color(0.55f, 0.76f, 1f, 1f);
    private static readonly Color RingNone = new Color(1f, 1f, 1f, 0f);
    private static readonly Color RingOffer = new Color(1f, 0.55f, 0.50f, 0.55f);
    private static readonly Color TxtMain = new Color(0.95f, 0.96f, 0.98f, 1f);
    private static readonly Color TxtMuted = new Color(0.74f, 0.78f, 0.86f, 1f);
    private static readonly Color TxtWarn = new Color(1f, 0.76f, 0.38f, 1f);
    private static readonly Color TxtQuit = new Color(1f, 0.62f, 0.58f, 1f);

    private readonly OVRCameraRig _rig;
    private readonly Camera _eye;
    private readonly System.Func<string> _lang;
    private readonly System.Func<Transform> _eyeAnchor;

    private GameObject _root, _offer;
    private BoxCollider _rootCol;
    private Text _title, _body;
    private Btn _cancel, _quit, _offerBtn;
    private readonly List<Btn> _btns = new List<Btn>();
    private LineRenderer _laser;
    private Btn _hover;
    private string _from = "";
    private float _lastClickAt = -10f, _sentAt = -1f;
    private bool _sendFailed;

    /// <summary>受试者在确认框里按了「やめる」。参数 = 从哪里打开的（rating / pause）。</summary>
    public System.Action<string> OnConfirm;

    public bool ConfirmOpen => _root != null && _root.activeSelf;
    public bool OfferVisible => _offer != null && _offer.activeSelf;

    private string L(string zh, string ja, string en) => StimText.L(_lang(), zh, ja, en);

    /// <summary>按钮上的字（评分面板的入口也用这句）。</summary>
    public static string QuitLabel(string lang) => StimText.L(lang, "结束实验", "実験をやめる", "Quit");

    public QuitPanel(OVRCameraRig rig, Camera eye, System.Func<string> lang, System.Func<Transform> eyeAnchor)
    {
        _rig = rig; _eye = eye; _lang = lang; _eyeAnchor = eyeAnchor;
        BuildConfirm();
        BuildOffer();
        var lgo = new GameObject("StimPlayerQuitPointer");
        _laser = lgo.AddComponent<LineRenderer>();
        _laser.widthMultiplier = 0.005f; _laser.positionCount = 2; _laser.useWorldSpace = true;
        var sh = Shader.Find("Sprites/Default") ?? Shader.Find("Unlit/Color");
        if (sh != null) _laser.material = new Material(sh);
        _laser.startColor = _laser.endColor = new Color(0.4f, 0.7f, 1f, 0.9f);
        _laser.enabled = false;
    }

    // ── 构建 ─────────────────────────────────────────────────────────
    private static GameObject MakeCanvas(string name, Vector2 size, float unit, Camera eye, out RectTransform rect)
    {
        var go = new GameObject(name);
        var canvas = go.AddComponent<Canvas>();
        canvas.renderMode = RenderMode.WorldSpace;
        canvas.worldCamera = eye;
        rect = go.GetComponent<RectTransform>();
        rect.sizeDelta = size;
        go.transform.localScale = Vector3.one * unit;
        return go;
    }

    private static Image NewImage(RectTransform parent, string name, Color color, float radius)
    {
        var go = new GameObject(name);
        go.transform.SetParent(parent, false);
        var r = go.AddComponent<RectTransform>();
        r.anchorMin = Vector2.zero; r.anchorMax = Vector2.one; r.offsetMin = r.offsetMax = Vector2.zero;
        var img = go.AddComponent<Image>();
        ModernUI.Round(img, radius);
        img.color = color;
        img.raycastTarget = false;
        return img;
    }

    // 画布坐标：x 以中心为 0；y 用「距上沿的距离 top」给出
    private static void Put(RectTransform r, float panelH, float cx, float top, float w, float h)
    {
        r.anchoredPosition = new Vector2(cx, panelH / 2f - top - h / 2f);
        r.sizeDelta = new Vector2(w, h);
    }

    private Btn MakeButton(RectTransform parent, string kind, int fs, Color idle, Color hover, Color txt, float radius)
    {
        var go = new GameObject($"Btn_{kind}");
        go.transform.SetParent(parent, false);
        var r = go.AddComponent<RectTransform>();
        var img = go.AddComponent<Image>();
        ModernUI.Round(img, radius);
        img.color = idle;
        img.raycastTarget = false;
        var col = go.AddComponent<BoxCollider>();

        var rg = new GameObject("Ring");
        rg.transform.SetParent(r, false);
        var rr = rg.AddComponent<RectTransform>();
        rr.anchorMin = Vector2.zero; rr.anchorMax = Vector2.one; rr.offsetMin = rr.offsetMax = Vector2.zero;
        var ring = rg.AddComponent<Image>();
        ModernUI.Ring(ring, radius, Mathf.RoundToInt(5f * 64f / radius));
        ring.color = RingNone;
        ring.raycastTarget = false;

        var t = StimUi.MakeText(r, "", fs, Vector2.zero, new Vector2(100f, 100f), txt);
        t.name = "Label";
        var tr = t.rectTransform;
        tr.anchorMin = Vector2.zero; tr.anchorMax = Vector2.one; tr.offsetMin = new Vector2(8f, 0f); tr.offsetMax = new Vector2(-8f, 0f);
        t.verticalOverflow = VerticalWrapMode.Overflow;
        var b = new Btn { img = img, ring = ring, col = col, label = t, kind = kind, idle = idle, hover = hover };
        _btns.Add(b);
        return b;
    }

    private static void Size(Btn b, float panelH, float cx, float top, float w, float h)
    {
        Put((RectTransform)b.img.transform, panelH, cx, top, w, h);
        b.col.size = new Vector3(w, h, 10f);
    }

    private void BuildConfirm()
    {
        _root = MakeCanvas("StimPlayerQuitConfirm", new Vector2(W, H), Unit, _eye, out RectTransform r);
        _rootCol = _root.AddComponent<BoxCollider>();         // 射线停在框的表面，不穿到后面的评分面板
        _rootCol.size = new Vector3(W, H, 10f);
        NewImage(r, "Bg", Bg, 40f);
        _title = StimUi.MakeText(r, "", FsTitle, Vector2.zero, Vector2.one, TxtMain);
        _title.fontStyle = FontStyle.Bold;
        Put(_title.rectTransform, H, 0f, PadTop, W - 2 * PadX, TitleH);
        _body = StimUi.MakeText(r, "", FsBody, Vector2.zero, Vector2.one, TxtMuted);
        _body.verticalOverflow = VerticalWrapMode.Overflow;
        _body.lineSpacing = 1.05f;
        Put(_body.rectTransform, H, 0f, PadTop + TitleH + 20f, W - 2 * PadX, BodyH);
        float bw = (W - 2 * PadX - BtnGap) / 2f, top = H - PadBottom - BtnH;
        _cancel = MakeButton(r, "cancel", FsBtn, BtnIdle, BtnHover, TxtMain, 22f);
        Size(_cancel, H, -(BtnGap + bw) / 2f, top, bw, BtnH);
        _quit = MakeButton(r, "quit", FsBtn, BtnQuit, BtnQuitHover, TxtMain, 22f);
        Size(_quit, H, (BtnGap + bw) / 2f, top, bw, BtnH);
        _quit.label.fontStyle = FontStyle.Bold;
        _root.SetActive(false);
    }

    private void BuildOffer()
    {
        _offer = MakeCanvas("StimPlayerQuitOffer", new Vector2(OfferW, OfferH), OfferUnit, _eye, out RectTransform r);
        _offerBtn = MakeButton(r, "offer", FsOffer, new Color(0.05f, 0.06f, 0.08f, 0.92f), BtnHover, TxtQuit, 30f);
        Size(_offerBtn, OfferH, 0f, 0f, OfferW, OfferH);
        _offerBtn.ring.color = RingOffer;
        _offer.SetActive(false);
    }

    // ── 显示 / 隐藏 ──────────────────────────────────────────────────
    /// <summary>暂停提示条右边显示「実験をやめる」：note = 提示条根物体（画布单位 1 mm），noteW = 它的宽（画布单位）。
    /// 每帧调用都行（只更新位置）。确认框开着时不显示。</summary>
    public void ShowOffer(Transform note, float noteW)
    {
        if (ConfirmOpen || note == null) { HideOffer(); return; }
        _offerBtn.label.text = QuitLabel(_lang());
        _offer.transform.rotation = note.rotation;
        _offer.transform.position = note.position + note.right * ((noteW / 2f + OfferGap + OfferW / 2f) * OfferUnit);
        if (!_offer.activeSelf)
        {
            _offer.SetActive(true);
            RefreshButtons();
        }
    }

    public void HideOffer()
    {
        if (_offer != null && _offer.activeSelf) _offer.SetActive(false);
    }

    /// <summary>打开确认框。from = rating / pause（打点 detail 用）；fwd = 摆放朝向（打开它的面板的 forward，水平分量）。</summary>
    public void Open(string from, Vector3 fwd)
    {
        _from = from ?? "";
        _sentAt = -1f;
        _sendFailed = false;
        HideOffer();
        fwd.y = 0f;
        if (fwd.sqrMagnitude < 1e-4f)
        {
            Transform e = _eyeAnchor != null ? _eyeAnchor() : null;
            fwd = e != null ? e.forward : Vector3.forward;
            fwd.y = 0f;
            if (fwd.sqrMagnitude < 1e-4f) fwd = Vector3.forward;
        }
        fwd.Normalize();
        Transform eye = _eyeAnchor != null ? _eyeAnchor() : null;
        Vector3 origin = eye != null ? eye.position : Vector3.zero;
        _root.transform.position = origin + fwd * Dist + Vector3.up * YOffset;
        _root.transform.rotation = Quaternion.LookRotation(fwd, Vector3.up);
        _lastClickAt = Time.realtimeSinceStartup;
        _hover = null;
        RefreshTexts();
        _root.SetActive(true);
        RefreshButtons();
        Debug.Log($"[StimPlayer] 受试者打开「実験をやめる」确认框（from={_from}）");
    }

    public void Close()
    {
        if (_root != null && _root.activeSelf) _root.SetActive(false);
        _sentAt = -1f;
        _sendFailed = false;
        _hover = null;
        if (_laser != null) _laser.enabled = false;
    }

    private void RefreshTexts()
    {
        _title.text = L("要结束实验吗？", "実験をやめますか？", "Quit the experiment?");
        if (_sentAt >= 0f)
            _body.text = L("正在结束…", "終了しています…", "Ending…");
        else if (_sendFailed)
            _body.text = L("没能结束。\n请再按一次「结束」。", "終了できませんでした。\nもう一度「やめる」を押してください。",
                           "Could not end the session.\nPlease press Quit again.");
        else
            _body.text = L("到目前为止的记录会被保存。", "ここまでの記録は保存されます。", "What has been recorded so far will be kept.");
        _body.color = _sendFailed && _sentAt < 0f ? TxtWarn : TxtMuted;
        _cancel.label.text = L("继续", "続ける", "Continue");
        _quit.label.text = L("结束", "やめる", "Quit");
        bool btns = _sentAt < 0f;
        _cancel.img.gameObject.SetActive(btns);
        _quit.img.gameObject.SetActive(btns);
    }

    private void RefreshButtons()
    {
        foreach (var b in _btns)
        {
            bool hov = b == _hover;
            ModernUI.SetState(b.img, hov ? b.hover : b.idle, hov);
            b.ring.color = hov ? RingHover : (b.kind == "offer" ? RingOffer : RingNone);
        }
    }

    // ── 每帧：射线 / 点击，发出后的超时 ──────────────────────────────
    public void Tick()
    {
        float now = Time.realtimeSinceStartup;
        if (ConfirmOpen && _sentAt >= 0f && now - _sentAt > SendTimeoutSec)
        {
            // 后端 10 秒还没结束这一场（打点没送达 / 旧后端）：让受试者再按一次
            _sentAt = -1f;
            _sendFailed = true;
            RefreshTexts();
            Debug.LogWarning("[StimPlayer] subject_quit 发出 10 秒后实验仍在进行：恢复确认框的按钮");
        }
        if (!ConfirmOpen && !OfferVisible)
        {
            if (_laser.enabled) _laser.enabled = false;
            _hover = null;
            return;
        }
        if (!GetRay(out Ray ray, out bool click, out bool ctrl)) { _laser.enabled = false; return; }
        Btn hover = null;
        Vector3 end = ray.origin + ray.direction * 3f;
        float best = float.MaxValue, bestBtn = float.MaxValue;
        foreach (var hit in Physics.RaycastAll(ray, 50f))
        {
            Btn b = null;
            foreach (var x in _btns)
                if (x.col == hit.collider && x.img.gameObject.activeInHierarchy) { b = x; break; }
            if (b == null && !(ConfirmOpen && hit.collider == _rootCol)) continue;
            if (hit.distance < best) { best = hit.distance; end = hit.point; }
            if (b != null && hit.distance < bestBtn) { bestBtn = hit.distance; hover = b; }
        }
        // 确认框开着时只认框里的按钮；只有 offer 时只认 offer
        if (hover != null && ConfirmOpen && hover.kind == "offer") hover = null;
        // 只有 offer 时，射线没打到它就不画（别的面板 / 卡片有自己的射线或不需要射线）
        _laser.enabled = ctrl && (ConfirmOpen || hover != null);
        if (_laser.enabled) { _laser.SetPosition(0, ray.origin); _laser.SetPosition(1, end); }
        if (hover != _hover)
        {
            _hover = hover;
            RefreshButtons();
        }
        if (click && hover != null && now - _lastClickAt > ClickGuardSec)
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
            case "offer":
                Open("pause", _offer.transform.forward);
                return;
            case "cancel":
                Debug.Log($"[StimPlayer] 受试者在确认框里选了「続ける」（from={_from}）");
                Close();
                return;
            case "quit":
                if (_sentAt >= 0f) return;
                _sentAt = Time.realtimeSinceStartup;
                _sendFailed = false;
                _hover = null;
                RefreshTexts();
                RefreshButtons();
                OnConfirm?.Invoke(_from);
                return;
        }
    }

#if UNITY_EDITOR
    // 编辑器截图钩子（M1UiSnapshot）：不发打点，只看确认框 / 发出后的样子
    public GameObject EditorConfirmRoot => _root;
    public GameObject EditorOfferRoot => _offer;
    public void EditorShowSending()
    {
        _sentAt = Time.realtimeSinceStartup;
        RefreshTexts();
    }
#endif
}
