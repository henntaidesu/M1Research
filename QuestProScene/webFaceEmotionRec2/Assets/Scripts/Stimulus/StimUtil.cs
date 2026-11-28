// StimUtil.cs
// 刺激库播放器各部件共用的小工具：网络 POST、JSON 转义、时钟、多语言文案、UI 文本。
// 从 StimulusPlayer 里原样抽出来，行为不变。

using System.Collections;
using System.Collections.Generic;
using System.Text;
using UnityEngine;
using UnityEngine.Networking;
using UnityEngine.UI;

public static class StimNet
{
    private static string Base => BackendConfig.BaseUrl;

    // 可以在后端切换时中止的在途请求（只登记重发安全的：blendshape 批次按 batch_id 去重、状态回报是快照）
    private class Inflight { public UnityWebRequest req; public string baseUrl; }
    private static readonly List<Inflight> _abortable = new List<Inflight>();

    public static long NowMs() => System.DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

    public static string Esc(string s) => (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"")
                                                    .Replace("\n", "\\n").Replace("\r", "\\r");

    /// <summary>
    /// POST JSON 到 BackendConfig.BaseUrl + path。地址在发出时取：切换之后新发的请求走新地址，
    /// 已经发出的不会改道——abortOnFailover 的请求由 AbortInFlight 中止，调用方按失败处理、下一轮重发即可。
    /// 被中止时 done 收到 responseCode 0。
    /// </summary>
    /// <param name="timeoutSec">超时秒数；blendshape 积压补传的大批次要给长一点</param>
    /// <param name="abortOnFailover">后端切换（旧地址失效）时允许被 AbortInFlight 中止。只给重发安全的请求用</param>
    public static IEnumerator Post(string path, string json, System.Action<long, string> done, int timeoutSec = 8,
        bool abortOnFailover = false)
    {
        string baseUrl = Base;
        using (var req = new UnityWebRequest(baseUrl + path, "POST"))
        {
            req.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(json));
            req.downloadHandler = new DownloadHandlerBuffer();
            req.SetRequestHeader("Content-Type", "application/json");
            req.timeout = Mathf.Max(1, timeoutSec);
            Inflight reg = null;
            if (abortOnFailover)
            {
                reg = new Inflight { req = req, baseUrl = baseUrl };
                _abortable.Add(reg);
            }
            try
            {
                yield return req.SendWebRequest();
            }
            finally
            {
                if (reg != null) _abortable.Remove(reg);   // Dispose 之前摘掉，免得之后对已释放的请求调 Abort
            }
            done?.Invoke(req.responseCode, req.downloadHandler?.text ?? req.error);
        }
    }

    /// <summary>
    /// 中止所有发往 baseUrl、登记了 abortOnFailover 的在途 POST，返回中止的个数。
    /// StimulusPlayer 在 failover 切换时调用：不然它们要在失效的旧地址上等满超时（blendshape 批次最长 30 秒）。
    /// </summary>
    public static int AbortInFlight(string baseUrl)
    {
        string b = (baseUrl ?? "").Trim().TrimEnd('/');
        int n = 0;
        for (int i = _abortable.Count - 1; i >= 0; i--)
        {
            var f = _abortable[i];
            if (f.baseUrl != b) continue;
            _abortable.RemoveAt(i);
            try
            {
                if (!f.req.isDone) { f.req.Abort(); n++; }
            }
            catch (System.Exception) { }                  // 协程被 StopCoroutine 掉、请求已释放：忽略
        }
        return n;
    }
}

public static class StimText
{
    // 7 类固定顺序，必须与 config.TRAIN_CLASSES / fea_emotion._EN_ORDER / VREmotionSelectionUI 一致
    public static readonly string[] EmotionKeys = { "angry", "disgust", "fear", "happy", "neutral", "sad", "surprise" };
    public const int NeutralIndex = 4;   // EmotionKeys 里 "neutral" 的下标
    // 自评按钮上的文字（受试者「感到的」情绪；neutral = 没有特别的情绪，不是「平静」——平静混进了低唤醒，唤醒另有量表）
    public static readonly string[] LabelsZh = { "愤怒", "厌恶", "恐惧", "开心", "中性", "悲伤", "惊讶" };
    public static readonly string[] LabelsJa = { "怒り", "嫌悪", "恐怖", "喜び", "特になし", "悲しみ", "驚き" };
    public static readonly string[] LabelsEn = { "Angry", "Disgust", "Fear", "Happy", "Neutral", "Sad", "Surprise" };

    // 表演校准（posed）提示用的表情名：neutral 是「无表情」，不能沿用自评的「特になし」
    public static readonly string[] PosedZh = { "愤怒", "厌恶", "恐惧", "开心", "面无表情", "悲伤", "惊讶" };
    public static readonly string[] PosedJa = { "怒り", "嫌悪", "恐怖", "喜び", "無表情", "悲しみ", "驚き" };
    public static readonly string[] PosedEn = LabelsEn;

    /// <summary>
    /// 自评面板上情绪按钮的显示顺序（EmotionKeys 的下标）：沿情感环形模型从正性高唤醒绕到负性低唤醒，
    /// 「没有特别的情绪」单独放最后。只改显示位置；按钮的 idx 仍是 EmotionKeys 下标，提交的 label7 不变。
    /// </summary>
    public static readonly int[] DisplayOrder = { 3, 6, 2, 0, 1, 5, 4 };   // 喜び 驚き 恐怖 怒り 嫌悪 悲しみ | 特になし

    /// <summary>研究在日本做：只有明确是 zh / en 才用它们，其余（空 / 未知）一律日语。</summary>
    public static string L(string lang, string zh, string ja, string en) => lang == "zh" ? zh : (lang == "en" ? en : ja);

    public static string[] Labels(string lang) => lang == "zh" ? LabelsZh : (lang == "en" ? LabelsEn : LabelsJa);

    public static string[] PosedLabels(string lang) => lang == "zh" ? PosedZh : (lang == "en" ? PosedEn : PosedJa);
}

public static class StimUi
{
    public static Text MakeText(RectTransform parent, string s, int size, Vector2 pos, Vector2 dim, Color color,
        TextAnchor anchor = TextAnchor.MiddleCenter)
    {
        var go = new GameObject("Text");
        go.transform.SetParent(parent, false);
        var r = go.AddComponent<RectTransform>();
        r.anchoredPosition = pos; r.sizeDelta = dim;
        var t = go.AddComponent<Text>();
        t.text = s; t.font = VREmotionSelectionUI.ResolveFont(); t.fontSize = size;
        t.alignment = anchor; t.color = color; t.horizontalOverflow = HorizontalWrapMode.Wrap;
        t.raycastTarget = false;
        return t;
    }

    private static Shader _unlit;

    /// <summary>
    /// 不受光照的纯色 / 贴图材质。优先用 Resources/M1Unlit.shader（写深度，一定被打包）；
    /// 找不到时退回 Sprites/Default（GraphicsSettings 的 Always Included 里有它）。
    /// 不用 Shader.Find("Unlit/Texture")：没被任何材质引用时打包会被裁掉，头显上返回 null。
    /// </summary>
    public static Material UnlitMaterial(Color color, Texture tex = null)
    {
        if (_unlit == null) _unlit = Resources.Load<Shader>("M1Unlit");
        var sh = _unlit != null ? _unlit : (Shader.Find("Sprites/Default") ?? Shader.Find("UI/Default"));
        var m = new Material(sh);
        m.color = color;
        if (tex != null) m.mainTexture = tex;
        return m;
    }
}
