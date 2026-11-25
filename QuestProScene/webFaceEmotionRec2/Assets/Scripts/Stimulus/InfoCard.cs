// InfoCard.cs
// 受试者看的说明卡片（规格 v3 §K2：头显内指导语 instructions、表演校准说明 posed_intro）。
// 正前方 2.0 m、眼高下方 5 cm 一块深色圆角卡片（与自评面板同一底色），画布 1 单位 = 1 mm：
//   宽 1360（≈ 37.6°）× 高 820（≈ 23.2°）；标题 60 号（≈ 1.7°）左上，页码 40 号右上，标题下一条细分隔线；
//   正文 48 号（≈ 1.37°）左对齐、手动换行（每行 ≤ 约 24 个全角字），最多 8 行；
//   底栏：左 = 返回提示（灰），右 = 下一步提示（蓝色药丸；倒计时 / 等待时灰色药丸，缺手柄时橙字无底）。
// 文字只用 StimUi.MakeText（字体 VREmotionSelectionUI.ResolveFont：日文字体优先）。
// 文案在 StimInstructionText（下方），按 StimText.L 三语（ja 为主）。

using UnityEngine;
using UnityEngine.UI;

public class InfoCard
{
    public const float Dist = 2.0f, YOffset = -0.05f;
    private const float Unit = 0.001f;                  // m / 画布单位
    private const float W = 1360f, H = 820f, PadX = 64f, PadTop = 40f, PadBottom = 34f;
    private const float TitleH = 84f, RuleGap = 14f, BodyGap = 26f, FootH = 76f, FootGap = 18f, PageW = 220f;
    private const int FsTitle = 60, FsPage = 40, FsBody = 48, FsFoot = 40;

    private static readonly Color Bg = new Color(0.05f, 0.06f, 0.08f, 0.92f);
    private static readonly Color TxtMain = new Color(0.95f, 0.96f, 0.98f, 1f);
    private static readonly Color TxtMuted = new Color(0.62f, 0.66f, 0.74f, 1f);
    private static readonly Color TxtWarn = new Color(1f, 0.76f, 0.38f, 1f);
    private static readonly Color PillOn = new Color(0.16f, 0.40f, 0.82f, 1f);        // 白字对比度 ≈ 6:1
    private static readonly Color PillOff = new Color(0.17f, 0.19f, 0.24f, 1f);

    public readonly GameObject Root;
    private readonly Text _title, _page, _body, _footL, _footR;
    private readonly Image _pill;

    public InfoCard(Camera eye)
    {
        Root = new GameObject("StimPlayerInfoCard");
        var c = Root.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = eye;
        var r = Root.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(W, H);
        Root.transform.localScale = Vector3.one * Unit;

        var bg = NewImage(r, "Bg", Bg, 40f);
        var bgr = bg.rectTransform;
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;

        float inner = W - 2 * PadX;
        float top = PadTop;
        _title = StimUi.MakeText(r, "", FsTitle, Vector2.zero, Vector2.one, TxtMain, TextAnchor.MiddleLeft);
        _title.name = "Title";
        Put(_title.rectTransform, -W / 2f + PadX + (inner - PageW) / 2f, top, inner - PageW, TitleH);
        _page = StimUi.MakeText(r, "", FsPage, Vector2.zero, Vector2.one, TxtMuted, TextAnchor.MiddleRight);
        _page.name = "Page";
        Put(_page.rectTransform, W / 2f - PadX - PageW / 2f, top, PageW, TitleH);
        top += TitleH + RuleGap;
        var rule = NewImage(r, "Rule", new Color(1f, 1f, 1f, 0.14f), 0f);
        Put(rule.rectTransform, 0f, top, inner, 3f);
        top += 3f + BodyGap;

        float footTop = H - PadBottom - FootH;
        _body = StimUi.MakeText(r, "", FsBody, Vector2.zero, Vector2.one, TxtMain, TextAnchor.UpperLeft);
        _body.name = "Body";
        _body.lineSpacing = 1.08f;
        Put(_body.rectTransform, 0f, top, inner, footTop - FootGap - top);

        _footL = StimUi.MakeText(r, "", FsFoot, Vector2.zero, Vector2.one, TxtMuted, TextAnchor.MiddleLeft);
        _footL.name = "FootL";
        Put(_footL.rectTransform, -W / 2f + PadX + inner * 0.25f, footTop, inner * 0.5f, FootH);
        _pill = NewImage(r, "Pill", PillOn, FootH / 2f);
        Put(_pill.rectTransform, W / 2f - PadX - 200f, footTop, 400f, FootH);
        _footR = StimUi.MakeText(r, "", FsFoot, Vector2.zero, Vector2.one, Color.white, TextAnchor.MiddleCenter);
        _footR.name = "FootR";
        Put(_footR.rectTransform, W / 2f - PadX - 200f, footTop, 400f, FootH);
        Root.SetActive(false);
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

    // 画布坐标：x = 中心，top = 距卡片上沿
    private static void Put(RectTransform rt, float cx, float top, float w, float h)
    {
        rt.anchoredPosition = new Vector2(cx, H / 2f - top - h / 2f);
        rt.sizeDelta = new Vector2(w, h);
    }

    public bool Visible => Root != null && Root.activeSelf;

    /// <summary>卡片上沿相对眼高（m，Dist 处）。暂停提示据此摆在卡片上方。</summary>
    public float TopEdgeOffsetM => YOffset + H * Unit * 0.5f;

    /// <summary>右下角提示的样式：Action = 蓝色药丸（按扳机等可做的操作）；Passive = 灰色药丸（倒计时 / 等待）；Warn = 橙字无底。</summary>
    public enum FootStyle { Action, Passive, Warn }

    public void Set(string title, string page, string body, string footLeft, string footRight, FootStyle style)
    {
        _title.text = title ?? "";
        _page.text = page ?? "";
        _body.text = body ?? "";
        _footL.text = footLeft ?? "";
        _footR.text = footRight ?? "";
        bool hasRight = !string.IsNullOrEmpty(footRight);
        _pill.gameObject.SetActive(hasRight && style != FootStyle.Warn);
        _pill.color = style == FootStyle.Action ? PillOn : PillOff;
        _footR.color = style == FootStyle.Warn ? TxtWarn : (style == FootStyle.Action ? Color.white : TxtMain);
        // 药丸宽度跟着文字走（最宽 = 底栏右边 60%）；缺手柄的橙字提示较长，整条底栏右对齐
        float inner = W - 2 * PadX;
        float maxW = style == FootStyle.Warn ? inner : inner * 0.6f;
        float w = Mathf.Clamp(_footR.preferredWidth + 64f, 260f, maxW);
        float footTop = H - PadBottom - FootH;
        float cx = W / 2f - PadX - w / 2f;
        Put(_pill.rectTransform, cx, footTop, w, FootH);
        Put(_footR.rectTransform, cx, footTop, w, FootH);
        _footR.alignment = style == FootStyle.Warn ? TextAnchor.MiddleRight : TextAnchor.MiddleCenter;
        if (style == FootStyle.Warn) _footL.text = "";
    }
}

/// <summary>头显内指导语（规格 v3 §K2）与表演校准说明卡片的文案。ja 为主，zh / en 同义；终稿由母语者审阅。</summary>
public static class StimInstructionText
{
    public const int Pages = 5;

    /// <summary>本场的参数（取自 playback 状态的 run / rating_opts；拿不到的按缺省）。</summary>
    public struct Ctx
    {
        public int minutes;           // 全程约多少分钟（0 = 不提）
        public bool breaks;           // 中途有休息
        public bool posed;            // 有表演校准
        public int practice;          // 练习试次数（0 = 不提）
        public bool askIntensity;     // 自评问强度
    }

    public static string Title(string lang, int page)
    {
        switch (page)
        {
            case 0: return StimText.L(lang, "关于本实验", "この実験について", "About this experiment");
            case 1: return StimText.L(lang, "观看时请注意", "見るときのお願い", "While watching");
            case 2: return StimText.L(lang, "如何回答", "回答のしかた", "How to answer");
            case 3: return StimText.L(lang, "想停下来时", "やめたいとき", "If you want to stop");
            default: return StimText.L(lang, "准备好后", "準備ができたら", "When you are ready");
        }
    }

    public static string Body(string lang, int page, Ctx c)
    {
        switch (page)
        {
            case 0:
            {
                string ja = "これから、360° の映像をいくつか\n見ていただきます。";
                string zh = "接下来请您观看若干段 360° 影像。";
                string en = "You will watch several 360° videos.";
                string jaT = "", zhT = "", enT = "";
                if (c.minutes > 0)
                {
                    jaT = $"全体でおよそ {c.minutes} 分です。";
                    zhT = $"全程约 {c.minutes} 分钟";
                    enT = $"The whole session takes about {c.minutes} minutes";
                }
                if (c.breaks)
                {
                    jaT += (jaT.Length > 0 ? "\n" : "") + "途中で休憩があります。";
                    zhT += (zhT.Length > 0 ? "，" : "") + "中间有休息";
                    enT += (enT.Length > 0 ? ",\nwith breaks in between" : "There are breaks in between");
                }
                if (zhT.Length > 0) zhT += "。";
                if (enT.Length > 0) enT += ".";
                return StimText.L(lang, zh + (zhT.Length > 0 ? "\n\n" + zhT : ""),
                                  ja + (jaT.Length > 0 ? "\n\n" + jaT : ""),
                                  en + (enT.Length > 0 ? "\n\n" + enT : ""));
            }
            case 1:
                return StimText.L(lang,
                    "影像出现后，可以自然地四处观看。\n\n"
                    + (c.posed ? "不需要刻意做表情。\n（只有在做表情的环节才需要）" : "不需要刻意做表情。")
                    + "\n\n观看期间请尽量不要说话。",
                    "映像が出たら、自然に見回してかまいません。\n\n"
                    + (c.posed ? "表情を意識してつくる必要はありません。\n（表情をつくる課題のときだけお願いします）"
                               : "表情を意識してつくる必要はありません。")
                    + "\n\n映像の間は、なるべく話さないでください。",
                    "Feel free to look around naturally.\n\n"
                    + (c.posed ? "No need to make facial expressions on purpose\n(except in the facial-expression task)."
                               : "No need to make facial expressions on purpose.")
                    + "\n\nPlease try not to talk while a video is shown.");
            // 效价量表按自评面板的标题与方向写（左 = 不快、右 = 快）：ja「不快－快」，zh「愉快度（不愉快－愉快）」，
            // en「Pleasantness (unpleasant – pleasant)」——不写成「快－不快」，免得受试者以为左边是「快」
            case 2:
                return StimText.L(lang,
                    "每段影像之后，请回答您的感受。\n"
                    + "・愉快度（不愉快－愉快）：感觉有多愉快\n"
                    + "・情绪激动程度：平静 ⇔ 激动\n"
                    + "・最接近的情绪：选一个最接近的\n　（也可以选「中性」）"
                    + (c.askIntensity ? "\n・强度：这种情绪有多强" : ""),
                    "映像のあと、感じたことを答えてください。\n"
                    + "・不快－快：どのくらい心地よかったか\n"
                    + "・気持ちの高ぶり：落ち着いている ⇔ 興奮している\n"
                    + "・最も近い感情：いちばん近いものを 1 つ\n　（「特になし」も選べます）"
                    + (c.askIntensity ? "\n・強さ：その感情がどのくらい強かったか" : ""),
                    "After each video, tell us how you felt.\n"
                    + "• Pleasantness (unpleasant – pleasant):\n   how pleasant it felt\n"
                    + "• Arousal: calm ⇔ worked up\n"
                    + "• Closest emotion: pick one\n   (Neutral is fine too)"
                    + (c.askIntensity ? "\n• Intensity: how strong that emotion was" : ""));
            case 3:
                return StimText.L(lang,
                    "如果感到不适，可以随时\n长按右手手柄上的 B 键，或直接告诉实验员。\n\n中途停止不会给您带来任何不利。",
                    "気分が悪くなったら、いつでも\n右手コントローラーの B ボタンを長押しするか、\n声をかけてください。\n\n途中でやめても、不利益はありません。",
                    "If you feel unwell, at any time\npress and hold the B button on the right controller,\nor just tell the experimenter.\n\nYou can stop at any time without any penalty.");
            default:
            {
                string ja = "トリガーを引くと始まります。", zh = "扣动扳机即开始。", en = "Pull the trigger to begin.";
                if (c.practice == 1)
                {
                    ja += "\n最初の 1 回は練習です。"; zh += "\n第 1 段是练习。"; en += "\nThe first trial is a practice.";
                }
                else if (c.practice > 1)
                {
                    ja += $"\n最初の {c.practice} 回は練習です。"; zh += $"\n前 {c.practice} 段是练习。";
                    en += $"\nThe first {c.practice} trials are practice.";
                }
                return StimText.L(lang, zh, ja, en);
            }
        }
    }

    public static string Back(string lang) => StimText.L(lang, "◀ B / X 键：返回", "◀ B / X ボタン：戻る", "◀ B / X: back");
    public static string Next(string lang) => StimText.L(lang, "扣扳机：下一页 ▶", "トリガー：次へ ▶", "Trigger: next ▶");
    public static string Start(string lang) => StimText.L(lang, "扣扳机：开始 ▶", "トリガー：開始 ▶", "Trigger: start ▶");
    public static string Starting(string lang) => StimText.L(lang, "即将开始…", "まもなく始まります…", "Starting soon…");
    public static string Paused(string lang) => StimText.L(lang, "已暂停", "一時停止中", "Paused");

    // ── 表演校准说明（posed_intro）──
    public static string PosedIntroTitle(string lang) =>
        StimText.L(lang, "做表情环节", "表情をつくる課題", "Facial expression task");

    public static string PosedIntroBody(string lang) => StimText.L(lang,
        "接下来请按顺序做出提示的表情。\n\n"
        + "「请准备」：确认下一个表情\n"
        + "「…并保持」：清楚地做出这个表情并保持\n"
        + "「放松表情」：休息一下",
        "これから、表示される表情を順番に\nつくっていただきます。\n\n"
        + "「準備してください」：次の表情を確認します\n"
        + "「そのまま保ってください」：\n　その表情をはっきりつくって保ちます\n"
        + "「表情を戻して、楽にしてください」：ひと休み",
        "Next, you will make a series of facial expressions.\n\n"
        + "\"Get ready\": see which expression comes next\n"
        + "\"Hold it\": make that expression clearly and hold it\n"
        + "\"Relax your face\": rest");

    public static string StartsIn(string lang, int sec) =>
        StimText.L(lang, $"{sec} 秒后开始", $"まもなく始まります（{sec}）", $"Starting in {sec} s");
}
