// HeadsetViewStreamer.cs
// 把头显「用户视角」推给网页（2026-11-26 起经 USB，不需要 Wi-Fi）：
//   镜像中央眼相机按需渲一帧到 RenderTexture → GPU 异步读回 → 后台线程编码 JPEG → POST <BaseUrl>/m1view/frame。
//   BaseUrl = http://127.0.0.1:9500 = 插着头显的那台电脑上的网页（Vite，经 adb reverse）。
//   网页插件（CoreCode/frontend/vite-m1web.js）把最新一帧**直接**推给这台电脑上的浏览器（GET /m1view/stream，MJPEG），
//   不经后端、不经服务器；中继模式（start_relay.bat）下再把帧限速转发一份到服务器网页的 /m1view/frame，
//   服务器网页上看的人也能看到。
//
// 为什么不再用 WebRTC：WebRTC 走 UDP 点对点，过不了 adb reverse 的 TCP 隧道，头显没有 Wi-Fi 时连不上浏览器。
// （更早「每帧 JPEG POST 到后端、网页再从后端轮询」被弃用，是因为整条路都在外网上；现在 JPEG 只走 USB 到本机网页，
//   经外网的只有中继转发的那一份，而且限速，见 vite-m1web.js。）
//
// 有人看才渲染 / 编码（不看时镜像相机关着，不占 GPU）：
//   没在推流时每秒 GET /m1view/want → {"want":bool,"fps":n}（这台电脑上有浏览器开着视角；中继模式下服务器网页有人看也算）；
//   推流时每帧 POST 的响应里同样带 want / fps，want=false 就停。网页旧（没有 /m1view）时 want 读不出，当作没人看。
// 每帧：镜像相机只开一帧（enabled=true → 本帧渲完 → false）→ AsyncGPUReadback（不支持时退回 ReadPixels）读回 RGBA32 →
//   后台线程 ImageConversion.EncodeArrayToJPG → 主线程 POST。同一时间最多一个在途，网页慢了自动降帧。
//   请求头：Content-Type image/jpeg、X-M1-Seq（帧序号）、X-M1-Ts（头显 Unix 毫秒）、X-M1-Size（宽x高）。
// 方向：RenderTexture 读回的数据与 Texture2D 同一行序，EncodeArrayToJPG 按 Texture2D 的约定编码，不用翻转；
//   真机上若上下颠倒，勾上 flipVertical（后台线程里逐行翻转后再编码）。
//
// 用法：挂到场景任意物体（cameraRig 留空自动查找 OVRCameraRig）。
//   addressSource 指向场景里的 VREmotionSelectionUI 时，用它序列化的 backendBaseUrl 字段（通常留空）；
//   两处都留空就走 BackendConfig.BaseUrl（真机上场景字段一律忽略，见 BackendConfig.Resolve）。
// 旧版的 width / height / streamFps / maxBitrateKbps 字段已去掉（场景里残留的值 Unity 会忽略）。

using System.Collections;
using System.Threading.Tasks;
using UnityEngine;
using UnityEngine.Experimental.Rendering;
using UnityEngine.Networking;
using UnityEngine.Rendering;

public class HeadsetViewStreamer : MonoBehaviour
{
    [Header("引用（留空自动查找）")]
    public OVRCameraRig cameraRig;
    [Tooltip("指向场景里的 VREmotionSelectionUI，读它序列化的 backendBaseUrl 字段；两处都留空则用 BackendConfig.BaseUrl")]
    public VREmotionSelectionUI addressSource;

    [Header("网页（经 USB 的电脑网页）")]
    [Tooltip("留空＝用 BackendConfig.BaseUrl（http://127.0.0.1:9500）")]
    public string backendBaseUrl = "";

    [Header("画面")]
    [Tooltip("JPEG 宽度；高度按头显单眼宽高比自动算（XR 未就绪时按 4:3）")]
    public int frameWidth = 640;
    [Tooltip("帧率上限；网页回的 fps 更小时取网页的")]
    public float frameFps = 6f;
    [Range(30, 95)] public int jpegQuality = 70;
    [Tooltip("真机上画面上下颠倒时勾上")]
    public bool flipVertical = false;

    private const float IdlePollSeconds = 1f;
    private const int PostTimeoutSec = 5;

    private Camera _mirrorCam;
    private RenderTexture _rt;
    private Texture2D _cpuTex;                           // 不支持 AsyncGPUReadback 时 ReadPixels 用
    private int _w, _h;
    private bool _want;
    private float _webFps;                               // 网页回的帧率上限（0 = 没说）
    private long _seq;
    private float _lastWarnAt = -100f;

    private void Start()
    {
        if (cameraRig == null) cameraRig = FindObjectOfType<OVRCameraRig>();
        if (addressSource == null) addressSource = FindObjectOfType<VREmotionSelectionUI>();
        if (cameraRig == null || cameraRig.centerEyeAnchor == null)
        {
            Debug.LogError("[ViewStreamer] 缺 OVRCameraRig.centerEyeAnchor，视角回传未启动");
            enabled = false;
            return;
        }
        var eyeCam = cameraRig.centerEyeAnchor.GetComponent<Camera>();
        if (eyeCam == null)
        {
            Debug.LogError("[ViewStreamer] centerEyeAnchor 上没有 Camera，视角回传未启动");
            enabled = false;
            return;
        }

        // 按单眼宽高比算高度，画面不变形
        _w = Mathf.Clamp(frameWidth, 64, 1920) & ~1;
        int ew = UnityEngine.XR.XRSettings.eyeTextureWidth, eh = UnityEngine.XR.XRSettings.eyeTextureHeight;
        _h = ew > 0 && eh > 0 ? Mathf.RoundToInt(_w * (float)eh / ew) : _w * 3 / 4;
        _h = Mathf.Max(2, _h & ~1);

        // sRGB 读写：线性色彩空间下读回的字节已经是 gamma 编码的，直接编 JPEG 颜色正确
        _rt = new RenderTexture(_w, _h, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
        _rt.Create();

        var go = new GameObject("HeadsetMirrorCam");
        go.transform.SetParent(cameraRig.centerEyeAnchor, false);
        _mirrorCam = go.AddComponent<Camera>();
        _mirrorCam.CopyFrom(eyeCam);                             // 与眼相机同 fov/清屏/剔除，画面一致
        _mirrorCam.stereoTargetEye = StereoTargetEyeMask.None;   // 单目渲染到 RT
        _mirrorCam.targetTexture = _rt;
        _mirrorCam.depth = eyeCam.depth - 1;                     // 在眼相机之前渲，进正常渲染阶段
        _mirrorCam.enabled = false;                              // 只在取帧的那一帧打开

        StartCoroutine(Loop());
        Debug.Log($"[ViewStreamer] 视角回传就绪 {_w}x{_h} JPEG q{jpegQuality} ≤{frameFps} fps → {BaseUrl()}/m1view/frame"
                  + (SystemInfo.supportsAsyncGPUReadback ? "" : "（不支持 AsyncGPUReadback，用 ReadPixels）"));
    }

    private string BaseUrl()
    {
        string b = (addressSource != null && !string.IsNullOrEmpty(addressSource.backendBaseUrl))
            ? addressSource.backendBaseUrl : backendBaseUrl;
        return BackendConfig.Resolve(b);
    }

    private IEnumerator Loop()
    {
        var idle = new WaitForSecondsRealtime(IdlePollSeconds);
        var eof = new WaitForEndOfFrame();
        while (true)
        {
            if (!_want)
            {
                yield return idle;
                yield return PollWant();
                continue;
            }
            float t0 = Time.realtimeSinceStartup;

            // 1. 镜像相机只渲这一帧
            _mirrorCam.enabled = true;
            yield return eof;
            _mirrorCam.enabled = false;

            // 2. 读回
            byte[] raw = null;
            if (SystemInfo.supportsAsyncGPUReadback)
            {
                var rb = AsyncGPUReadback.Request(_rt, 0, TextureFormat.RGBA32);
                while (!rb.done) yield return null;
                if (!rb.hasError) raw = rb.GetData<byte>().ToArray();
                else Warn("GPU 读回失败");
            }
            else
            {
                if (_cpuTex == null) _cpuTex = new Texture2D(_w, _h, TextureFormat.RGBA32, false);
                var prev = RenderTexture.active;
                RenderTexture.active = _rt;
                _cpuTex.ReadPixels(new Rect(0, 0, _w, _h), 0, 0, false);
                RenderTexture.active = prev;
                raw = _cpuTex.GetRawTextureData();
            }
            if (raw == null) { _want = false; continue; }

            // 3. 后台线程编码
            int w = _w, h = _h, q = jpegQuality;
            bool flip = flipVertical;
            var task = Task.Run(() => Encode(raw, w, h, q, flip));
            while (!task.IsCompleted) yield return null;
            if (task.IsFaulted || task.Result == null)
            {
                Warn("JPEG 编码失败：" + (task.Exception?.GetBaseException().Message ?? "null"));
                _want = false;
                continue;
            }

            // 4. 发给网页（响应里带 want / fps）
            yield return PostFrame(task.Result);

            // 5. 控制帧率
            float fps = _webFps > 0f ? Mathf.Min(frameFps, _webFps) : frameFps;
            float wait = 1f / Mathf.Max(0.5f, fps) - (Time.realtimeSinceStartup - t0);
            if (wait > 0f) yield return new WaitForSecondsRealtime(wait);
        }
    }

    private static byte[] Encode(byte[] raw, int w, int h, int quality, bool flip)
    {
        if (flip)
        {
            int row = w * 4;
            var tmp = new byte[row];
            for (int y = 0; y < h / 2; y++)
            {
                int a = y * row, b = (h - 1 - y) * row;
                System.Buffer.BlockCopy(raw, a, tmp, 0, row);
                System.Buffer.BlockCopy(raw, b, raw, a, row);
                System.Buffer.BlockCopy(tmp, 0, raw, b, row);
            }
        }
        return ImageConversion.EncodeArrayToJPG(raw, GraphicsFormat.R8G8B8A8_UNorm, (uint)w, (uint)h, 0, quality);
    }

    private IEnumerator PollWant()
    {
        using (var req = UnityWebRequest.Get(BaseUrl() + "/m1view/want"))
        {
            req.timeout = 3;
            yield return req.SendWebRequest();
            if (req.result == UnityWebRequest.Result.Success) ApplyWant(req.downloadHandler.text);
            else _want = false;
        }
        if (_want) Debug.Log($"[ViewStreamer] 网页有人在看，开始推流（≤{(_webFps > 0f ? Mathf.Min(frameFps, _webFps) : frameFps):0.#} fps）");
    }

    private IEnumerator PostFrame(byte[] jpg)
    {
        using (var req = new UnityWebRequest(BaseUrl() + "/m1view/frame", "POST"))
        {
            req.uploadHandler = new UploadHandlerRaw(jpg) { contentType = "image/jpeg" };
            req.downloadHandler = new DownloadHandlerBuffer();
            req.timeout = PostTimeoutSec;
            req.SetRequestHeader("X-M1-Seq", (++_seq).ToString());
            req.SetRequestHeader("X-M1-Ts", StimNet.NowMs().ToString());
            req.SetRequestHeader("X-M1-Size", _w + "x" + _h);
            yield return req.SendWebRequest();
            if (req.result == UnityWebRequest.Result.Success)
            {
                bool was = _want;
                ApplyWant(req.downloadHandler.text);
                if (was && !_want) Debug.Log("[ViewStreamer] 网页没人看了，停止推流");
            }
            else
            {
                Warn($"发送画面失败：{req.error}（HTTP {req.responseCode}）");
                _want = false;                           // 回到每秒问一次 want
            }
        }
    }

    private void ApplyWant(string json)
    {
        WantDto w = null;
        string t = (json ?? "").Trim();
        if (t.StartsWith("{"))
        {
            try { w = JsonUtility.FromJson<WantDto>(t); }
            catch { w = null; }
        }
        _want = w != null && w.want;
        _webFps = w != null ? w.fps : 0f;
    }

    private void Warn(string msg)
    {
        if (Time.realtimeSinceStartup - _lastWarnAt < 30f) return;  // 网页没开 / 旧网页时别刷屏
        _lastWarnAt = Time.realtimeSinceStartup;
        Debug.LogWarning("[ViewStreamer] " + msg);
    }

    private void OnDestroy()
    {
        if (_mirrorCam != null) { _mirrorCam.enabled = false; _mirrorCam.targetTexture = null; }
        if (_rt != null) { _rt.Release(); _rt = null; }
        if (_cpuTex != null) { Destroy(_cpuTex); _cpuTex = null; }
    }

    [System.Serializable] private class WantDto { public bool want; public float fps; }
}
