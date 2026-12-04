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
        public bool askArousal;       // 自评问激动程度（2026-12-04 起可关）
        public bool allowNeutral;     // 情绪一行有「特になし」（2026-12-04 起可关）
        public int ratingAfter;       // > 0：边看边评，画面出现这么多秒后出评分面板（2026-12-04）
        public int stimMax;           // 每段影像最长秒数（边看边评时说「最長 N 秒」；0 = 不提）
        public bool solo;             // 单人模式（没有实验员在场）：第 4 页换成自己暂停 / 继续 / 结束的说法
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
                if (c.ratingAfter > 0) return RatingDuring(lang, c);
                return StimText.L(lang,
                    "每段影像之后，请回答您的感受。\n"
                    + "・愉快度（不愉快－愉快）：感觉有多愉快\n"
                    + "・情绪激动程度：平静 ⇔ 激动\n"
                    + (c.allowNeutral ? "・最接近的情绪：选一个最接近的\n　（也可以选「中性」）" : "・最接近的情绪：选一个最接近的")
                    + (c.askIntensity ? "\n・强度：这种情绪有多强" : ""),
                    "映像のあと、感じたことを答えてください。\n"
                    + "・不快－快：どのくらい心地よかったか\n"
                    + "・気持ちの高ぶり：落ち着いている ⇔ 興奮している\n"
                    + (c.allowNeutral ? "・最も近い感情：いちばん近いものを 1 つ\n　（「特になし」も選べます）" : "・最も近い感情：いちばん近いものを 1 つ")
                    + (c.askIntensity ? "\n・強さ：その感情がどのくらい強かったか" : ""),
                    "After each video, tell us how you felt.\n"
                    + "• Pleasantness (unpleasant – pleasant):\n   how pleasant it felt\n"
                    + "• Arousal: calm ⇔ worked up\n"
                    + (c.allowNeutral ? "• Closest emotion: pick one\n   (Neutral is fine too)" : "• Closest emotion: pick one")
                    + (c.askIntensity ? "\n• Intensity: how strong that emotion was" : ""));
            case 3:
                if (c.solo)
                    return StimText.L(lang,
                        "如果感到不适，可以随时长按右手手柄上的 B 键，\n实验会暂停。\n要继续时，长按扳机。\n\n想结束时，请在暂停画面或回答面板上\n按「结束实验」。",
                        "気分が悪くなったら、いつでも\n右手コントローラーの B ボタンを長押しすると、\n一時停止します。\n再開するときは、トリガーを長押しします。\n\nやめるときは、一時停止の画面や回答パネルの\n「実験をやめる」を押してください。",
                        "If you feel unwell, at any time press and hold\nthe B button on the right controller to pause.\nTo resume, press and hold the trigger.\n\nTo quit, press \"Quit\" on the pause screen\nor on the answer panel.");
                return StimText.L(lang,
                    "如果感到不适，可以随时\n长按右手手柄上的 B 键，或直接告诉实验员。\n\n想结束时，请在暂停画面或回答面板上按「结束实验」。\n中途停止不会给您带来任何不利。",
                    "気分が悪くなったら、いつでも\n右手コントローラーの B ボタンを長押しするか、\n声をかけてください。\n\nやめたいときは、一時停止の画面や回答パネルの\n「実験をやめる」を押してください。\n途中でやめても、不利益はありません。",
                    "If you feel unwell, at any time\npress and hold the B button on the right controller,\nor just tell the experimenter.\n\nTo quit, press \"Quit\" on the pause screen or the answer panel.\nYou can stop at any time without any penalty.");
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

    // 边看边评（2026-12-04）的「回答のしかた」：面板在画面出现 N 秒后叠上来，看着画面回答，「決定」で次へ
    private static string RatingDuring(string lang, Ctx c)
    {
        int n = c.ratingAfter;
        string maxJa = c.stimMax > 0 ? (c.stimMax % 60 == 0 ? $"{c.stimMax / 60} 分" : $"{c.stimMax} 秒") : "";
        string maxZh = c.stimMax > 0 ? (c.stimMax % 60 == 0 ? $"{c.stimMax / 60} 分钟" : $"{c.stimMax} 秒") : "";
        string maxEn = c.stimMax > 0 ? (c.stimMax % 60 == 0 ? $"{c.stimMax / 60} min" : $"{c.stimMax} s") : "";
        return StimText.L(lang,
            $"影像开始 {n} 秒后，回答面板会出现在画面上。\n请一边看一边回答。\n"
            + "・愉快度（不愉快－愉快）：感觉有多愉快\n"
            + (c.askArousal ? "・情绪激动程度：平静 ⇔ 激动\n" : "")
            + (c.allowNeutral ? "・最接近的情绪：选一个（也可以选「中性」）" : "・最接近的情绪：选一个最接近的")
            + (c.askIntensity ? "\n・强度：这种情绪有多强" : "")
            + "\n\n按「确定」进入下一段" + (maxZh.Length > 0 ? $"（每段最长 {maxZh}）" : "") + "。",
            $"映像が始まって {n} 秒たつと、\n画面に回答パネルが出ます。\n映像を見ながら答えてください。\n"
            + "・不快－快：どのくらい心地よかったか\n"
            + (c.askArousal ? "・気持ちの高ぶり：落ち着いている ⇔ 興奮している\n" : "")
            + (c.allowNeutral ? "・最も近い感情：1 つ（「特になし」も選べます）" : "・最も近い感情：いちばん近いものを 1 つ")
            + (c.askIntensity ? "\n・強さ：その感情がどのくらい強かったか" : "")
            + "\n\n「決定」を押すと次の映像に進みます" + (maxJa.Length > 0 ? $"\n（1 つの映像は最長 {maxJa}）" : "") + "。",
            $"{n} s after a video starts, the answer panel appears.\nAnswer while you keep watching.\n"
            + "• Pleasantness (unpleasant – pleasant)\n"
            + (c.askArousal ? "• Arousal: calm ⇔ worked up\n" : "")
            + (c.allowNeutral ? "• Closest emotion: pick one (Neutral is fine)" : "• Closest emotion: pick the closest one")
            + (c.askIntensity ? "\n• Intensity: how strong that emotion is" : "")
            + "\n\nPress Confirm to go to the next video" + (maxEn.Length > 0 ? $" (max {maxEn} each)" : "") + ".");
    }

    public static string Back(string lang) => StimText.L(lang, "◀ B / X 键：返回", "◀ B / X ボタン：戻る", "◀ B / X: back");
    public static string Next(string lang) => StimText.L(lang, "扣扳机：下一页 ▶", "トリガー：次へ ▶", "Trigger: next ▶");
    public static string Start(string lang) => StimText.L(lang, "扣扳机：开始 ▶", "トリガー：開始 ▶", "Trigger: start ▶");
    public static string Starting(string lang) => StimText.L(lang, "即将开始…", "まもなく始まります…", "Starting soon…");
    public static string Paused(string lang) => StimText.L(lang, "已暂停", "一時停止中", "Paused");

    // ── 单人模式：读完指导语后的佩戴核对（state.solo_gate，后端 _run_solo_gate）──
    public static string GateTitle(string lang) => StimText.L(lang, "开始前确认", "開始前の確認", "Before we start");
    public static string Checking(string lang) => StimText.L(lang, "确认中…", "確認しています…", "Checking…");

    /// <summary>没通过的那一项（key 同开始前检查）该让受试者做什么。</summary>
    public static string GateBody(string lang, string key)
    {
        switch (key)
        {
            case "user_present":
                return StimText.L(lang, "请戴好头显。", "ヘッドセットをしっかり装着してください。",
                                  "Please put the headset on properly.");
            case "ft_src":
                return StimText.L(lang,
                    "面部追踪还没有开始工作。\n请调整头显的位置。\n\n一直这样的话，请在头显的设置里\n打开「面部追踪」。",
                    "フェイストラッキングがまだ動いていません。\nヘッドセットの位置を調整してください。\n\n直らないときは、ヘッドセットの設定で\n「フェイストラッキング」をオンにしてください。",
                    "Face tracking is not working yet.\nPlease adjust the headset.\n\nIf this persists, turn on Face Tracking\nin the headset settings.");
            case "fea_hz":
                return StimText.L(lang, "表情的测量还不稳定。\n请调整头显的位置。",
                                  "表情の計測が安定していません。\nヘッドセットの位置を調整してください。",
                                  "Face tracking is unstable.\nPlease adjust the headset.");
            case "controllers":
                return StimText.L(lang, "请拿起手柄，扣一下扳机。", "コントローラーを手に取り、\nトリガーを引いてください。",
                                  "Pick up a controller and pull the trigger.");
            default:                    // online / clock / app_focus：只能等
                return StimText.L(lang, "正在确认连接…\n请稍候。", "接続を確認しています…\nそのままお待ちください。",
                                  "Checking the connection…\nPlease wait.");
        }
    }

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
