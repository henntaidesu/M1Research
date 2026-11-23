// StimulusPlayer.cs
// 刺激库播放器：照后端 /api/stimlib/playback 的状态在头显里呈现刺激（后端 use_stimlib/playback.py）。
// 跨组件约定见 Docs/采集链路真机化_接口约定_2026-11-22.md §1（字段名、行下标、状态字段都以它为准）。
//
// **不需要挂到任何 GameObject**：用 [RuntimeInitializeOnLoadMethod] 自动实例化。
// 空闲（mode=idle）时不碰天空盒，只在正前方显示一张小状态卡（等待实验开始 + 后端 / FEA / 权限状态）；
// 网页一开始播放就接管天空盒并隐藏状态卡，停止后还原。
//
// 启动时（AppMode.CollectionOnly = true，默认）：
//   - 禁用场景里的 VREmotionSelectionUI / QuestProFaceCapture（连同激光、面板、/api/fea 单帧推流、A 键写 JSON），
//     VRStimulusControlPanel 不再自动实例化；HeadsetViewStreamer 保留；
//   - OVRPermissionsRequester.Request(FaceTracking, EyeTracking)，授权后重新启用 OVRFaceExpressions / OVREyeGaze
//     （它们在没权限时会把自己 disable 掉）；运行中用 adb pm grant 授权的，每秒检查一次也会补上；
//   - 追踪原点设为 FloorLevel（场景刺激的地面在真实地面上）；显示刷新率能设 90 Hz 就设 90。
//
// 本脚本只管：轮询后端、对时、FEA 采集上传、状态回报、阶段分发、注视 / 表演 / 休息 / 结束提示、
// 灰屏亮度匹配和全景朝向。具体刺激怎么呈现交给 Assets/Scripts/Stimulus/ 下的呈现器（契约 v2）：
//   skybox_image  SkyboxImagePresenter   全景图贴天空盒
//   skybox_video  SkyboxVideoPresenter   全景视频经 RenderTexture 贴天空盒（stim.audio 时带声音）
//   mimicry       MimicryClipPresenter   中性灰背景 + 正前方 2 m 一块平面屏幕放模仿片段
//   scene         ScenePrefabPresenter   APK 内置 3D 场景（StimulusSceneRegistry），按 events[] 触发
// 旧格式刺激（没有 kind）按 media 推成 skybox_image / skybox_video，行为与以前相同；
// 不认识的 kind 直接报错（status.error），5 秒后重试仍会报同样的错。
//
// 阶段（后端决定，这里只照做）：
//   fixation / recovery   灰色全景 + 中央注视点；fixation 时若 upcoming 是 scene / skybox_video 就提前准备
//                         （scene 实例化不激活；视频下载 + VideoPlayer.Prepare 不播放），upcoming 变了就丢掉重来
//   stimulus              交给呈现器。加载期间保持注视点「+」（与图片线一致）；要现下载的立刻、
//                         否则超过 1.5 秒才换成「加载中…」。视频的注视点留到第一帧真正出来再收
//   rating                灰色全景 + 自评面板（RatingPanel；stimulus.rating = full SAM / quick 网格 / none 不显示）
//                         提交成功后，在阶段变化之前忽略同一刺激（同 run.index）的 rating 阶段（C5：迟到的旧轮询
//                         回包会让面板闪回）
//   posed / posed_relax   表演校准：提示「请做出 X 的表情并保持」/「放松」
//   break                 休息提示 + 倒计时（phase_duration_s − phase_elapsed_s，两次轮询之间按本机时间往下数），
//                         最后 10 秒提示戴好头显、注视前方；休息中被暂停（休息结束时的在线检查没过）提示等实验员
//   done                  灰色全景 + 结束语
// 正式实验（mode=sequence）被暂停时，正前方偏上显示一行小字「已暂停，请稍候」（不遮刺激画面、不挡自评面板）。
//
// 亮度匹配：注视 / 自评 / 恢复的灰屏亮度 = 即将呈现（或刚呈现）刺激的平均亮度，避免刺激出现时的
// 明暗突变引起眨眼、眯眼（Eyes_Closed / Lid_Tightener 会把它当成表情记下来）。
//   图片：本地缓存的图片解码后算（按 id@sha 缓存，原地重新生成后不会沿用旧值）；还没缓存时用后端给的 luma；
//   视频：后端给的 luma（该对 still.jpg = 处理后视频第 0 帧，约定 §3）；没给时退回 grayLevel；
//   场景 / 模仿：grayLevel。
// 朝向：刺激呈现时把全景正中（或场景 / 屏幕的正前方）转到受试者当前的头部朝向，保证主要内容在正前方。
//
// 缓存：AssetCache（persistentDataPath/stimcache/<id>_<sha>.<ext>），按后端 prefetch 列表空闲时预下载；
// 当前要呈现的刺激优先（会中止别的刺激的预缓存）；预缓存失败的按 10 / 30 / 60 秒退避，先下后面的。
// 每秒回报一次 POST /api/stimlib/playback/status（字段见 ReportOnce / 约定 §1.5）。后端要等到这里回报
// playing/shown 才开始给刺激阶段计时；onset_headset_ms 是受试者第一次看到刺激那一帧的头显时间，
// 后端用 clock_offset_ms 换算成服务器时钟作为 onset（比「收到回报的时刻」少掉一段网络延迟）。
//   cached_ids / cached_keys：每次现算，只列 prefetch ∪ {stimulus, upcoming} 里**当前 sha 的文件确实在磁盘上**的
//     （cached_keys 为 "<id>@<sha>"）；dl_id / dl_progress：正在下载的刺激与进度（-1 = 无 / 未知）；
//     prefetch_error：最近一次预缓存失败 "download <id>: <原因>"，该 id 之后下载成功即清空。
//   app_focus = !app_paused && Application.isFocused && OVRPlugin.hasInputFocus（编辑器恒为 true）；
//     focus_lost_ms = 最近一次失焦的头显时间（聚焦时 null）；app_paused 只在 OnApplicationPause(true) 时尽力补发的
//     那一次回报里为 true。受试者按 Meta 键打开系统菜单时 App 仍在跑（focusaware）但面部追踪停了，
//     后端据 app_focus 自动暂停（app_unfocused），而不是 4 秒后笼统地报 fea_stalled。
//   app_focus / app_paused / user_present 一变就立刻补发一次回报（每 0.2 秒最多一次；OVRManager 的
//     InputFocusLost/Acquired、HMDMounted/Unmounted 事件也会触发；没有 OVRManager 实例时靠 Update 轮询）。
// 打点事件（场景惊吓、片段播完、视频卡顿 / 循环 / 出错）由 EventReporter 每 0.5 秒批量 POST /api/stimlib/events。
//
// FEA（约定 §1.4）：**每帧**（Update）采一行，ValidExpressions 为 false 的帧不记。每行是 84 个元素的 JSON 数组：
//   0 headset_ms | 1..70 f0..f69 | 71 conf_lower | 72 conf_upper | 73 ft_src（1 视觉 / 2 音频 / 0 未知）
//   74 eye_valid（EyeFollowingBlendshapesValid）| 75 gaze_l_yaw | 76 gaze_l_pitch | 77 gaze_r_yaw | 78 gaze_r_pitch
//   79 gaze_conf（两眼置信度较小值）| 80 head_yaw | 81 head_pitch | 82 head_roll | 83 sdk_ms（面部追踪帧时间戳）
// 角度单位为度、范围 −180..180，沿用 Unity 欧拉角约定：yaw 向右为正，pitch **向下为正**（Unity 的 x 轴转角），
// roll 为 z 轴转角。头部 = centerEyeAnchor 在追踪空间中的 localRotation；注视 = 眼球方向相对头部的 yaw/pitch。
// 注视无效（没授权 / 没校准 / 闭眼）时该眼为 null，置信度两眼都无效时为 null；sdk_ms 取不到时为 null。
// 批量 POST /api/stimlib/fea：{"batch_id":"<instance_id>:<seq>","offset_ms":..,"rate_hz":..,"display_hz":..,"rows":[..]}
//   - rate_hz 是本批实测值 = 行数 ÷（末行 headset_ms − 首行 headset_ms）× 1000；
//   - 时钟偏移未知时不上传，数据留在积压队列；积压上限 120 秒（按 90 Hz 计 10800 行），超出丢最旧的并累加 dropped；
//   - 上传失败原样重试（同一个 batch_id），后端按 batch_id 去重；
//   - 超时 = 8 秒 + 每 100 行 1 秒（封顶 30 秒）；后端 failover 切换时在途批次直接中止，下一秒走新地址重发。
// 后端切换（BackendConfig failover）：旧地址上的在途 FEA 批次、状态回报、刺激下载会被中止并改走新地址；
// 应用从暂停 / 失焦恢复时重开 failover 计时（OnApplicationPause / OnApplicationFocus → BackendConfig.NotifyResumed）。
// 暂停（OnApplicationPause(true)，摘下头显休眠等）时当场尽力发一次 app_paused = true 的状态回报。
// 时钟：每次轮询记往返时间，服务器在响应里带 server_ms；取最近 20 次中往返最短那次估计
// 偏移 = server_ms − (发出+收到)/2，随 FEA 一起上传，后端据此把每帧换算到服务器时钟，
// 与刺激事件对齐（头显系统时钟与服务器不同步，直接比会差几百毫秒到几秒）。

using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;
using UnityEngine.Networking;
using UnityEngine.UI;

public class StimulusPlayer : MonoBehaviour
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Bootstrap()
    {
        var go = new GameObject("~StimulusPlayer");
        go.AddComponent<StimulusPlayer>();
        DontDestroyOnLoad(go);
    }

    /// <summary>每次启动生成的实例 ID（GUID 前 8 位），用于 batch_id 和状态回报的 instance_id。</summary>
    public static readonly string InstanceId = System.Guid.NewGuid().ToString("N").Substring(0, 8);

    [Tooltip("轮询后端播放状态的间隔（秒）")]
    public float pollSeconds = 0.3f;
    [Tooltip("灰屏亮度（0–1）。注视与恢复阶段的背景")]
    public float grayLevel = 0.5f;
    [Tooltip("视频是否一律输出声音（否则只在 stimulus.audio = true 时出声）")]
    public bool videoAudio = false;
    public float panelDistance = 2.0f;
    public float panelWidth = 2.2f;

    private string Base => BackendConfig.BaseUrl;
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

    // ── 后端状态（JsonUtility：null 的嵌套对象会变成字段全空的实例，用 id 判空）──
    [System.Serializable] private class SeekInfo { public float pos_s; public int ver; }
    [System.Serializable] private class RunInfo { public string run_id; public int index; public int total; }
    [System.Serializable] private class Cue { public string emotion; public int rep; public int i; public int n; }
    [System.Serializable] private class RatingOpts { public bool require_label7; public bool ask_intensity; }
    [System.Serializable]
    private class PbState
    {
        public int version; public string mode; public string phase; public StimSpec stimulus; public bool paused;
        public SeekInfo seek; public bool waiting_headset; public string lang; public StimSpec[] prefetch; public RunInfo run;
        public long server_ms; public Cue cue; public RatingOpts rating_opts; public StimSpec upcoming;
        public float phase_duration_s;    // 本阶段设定时长（秒）；null / 0 = 无固定时长
        public float phase_elapsed_s;     // 本阶段已进行（秒，不含暂停）
    }

    // ── FEA 采集 ──
    private struct FeaRow { public long ms; public string json; }
    private class FeaBatch { public string id; public int count; public string json; }

    private const int FeaBacklogMax = 10800;          // 120 秒 × 90 Hz：上传失败 / 时钟未知时最多积压这么多行
    private const int FeaBatchMax = 1200;             // 一批最多这么多行（积压补传时每批约 13 秒）
    private const int FeaPostTimeoutMaxSec = 30;      // FEA 上传超时：8 秒 + 每 100 行 1 秒，封顶 30 秒

    /// <summary>FEA 批次上传超时（秒）：平时约 90 行的批次 9 秒，积压补传的 1200 行批次 20 秒。</summary>
    public static int FeaTimeoutFor(int rows) => Mathf.Min(FeaPostTimeoutMaxSec, 8 + (Mathf.Max(0, rows) + 99) / 100);
    private const float FeaRateWindow = 5f;           // fea_hz：最近 5 秒的实测采样率

    private OVRFaceExpressions _face;
    private OVRPlugin.FaceState _faceState;           // 自己再读一次 FaceState：要它的 Time（sdk_ms），70 维 / 置信度 / 来源同帧取
    private OVRPlugin.EyeGazesState _gazeState;
    private OVREyeGaze _gazeL, _gazeR;
    private readonly StringBuilder _rowSb = new StringBuilder(1024);
    private float _feaLastValidAt = -10f;
    private int _lastFtSrc;                           // 最近一帧的 ft_src（1 视觉 / 2 音频 / 0 未知）
    private readonly Queue<FeaRow> _feaQueue = new Queue<FeaRow>();
    private readonly Queue<float> _feaTimes = new Queue<float>();
    private FeaBatch _feaInflight;                    // 已组好、还没确认成功的批次（失败原样重试）
    private bool _feaSending;
    private int _feaSeq;
    private long _feaDropped;
    private float _feaDropLogAt = -100f;

    // ── 对时 ──
    private readonly Queue<long[]> _sync = new Queue<long[]>();   // [rtt, offset]
    private long _clockOffset;
    private bool _clockKnown;

    // ── 权限 / 追踪 ──
    private volatile bool _faceGrantPending, _eyeGrantPending;   // 授权回调只置标志，Update 里在主线程处理
    private float _faceRetryAt, _eyeRetryAt;
    private bool _originSet;
    private bool _displayLogged;

    // ── 连接 ──
    private float _lastPollOkAt = -1f;
    private string _lastPollError = "";
    private string _phaseSeen = "";
    private int _versionSeen = -1;
    private float _stAt = -1f;                        // 收到当前 _st 时的 realtimeSinceStartup（休息倒计时在两次轮询之间往下数）

    // ── App 焦点 / 暂停 / 佩戴（约定 §1.5 app_focus / focus_lost_ms / app_paused）──
    private bool _appPaused;                          // OnApplicationPause(true) 到 (false) 之间
    private long _focusLostMs;                        // 最近一次失焦的头显时间；0 = 聚焦中
    private bool _lastFocus = true;
    private bool _lastUserPresent = true;
    private bool _reportReq;                          // 状态变了，等下一个 0.2 秒窗口补发一次回报
    private float _lastImmediateAt = -10f;
    private const float ImmediateReportGap = 0.2f;

    private static long NowMs() => StimNet.NowMs();

    private OVRCameraRig _rig;
    private Camera _eyeCamera;
    private float _nextRigSearch;
    private Material _skyboxMat;
    private Material _origSkybox;
    private bool _active;

    private Texture2D _gray;
    private float _grayNow = -1f;
    private float _lastLuma = -1f;                    // 最近一次呈现的图片平均亮度（-1 = 视频 / 场景）
    private readonly Dictionary<string, float> _luma = new Dictionary<string, float>();

    private PbState _st;
    private string _lang = "zh";
    private string _curId = "";          // 正在呈现（或正在加载）的刺激
    private string _curKind = "";
    private string _hsState = "";        // 回报给后端的状态
    private string _hsError = "";
    private int _seekVer = -1;
    private bool _loading;
    private int _loadSeq;
    private float _errorAt;

    // ── 自评去重（C5）──
    private string _ratingKey = "";      // 当前 rating 面板对应的 stimulus_id#run.index
    private string _ratedKey = "";       // 已提交成功的 key；阶段一变就清空

    // ── 呈现器 ──
    private AssetCache _cache;
    private EventReporter _events;
    private IStimulusPresenter _cur;     // 当前刺激的呈现器
    private StimContext _curCtx;
    private bool _curBegun;
    private long _onsetMs;               // 当前刺激的 onset（头显时钟），0 = 还没有
    private float _onsetAt = -1f;        // 同一时刻的 realtimeSinceStartup
    private bool _completeSent;

    // 注视阶段按 upcoming 提前准备的 scene / skybox_video（Prepare 在跑或已跑完，还没 Begin）
    private class PrepJob { public string id, key; public IStimulusPresenter p; public StimContext ctx; public bool done; }
    private PrepJob _preJob;

    // ── UI ──
    private GameObject _fixRoot;
    private Text _fixText;
    private RatingPanel _rating;
    private GameObject _idleRoot;
    private Text _idleTitle, _idleBody;
    private float _idleNextRefresh;
    private GameObject _pauseRoot;       // 正式实验被暂停时的小字提示
    private Text _pauseText;
    private float _breakNextRefresh;

    private void Awake()
    {
        // AfterSceneLoad 时场景物体的 Awake 已经跑过、Start 还没跑：现在禁用，它们的 Start 就不会建面板 / 激光 / 推流
        if (AppMode.CollectionOnly) SuspendLegacy();
        BackendConfig.Changed += OnBackendChanged;
        OVRPermissionsRequester.PermissionGranted += OnPermissionGranted;
        // 焦点 / 佩戴变化：只置标志，Update 里按 0.2 秒间隔补发回报（Update 也会轮询，没有 OVRManager 实例时同样生效）
        OVRManager.InputFocusLost += OnXrStateChanged;
        OVRManager.InputFocusAcquired += OnXrStateChanged;
        OVRManager.HMDMounted += OnXrStateChanged;
        OVRManager.HMDUnmounted += OnXrStateChanged;
    }

    private void OnXrStateChanged() => _reportReq = true;

    private void SuspendLegacy()
    {
        foreach (var ui in FindObjectsByType<VREmotionSelectionUI>(FindObjectsInactive.Include, FindObjectsSortMode.None))
            ui.SuspendForCollection();
        foreach (var fc in FindObjectsByType<QuestProFaceCapture>(FindObjectsInactive.Include, FindObjectsSortMode.None))
            fc.SuspendForCollection();
    }

    private void Start()
    {
        _cache = new AssetCache(Path.Combine(Application.persistentDataPath, "stimcache"));
        _cache.OnError = (id, e) => { if (id == _curId) _hsError = e; };   // 注视阶段提前准备的失败不写进 status.error
        _cache.InUse = CacheFileInUse;
        _events = new EventReporter();
        _lastUserPresent = UserPresent;
        _gray = new Texture2D(4, 2, TextureFormat.RGB24, false);
        SetGrayLevel(grayLevel);

        Debug.Log($"[StimPlayer] 启动 app_version={Application.version} instance_id={InstanceId} "
                  + $"backend={BackendConfig.BaseUrl} transport={BackendConfig.Transport}");
        RequestPermissions();
        FindFace();
        EnsureEyeGaze();
        ApplyTrackingOrigin();
        ApplyDisplayFrequency();

        StartCoroutine(PollLoop());
        StartCoroutine(ReportLoop());
        StartCoroutine(_cache.PrefetchLoop(() => _st?.prefetch));
        StartCoroutine(FeaUploadLoop());
        StartCoroutine(_events.Loop(() => _clockKnown ? _clockOffset : (long?)null));
        StartCoroutine(BackendConfig.ProbeLoop());
        StartCoroutine(HousekeepingLoop());
    }

    // ── 权限 / 追踪设置 ──────────────────────────────────────────────
    private void RequestPermissions()
    {
        OVRPermissionsRequester.Request(new[]
        {
            OVRPermissionsRequester.Permission.FaceTracking,
            OVRPermissionsRequester.Permission.EyeTracking,
        });
        Debug.Log($"[StimPlayer] 请求权限：面部追踪 {(FacePerm ? "已授予" : "未授予")}，眼动追踪 {(EyePerm ? "已授予" : "未授予")}");
    }

    private static bool FacePerm => OVRPermissionsRequester.IsPermissionGranted(OVRPermissionsRequester.Permission.FaceTracking);
    private static bool EyePerm => OVRPermissionsRequester.IsPermissionGranted(OVRPermissionsRequester.Permission.EyeTracking);

    // 可能不在主线程上回调：只置标志
    private void OnPermissionGranted(string permissionId)
    {
        if (permissionId == OVRPermissionsRequester.FaceTrackingPermission) _faceGrantPending = true;
        else if (permissionId == OVRPermissionsRequester.EyeTrackingPermission) _eyeGrantPending = true;
    }

    private void HandlePermissionGrants()
    {
        if (_faceGrantPending)
        {
            _faceGrantPending = false;
            Debug.Log("[StimPlayer] 面部追踪权限已授予，重新启用 OVRFaceExpressions");
            Restart(FindFace());
            _faceRetryAt = Time.realtimeSinceStartup + 5f;
        }
        if (_eyeGrantPending)
        {
            _eyeGrantPending = false;
            Debug.Log("[StimPlayer] 眼动追踪权限已授予，重新启用 OVREyeGaze");
            Restart(_gazeL);
            Restart(_gazeR);
            _eyeRetryAt = Time.realtimeSinceStartup + 5f;
        }
    }

    // 先 disable 再 enable：OnEnable 里会重新 StartFaceTracking2 / StartEyeTracking
    private static void Restart(Behaviour b)
    {
        if (b == null) return;
        b.enabled = false;
        b.enabled = true;
    }

    // 运行中用 adb pm grant 授权时不会有回调：每秒看一眼，权限在但组件被它自己关掉了就再启用（5 秒一次，免得刷屏）
    private void EnsureTrackersEnabled()
    {
        // 编辑器里权限恒为「已授予」，组件关掉多半是没连头显，重试只会刷警告
        if (Application.isEditor) return;
        float now = Time.realtimeSinceStartup;
        var face = FindFace();
        if (face != null && !face.enabled && FacePerm && now >= _faceRetryAt)
        {
            _faceRetryAt = now + 5f;
            face.enabled = true;
            Debug.Log("[StimPlayer] 面部追踪权限在但 OVRFaceExpressions 未启用：重新启用" + (face.enabled ? "成功" : "失败"));
        }
        if (EyePerm && now >= _eyeRetryAt && ((_gazeL != null && !_gazeL.enabled) || (_gazeR != null && !_gazeR.enabled)))
        {
            _eyeRetryAt = now + 5f;
            if (_gazeL != null && !_gazeL.enabled) _gazeL.enabled = true;
            if (_gazeR != null && !_gazeR.enabled) _gazeR.enabled = true;
        }
    }

    private OVRFaceExpressions FindFace()
    {
        if (_face != null) return _face;
        _face = FindFirstObjectByType<OVRFaceExpressions>(FindObjectsInactive.Exclude);
        if (_face == null) _face = gameObject.AddComponent<OVRFaceExpressions>();   // 场景里没挂就自己挂一个
        return _face;
    }

    // 场景里已有左右眼的 OVREyeGaze 就用它们；没有就在本物体下各加一个（不改任何 Transform，只负责启停眼动追踪）
    private void EnsureEyeGaze()
    {
        foreach (var g in FindObjectsByType<OVREyeGaze>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
        {
            if (g.Eye == OVREyeGaze.EyeId.Left && _gazeL == null) _gazeL = g;
            else if (g.Eye == OVREyeGaze.EyeId.Right && _gazeR == null) _gazeR = g;
        }
        if (_gazeL == null) _gazeL = MakeGaze("EyeGazeL", OVREyeGaze.EyeId.Left);
        if (_gazeR == null) _gazeR = MakeGaze("EyeGazeR", OVREyeGaze.EyeId.Right);
    }

    private OVREyeGaze MakeGaze(string name, OVREyeGaze.EyeId eye)
    {
        var go = new GameObject(name);
        go.transform.SetParent(transform, false);
        var g = go.AddComponent<OVREyeGaze>();
        g.Eye = eye;
        g.ApplyPosition = false;
        g.ApplyRotation = false;
        g.TrackingMode = OVREyeGaze.EyeTrackingMode.TrackingSpace;
        return g;
    }

    // 追踪原点改成 FloorLevel：ScenePrefabPresenter 把 trackingSpace.y 当地面，EyeLevel 下整间屋子会浮在眼睛高度
    private void ApplyTrackingOrigin()
    {
        if (_originSet || OVRManager.instance == null) return;
        _originSet = true;
        if (OVRManager.instance.trackingOriginType != OVRManager.TrackingOrigin.FloorLevel)
        {
            OVRManager.instance.trackingOriginType = OVRManager.TrackingOrigin.FloorLevel;
            Debug.Log("[StimPlayer] 追踪原点设为 FloorLevel");
        }
    }

    private void ApplyDisplayFrequency()
    {
        float[] av = OVRPlugin.systemDisplayFrequenciesAvailable;
        bool has90 = false;
        var list = new StringBuilder();
        foreach (float f in av)
        {
            if (Mathf.Abs(f - 90f) < 0.5f) has90 = true;
            if (list.Length > 0) list.Append(',');
            list.Append(f.ToString("0.#", Inv));
        }
        if (has90 && Mathf.Abs(OVRPlugin.systemDisplayFrequency - 90f) > 0.5f) OVRPlugin.systemDisplayFrequency = 90f;
        Debug.Log($"[StimPlayer] 显示刷新率可选 [{list}]，{(has90 ? "请求 90 Hz" : "没有 90 Hz，保持不变")}");
    }

    /// <summary>实际显示刷新率（Hz）。OVRPlugin 取不到（编辑器）时用屏幕刷新率。</summary>
    private static float DisplayHz
    {
        get
        {
            float f = OVRPlugin.systemDisplayFrequency;
            if (f <= 0f) f = (float)Screen.currentResolution.refreshRateRatio.value;
            return f;
        }
    }

    private IEnumerator HousekeepingLoop()
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            yield return wait;
            EnsureTrackersEnabled();
            ApplyTrackingOrigin();
            if (!_displayLogged && Time.realtimeSinceStartup > 3f)
            {
                _displayLogged = true;
                Debug.Log($"[StimPlayer] 实际显示刷新率 {DisplayHz:0.#} Hz");
            }
        }
    }

    // ── FEA 采集 ────────────────────────────────────────────────────
    private static float Fin(float v) => float.IsNaN(v) || float.IsInfinity(v) ? 0f : v;

    // 角度：非有限值写 null，其余折算到 −180..180
    private static void AppendAngle(StringBuilder sb, float deg)
    {
        if (float.IsNaN(deg) || float.IsInfinity(deg)) sb.Append(",null");
        else sb.Append(',').Append(Mathf.DeltaAngle(0f, deg).ToString("0.##", Inv));
    }

    private static void AppendOrNull(StringBuilder sb, float v, string fmt)
    {
        if (float.IsNaN(v) || float.IsInfinity(v)) sb.Append(",null");
        else sb.Append(',').Append(v.ToString(fmt, Inv));
    }

    /// <summary>注视方向（相对头部的旋转）→ (yaw, pitch)，度；yaw 向右为正，pitch 向下为正（Unity 欧拉 x）。</summary>
    public static Vector2 GazeYawPitch(Quaternion relToHead)
    {
        Vector3 d = relToHead * Vector3.forward;
        return new Vector2(Mathf.Atan2(d.x, d.z) * Mathf.Rad2Deg, -Mathf.Asin(Mathf.Clamp(d.y, -1f, 1f)) * Mathf.Rad2Deg);
    }

    /// <summary>
    /// 按约定 §1.4 的固定下标拼一行 FEA（84 个元素的 JSON 数组），写进 sb（先清空）。
    /// 权重 / 置信度的非有限值写 0；注视、注视置信度、头部角度、sdkMs 传 NaN 表示「无效」，写 null。
    /// </summary>
    public static void BuildFeaRow(StringBuilder sb, long headsetMs, float[] w, float confLower, float confUpper,
        int ftSrc, bool eyeValid, float glYaw, float glPitch, float grYaw, float grPitch, float gazeConf,
        float headYaw, float headPitch, float headRoll, double sdkMs)
    {
        int n = (int)OVRFaceExpressions.FaceExpression.Max;   // 70
        sb.Clear();
        sb.Append('[').Append(headsetMs);                                           // 0 headset_ms
        for (int i = 0; i < n; i++)                                                 // 1..70 f0..f69
            sb.Append(',').Append(Fin(w != null && i < w.Length ? w[i] : 0f).ToString("0.####", Inv));
        sb.Append(',').Append(Fin(confLower).ToString("0.###", Inv));              // 71 conf_lower
        sb.Append(',').Append(Fin(confUpper).ToString("0.###", Inv));              // 72 conf_upper
        sb.Append(',').Append(ftSrc);                                               // 73 ft_src
        sb.Append(',').Append(eyeValid ? 1 : 0);                                    // 74 eye_valid
        AppendAngle(sb, glYaw);                                                     // 75 gaze_l_yaw
        AppendAngle(sb, glPitch);                                                   // 76 gaze_l_pitch
        AppendAngle(sb, grYaw);                                                     // 77 gaze_r_yaw
        AppendAngle(sb, grPitch);                                                   // 78 gaze_r_pitch
        AppendOrNull(sb, gazeConf, "0.###");                                        // 79 gaze_conf
        AppendAngle(sb, headYaw);                                                   // 80 head_yaw
        AppendAngle(sb, headPitch);                                                 // 81 head_pitch
        AppendAngle(sb, headRoll);                                                  // 82 head_roll
        if (sdkMs > 0 && !double.IsNaN(sdkMs) && !double.IsInfinity(sdkMs))         // 83 sdk_ms
            sb.Append(',').Append(sdkMs.ToString("0.###", Inv));
        else sb.Append(",null");
        sb.Append(']');
    }

    private void SampleFea()
    {
        var face = FindFace();
        if (face == null || !face.ValidExpressions) return;
        if (!OVRPlugin.GetFaceState2(OVRPlugin.Step.Render, -1, ref _faceState) || !_faceState.Status.IsValid) return;
        float[] w = _faceState.ExpressionWeights;
        if (w == null || w.Length < (int)OVRFaceExpressions.FaceExpression.Max) return;

        long now = NowMs();
        // 71/72 区域置信度（下半脸 / 上半脸）
        float[] c = _faceState.ExpressionWeightConfidences;
        int li = (int)OVRPlugin.FaceRegionConfidence.Lower, ui = (int)OVRPlugin.FaceRegionConfidence.Upper;
        float cl = c != null && c.Length > li ? c[li] : 0f;
        float cu = c != null && c.Length > ui ? c[ui] : 0f;
        // 73 ft_src：1 视觉 / 2 音频 / 0 未知（同 OVRFaceExpressions.TryGetFaceTrackingDataSource）
        int src = _faceState.DataSource == OVRPlugin.FaceTrackingDataSource.Visual ? 1
                : _faceState.DataSource == OVRPlugin.FaceTrackingDataSource.Audio ? 2 : 0;

        // 头部：centerEyeAnchor 在追踪空间中的旋转
        Transform head = _rig != null ? _rig.centerEyeAnchor : null;
        Quaternion headRot = head != null ? head.localRotation : Quaternion.identity;

        // 75..78 注视（相对头部），79 两眼置信度较小值；无效为 NaN → null
        float glY = float.NaN, glP = float.NaN, grY = float.NaN, grP = float.NaN, gconf = float.NaN;
        if (OVRPlugin.GetEyeGazesState(OVRPlugin.Step.Render, -1, ref _gazeState)
            && _gazeState.EyeGazes != null && _gazeState.EyeGazes.Length >= 2)
        {
            for (int e = 0; e < 2; e++)
            {
                var g = _gazeState.EyeGazes[e];
                if (!g.IsValid) continue;
                OVRPose p = g.Pose.ToOVRPose();                                   // 追踪空间（Unity 坐标）
                Quaternion rel = head != null ? Quaternion.Inverse(headRot) * p.orientation
                                              : p.ToHeadSpacePose().orientation;
                Vector2 yp = GazeYawPitch(rel);
                if (e == (int)OVRPlugin.Eye.Left) { glY = yp.x; glP = yp.y; } else { grY = yp.x; grP = yp.y; }
                gconf = float.IsNaN(gconf) ? g.Confidence : Mathf.Min(gconf, g.Confidence);
            }
        }

        // 80..82 head_yaw / head_pitch / head_roll
        float hY = float.NaN, hP = float.NaN, hR = float.NaN;
        if (head != null) { Vector3 eul = headRot.eulerAngles; hY = eul.y; hP = eul.x; hR = eul.z; }

        // 83 sdk_ms：面部追踪帧自己的时间戳（OVRPlugin.FaceState.Time，秒 → 毫秒）
        double t = _faceState.Time;
        double sdkMs = t > 0 && !double.IsNaN(t) && !double.IsInfinity(t) ? t * 1000.0 : double.NaN;

        BuildFeaRow(_rowSb, now, w, cl, cu, src, _faceState.Status.IsEyeFollowingBlendshapesValid,
                    glY, glP, grY, grP, gconf, hY, hP, hR, sdkMs);

        _feaLastValidAt = Time.realtimeSinceStartup;
        _lastFtSrc = src;
        _feaTimes.Enqueue(_feaLastValidAt);
        _feaQueue.Enqueue(new FeaRow { ms = now, json = _rowSb.ToString() });
        TrimFeaBacklog();
    }

    private int FeaBacklog => _feaQueue.Count + (_feaInflight != null ? _feaInflight.count : 0);

    // 超过 120 秒的积压：丢最旧的行。待重试的批次没在发送中时整批丢（它最旧），正在发送时只能丢队列头
    private void TrimFeaBacklog()
    {
        if (FeaBacklog <= FeaBacklogMax) return;
        long before = _feaDropped;
        if (_feaInflight != null && !_feaSending)
        {
            _feaDropped += _feaInflight.count;
            _feaInflight = null;
        }
        while (_feaQueue.Count > 0 && FeaBacklog > FeaBacklogMax)
        {
            _feaQueue.Dequeue();
            _feaDropped++;
        }
        if (_feaDropped != before && Time.realtimeSinceStartup - _feaDropLogAt > 10f)
        {
            _feaDropLogAt = Time.realtimeSinceStartup;
            Debug.LogWarning($"[StimPlayer] FEA 积压超过 {FeaBacklogMax} 行（约 120 秒），丢弃最旧的行，累计丢弃 {_feaDropped}");
        }
    }

    /// <summary>最近 5 秒的实测采样率（Hz）。</summary>
    private float FeaHz
    {
        get
        {
            float cut = Time.realtimeSinceStartup - FeaRateWindow;
            while (_feaTimes.Count > 0 && _feaTimes.Peek() < cut) _feaTimes.Dequeue();
            return _feaTimes.Count / FeaRateWindow;
        }
    }

    private FeaBatch MakeBatch()
    {
        int k = Mathf.Min(FeaBatchMax, _feaQueue.Count);
        var sb = new StringBuilder(k * 520 + 160);
        long first = 0, last = 0;
        sb.Append("{\"batch_id\":\"").Append(InstanceId).Append(':').Append(++_feaSeq).Append('"')
          .Append(",\"offset_ms\":").Append(_clockOffset);
        var rows = new StringBuilder(k * 520);
        for (int i = 0; i < k; i++)
        {
            var r = _feaQueue.Dequeue();
            if (i == 0) first = r.ms; else rows.Append(',');
            last = r.ms;
            rows.Append(r.json);
        }
        // rate_hz = 行数 ÷（末行 headset_ms − 首行 headset_ms）× 1000；只有一行（跨度 0）时用 5 秒实测值
        float rate = last > first ? k * 1000f / (last - first) : FeaHz;
        sb.Append(",\"rate_hz\":").Append(rate.ToString("0.##", Inv))
          .Append(",\"display_hz\":").Append(DisplayHz.ToString("0.#", Inv))
          .Append(",\"rows\":[").Append(rows).Append("]}");
        return new FeaBatch { id = InstanceId + ":" + _feaSeq, count = k, json = sb.ToString() };
    }

    private IEnumerator FeaUploadLoop()
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            yield return wait;
            // 时钟偏移未知：不上传，数据留在积压队列（offset 写 0 会让这些行落到错误的服务器时间上）
            while (_clockKnown && (_feaInflight != null || _feaQueue.Count > 0))
            {
                if (_feaInflight == null) _feaInflight = MakeBatch();
                var b = _feaInflight;
                bool ok = false;
                _feaSending = true;
                // abortOnFailover：后端切换时中止，下一秒按同一个 batch_id 走新地址重发（后端按 batch_id 去重）
                yield return StimNet.Post("/api/stimlib/fea", b.json, (code, _) => ok = code == 200,
                                          FeaTimeoutFor(b.count), abortOnFailover: true);
                _feaSending = false;
                if (!ok) break;                          // 失败 / 被中止：下一秒原样重试（同一个 batch_id）
                if (_feaInflight == b) _feaInflight = null;
                if (_feaQueue.Count < FeaBatchMax / 2) break;   // 积压不多就等下一秒；积压多就连着补传
            }
        }
    }

    private void UpdateClock(long t0, long t1, long serverMs)
    {
        if (serverMs <= 0) return;
        _sync.Enqueue(new[] { t1 - t0, serverMs - (t0 + t1) / 2 });
        while (_sync.Count > 20) _sync.Dequeue();
        long bestRtt = long.MaxValue;
        foreach (var s in _sync) if (s[0] < bestRtt) { bestRtt = s[0]; _clockOffset = s[1]; }
        _clockKnown = true;
    }

    // 换了后端地址：往返时间样本作废（偏移沿用到新样本进来为止，通常同一台服务器）。
    // 旧地址失效（failover）时，还在旧地址上等的请求不会自己改道：中止能安全重发的那些——
    // FEA 批次（同一 batch_id 下一秒走新地址重发）、状态回报（快照）、正在进行的刺激下载（AssetCache 走新地址重下）。
    // 事件 / 自评不中止：它们不保证幂等，等自己的 8 秒超时后再重试。
    // 从备用地址切回首选地址时备用地址仍然通，不中止。
    private void OnBackendChanged(string oldUrl, string newUrl)
    {
        _sync.Clear();
        int posts = 0;
        bool dl = false;
        if (BackendConfig.LastSwitchFromFailure)
        {
            posts = StimNet.AbortInFlight(oldUrl);
            dl = _cache != null && _cache.AbortForBackendSwitch(oldUrl);
        }
        Debug.Log($"[StimPlayer] 后端地址 {oldUrl} → {newUrl}，重置对时样本"
                  + (BackendConfig.LastSwitchFromFailure ? $"；中止旧地址上的在途请求 {posts} 个{(dl ? "、下载 1 个" : "")}" : ""));
    }

    // 应用从暂停（摘下头显休眠等）/ 失焦恢复：重开 failover 计时窗口。
    // realtimeSinceStartup 在暂停期间照样走，不重开的话恢复后第一轮轮询还没回来就会被判成「5 秒没有成功」。
    // 进入暂停时当场尽力发一次 app_paused = true 的回报：协程要等恢复才会再跑，
    // 但 StartCoroutine 会同步执行到第一个 yield，请求在那之前已经 SendWebRequest 发出去了。
    private void OnApplicationPause(bool paused)
    {
        if (paused)
        {
            _appPaused = true;
            PollFocus();
            _reportReq = false;
            _lastImmediateAt = Time.realtimeSinceStartup;
            try
            {
                StartCoroutine(StimNet.Post("/api/stimlib/playback/status", BuildReport(), null, 3, abortOnFailover: true));
            }
            catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 暂停时补发状态回报失败：" + e.Message); }
        }
        else
        {
            _appPaused = false;
            _reportReq = true;
            BackendConfig.NotifyResumed("应用从暂停恢复");
        }
    }

    private void OnApplicationFocus(bool focus)
    {
        _reportReq = true;
        if (focus) BackendConfig.NotifyResumed("应用重新获得焦点");
    }

    /// <summary>App 有焦点：没暂停、窗口有焦点、XR 输入焦点在本 App（系统菜单 / 系统弹窗会拿走）。编辑器恒为 true。</summary>
    private bool AppFocused => Application.isEditor || (!_appPaused && Application.isFocused && OVRPlugin.hasInputFocus);

    // 轮询焦点（Update 每帧 + 回报前）：变化时记 focus_lost_ms、写日志、请求补发回报。返回当前是否有焦点
    private bool PollFocus()
    {
        bool f = AppFocused;
        if (f == _lastFocus) return f;
        _lastFocus = f;
        if (f)
        {
            long dur = _focusLostMs > 0 ? NowMs() - _focusLostMs : 0;
            _focusLostMs = 0;
            Debug.Log($"[StimPlayer] App 重新获得焦点（失焦 {dur} ms）");
        }
        else
        {
            if (_focusLostMs == 0) _focusLostMs = NowMs();
            Debug.Log($"[StimPlayer] App 失去焦点（isFocused={Application.isFocused} inputFocus={OVRPlugin.hasInputFocus} "
                      + $"paused={_appPaused}）：面部追踪停止，后端会按 app_unfocused 自动暂停");
        }
        _reportReq = true;
        return f;
    }

    // 焦点 / 佩戴变化 → 立刻补发一次状态回报（每 0.2 秒最多一次）
    private void UpdateFocusReport()
    {
        PollFocus();
        bool up = UserPresent;
        if (up != _lastUserPresent)
        {
            _lastUserPresent = up;
            _reportReq = true;
            Debug.Log("[StimPlayer] " + (up ? "头显已戴上" : "头显已摘下"));
        }
        if (_reportReq && Time.realtimeSinceStartup - _lastImmediateAt >= ImmediateReportGap)
        {
            _reportReq = false;
            _lastImmediateAt = Time.realtimeSinceStartup;
            StartCoroutine(ReportOnce());
        }
    }

    private bool EnsureRig()
    {
        if (_rig != null) return true;
        _rig = FindFirstObjectByType<OVRCameraRig>();
        if (_rig == null) return false;
        _eyeCamera = _rig.centerEyeAnchor != null ? _rig.centerEyeAnchor.GetComponent<Camera>() : Camera.main;
        ApplyTrackingOrigin();
        BuildUi();
        return true;
    }

    // ── 轮询后端 ────────────────────────────────────────────────────
    private IEnumerator PollLoop()
    {
        var wait = new WaitForSeconds(Mathf.Max(0.1f, pollSeconds));
        while (true)
        {
            string url = Base;
            using (var req = UnityWebRequest.Get(url + "/api/stimlib/playback?client=vr"))
            {
                req.timeout = 3;
                long t0 = NowMs();
                yield return req.SendWebRequest();
                long t1 = NowMs();
                PbState st = null;
                if (req.result == UnityWebRequest.Result.Success)
                {
                    try { st = JsonUtility.FromJson<PbState>(req.downloadHandler.text); } catch { st = null; }
                }
                bool ok = st != null;
                BackendConfig.ReportPoll(url, ok);
                if (ok)
                {
                    _lastPollOkAt = Time.realtimeSinceStartup;
                    _lastPollError = "";
                    if (url == Base) UpdateClock(t0, t1, st.server_ms);   // 切换地址前发出的请求不进对时样本
                    try { Apply(st); }
                    catch (System.Exception e) { Debug.LogException(e); }   // 一次异常不能让轮询协程整个停掉
                }
                else _lastPollError = string.IsNullOrEmpty(req.error) ? "bad response" : req.error;
            }
            yield return wait;
        }
    }

    private bool BackendConnected => _lastPollOkAt >= 0f && Time.realtimeSinceStartup - _lastPollOkAt < 3f;

    private static bool Has(StimSpec s) => StimSpec.Has(s);

    private static string RatingKey(PbState st) =>
        (Has(st.stimulus) ? st.stimulus.id : "") + "#" + (st.run != null ? st.run.index : -1);

    private void Apply(PbState st)
    {
        _st = st;
        _stAt = Time.realtimeSinceStartup;
        if (!string.IsNullOrEmpty(st.lang)) _lang = st.lang;
        if (st.phase != "rating") _ratedKey = "";        // 阶段变了：不再拦同一刺激的 rating

        if (st.mode == "idle" && (st.phase == "idle" || string.IsNullOrEmpty(st.phase)))
        {
            Release();
            MarkApplied(st);
            return;
        }
        if (!EnsureRig()) return;
        Takeover();

        switch (st.phase)
        {
            case "stimulus":
                HideRating();                   // 注视点 / 「加载中」提示由 LoadAndShow 自己管
                if (Has(st.stimulus))
                {
                    // 下载 / 准备失败的同一刺激，5 秒后重试（外网偶发断线不该卡死整个试次）
                    bool retry = st.stimulus.id == _curId && _hsState == "error" && !_loading
                                 && Time.realtimeSinceStartup - _errorAt > 5f;
                    if (st.stimulus.id != _curId || retry) StartCoroutine(LoadAndShow(st.stimulus));
                    else ApplyPauseSeek(st);
                }
                break;
            case "rating":
                StopMedia();
                SetGrayLevel(_lastLuma >= 0 ? _lastLuma : grayLevel);
                SetSky(_gray);
                ShowFixation(false, "");
                {
                    string key = RatingKey(st);
                    if (key == _ratedKey) { HideRating(); break; }   // 刚提交成功，迟到的旧回包：不再弹面板（C5）
                    if (Has(st.stimulus) && st.stimulus.RatingMode != "none" && _rating != null)
                    {
                        _ratingKey = key;
                        _rating.Show(st.stimulus.id, st.stimulus.RatingMode,
                                     st.rating_opts != null && st.rating_opts.require_label7,
                                     st.rating_opts != null && st.rating_opts.ask_intensity);
                    }
                }
                break;
            case "done":
                StopMedia();
                DropPrepared();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, L("实验结束，谢谢参与！", "実験は終了しました。ご協力ありがとうございました！", "All done. Thank you!"));
                break;
            case "posed":                       // 表演校准：提示做某类表情
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, PosedText(st.cue));
                break;
            case "posed_relax":
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, L("放松", "リラックス", "Relax"));
                break;
            case "break":
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, BreakText());   // 倒计时在 Update 里每 0.2 秒刷新
                break;
            case "rest":                        // 整场开头的静息基线
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, L("请放松，自然地注视前方\n+", "リラックスして、正面を自然に見てください\n+",
                                     "Relax and look straight ahead\n+"));
                break;
            default:   // fixation / recovery / rating_done
                StopMedia();
                if (st.phase == "fixation")
                {
                    SetGrayLevel(LumaFor(st.upcoming));
                    PrepareUpcoming(st.upcoming);
                }
                else if (st.phase == "recovery" || st.phase == "rating_done") SetGrayLevel(_lastLuma >= 0 ? _lastLuma : grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, "+");
                break;
        }
        MarkApplied(st);
    }

    // phase_seen / version_seen：头显已经应用的阶段与状态版本
    private void MarkApplied(PbState st)
    {
        _phaseSeen = st.phase ?? "";
        _versionSeen = st.version;
    }

    private void OnRatingSubmitted(string stimId)
    {
        if (!string.IsNullOrEmpty(_ratingKey) && _ratingKey.StartsWith(stimId + "#")) _ratedKey = _ratingKey;
    }

    // ── 天空盒接管 / 还原 ──────────────────────────────────────────
    private void Takeover()
    {
        if (_active) return;
        _active = true;
        ShowIdleCard(false);
        _origSkybox = RenderSettings.skybox;
        var mat = Resources.Load<Material>("PanoramaSkybox");
        if (mat != null) _skyboxMat = new Material(mat);
        else
        {
            var sh = Shader.Find("Skybox/Panoramic");
            if (sh != null)
            {
                _skyboxMat = new Material(sh);
                if (_skyboxMat.HasProperty("_Mapping")) _skyboxMat.SetFloat("_Mapping", 1f);
                _skyboxMat.EnableKeyword("_MAPPING_LATITUDE_LONGITUDE_LAYOUT");
            }
        }
        if (_skyboxMat != null) RenderSettings.skybox = _skyboxMat;
        if (_eyeCamera != null) _eyeCamera.clearFlags = CameraClearFlags.Skybox;
        Debug.Log("[StimPlayer] 接管天空盒");
    }

    private void Release()
    {
        DropPrepared();
        if (!_active) return;
        _active = false;
        StopMedia();
        HideRating();
        ShowFixation(false, "");
        if (_origSkybox != null) RenderSettings.skybox = _origSkybox;
        _curId = "";
        _hsState = "idle";
        Debug.Log("[StimPlayer] 播放结束，还原天空盒");
    }

    private void SetGrayLevel(float v)
    {
        v = Mathf.Clamp01(v);
        if (Mathf.Abs(v - _grayNow) < 0.002f) return;
        _grayNow = v;
        var g = new Color(v, v, v);
        for (int x = 0; x < 4; x++) for (int y = 0; y < 2; y++) _gray.SetPixel(x, y, g);
        _gray.Apply();
    }

    private static string StimKey(StimSpec s) => (s.id ?? "") + "@" + (s.sha ?? "");

    // 刺激的平均亮度（注视灰屏用）：
    //   图片：本地缓存的图片解码后算，按 id@sha 缓存（原地重新生成、sha 变了就重算）；还没缓存时用后端给的 luma；
    //   视频：后端给的 luma（still.jpg = 处理后视频第 0 帧，约定 §3）；
    //   其它 / 都没有：grayLevel
    private float LumaFor(StimSpec s)
    {
        if (!Has(s)) return grayLevel;
        float given = s.luma > 0f ? Mathf.Clamp01(s.luma) : -1f;
        if (s.ResolvedKind != StimSpec.KindImage || !s.HasMedia) return given > 0f ? given : grayLevel;
        string key = StimKey(s);
        if (_luma.TryGetValue(key, out float v)) return v;
        string path = _cache.PathFor(s);
        if (!File.Exists(path)) return given > 0f ? given : grayLevel;
        var tex = new Texture2D(2, 2, TextureFormat.RGB24, true);
        if (!tex.LoadImage(File.ReadAllBytes(path)))
        {
            Destroy(tex);
            return given > 0f ? given : grayLevel;
        }
        v = SkyboxImagePresenter.MeanLuma(tex);
        Destroy(tex);
        _luma[key] = v;
        return v;
    }

    // 把全景正中（+Z）转到头部当前朝向；shader 里 _Rotation = -yaw
    private void FaceSubject()
    {
        if (_skyboxMat == null || !_skyboxMat.HasProperty("_Rotation") || _rig == null) return;
        float yaw = _rig.centerEyeAnchor.eulerAngles.y;
        _skyboxMat.SetFloat("_Rotation", Mathf.Repeat(-yaw, 360f));
    }

    private void SetSky(Texture tex)
    {
        if (_skyboxMat == null || tex == null) return;
        if (_skyboxMat.HasProperty("_MainTex")) _skyboxMat.SetTexture("_MainTex", tex);
        if (_skyboxMat.HasProperty("_Tex")) _skyboxMat.SetTexture("_Tex", tex);
    }

    private void StopMedia()
    {
        if (_cur != null) _cur.End();
        _cur = null;
        _curCtx = null;
        _curBegun = false;
        _onsetMs = 0;
        _onsetAt = -1f;
        _completeSent = false;
        _curId = "";
        _curKind = "";
        if (_hsState != "error") _hsState = "";
    }

    private void DropPrepared()
    {
        if (_preJob == null) return;
        _preJob.p?.End();
        _preJob = null;
    }

    // 缓存文件正被当前 / 提前准备的呈现器用着（AssetCache 清理旧 sha 文件时跳过）
    private bool CacheFileInUse(string path)
    {
        string name = Path.GetFileName(path ?? "");
        if (string.IsNullOrEmpty(name)) return false;
        if (_curCtx != null && Path.GetFileName(_curCtx.CachePath) == name) return true;
        return _preJob != null && _preJob.ctx != null && Path.GetFileName(_preJob.ctx.CachePath) == name;
    }

    // ── 呈现器 ──────────────────────────────────────────────────────
    private static IStimulusPresenter CreatePresenter(string kind)
    {
        switch (kind)
        {
            case StimSpec.KindImage: return new SkyboxImagePresenter();
            case StimSpec.KindVideo: return new SkyboxVideoPresenter();
            case StimSpec.KindMimicry: return new MimicryClipPresenter();
            case StimSpec.KindScene: return new ScenePrefabPresenter();
            default: return null;
        }
    }

    private StimContext NewContext(StimSpec s)
    {
        return new StimContext
        {
            StimId = s.id, Spec = s, Host = this, Root = transform, Rig = _rig, EyeCamera = _eyeCamera,
            Cache = _cache, Gray = _gray, DefaultGray = grayLevel, VideoAudioDefault = videoAudio,
            IsCurrentFn = id => !string.IsNullOrEmpty(id) && id == _curId,
            LangFn = () => _lang,
            SetSkyFn = SetSky,
            FaceSubjectFn = FaceSubject,
            SetGrayLevelFn = SetGrayLevel,
            SetLastLumaFn = (id, v) => { _lastLuma = v; if (v >= 0f) _luma[StimKey(s)] = v; },
            AckFn = OnAck,
            FailFn = (id, why) => Fail(why),
            EventFn = (id, k, d, ms) => _events.Add(id, k, d, ms),
            PlaceInFrontFn = PlaceInFront,
            VisibleFn = () => ShowFixation(false, ""),
        };
    }

    // 注视阶段：下一个是 scene 就先实例化好（不激活），是 skybox_video 就先下载 + VideoPlayer.Prepare（不播放），
    // 刺激阶段直接 Begin：不卡帧、不闪「加载中…」，onset 前的空档与图片线一样短。
    // upcoming 变了（跳过 / 重排）或不需要提前准备：丢掉已准备的（同一时刻最多一个视频解码器：上一个视频在 rating 时已结束）。
    // 提前准备时还不是当前刺激，出的错不上报（ctx.Fail 被 IsCurrent 挡掉）；刺激阶段接过来时没准备好就按当前刺激重来一次。
    private void PrepareUpcoming(StimSpec up)
    {
        string kind = Has(up) ? up.ResolvedKind : "";
        if (kind != StimSpec.KindScene && kind != StimSpec.KindVideo) { DropPrepared(); return; }
        string key = StimKey(up);
        if (_preJob != null && _preJob.key == key) return;
        DropPrepared();
        var job = new PrepJob { id = up.id, key = key, ctx = NewContext(up), p = CreatePresenter(kind) };
        _preJob = job;
        StartCoroutine(RunPrepare(job, up));
    }

    private static IEnumerator RunPrepare(PrepJob job, StimSpec s)
    {
        yield return job.p.Prepare(s, job.ctx);
        job.done = true;
    }

    private void OnAck(string stimId, string state, long onsetHeadsetMs)
    {
        _hsState = state;
        if (onsetHeadsetMs > 0 && _onsetMs == 0)
        {
            _onsetMs = onsetHeadsetMs;
            _onsetAt = Time.realtimeSinceStartup - Mathf.Max(0f, (NowMs() - onsetHeadsetMs) / 1000f);
        }
        StartCoroutine(ReportOnce());
    }

    // ── 加载并呈现 ──────────────────────────────────────────────────
    private IEnumerator LoadAndShow(StimSpec s)
    {
        int seq = ++_loadSeq;
        _hsState = "";
        StopMedia();
        _curId = s.id;
        _curKind = s.ResolvedKind;
        _hsState = "loading";
        _hsError = "";
        SetSky(_gray);
        // 加载期间保持注视点「+」（与图片线一致，不在 onset 前闪一段文字）；要现下载的立刻提示，否则超过 1.5 秒才提示
        bool needDownload = s.HasMedia && !_cache.IsCached(s);
        ShowFixation(true, needDownload ? LoadingText : "+");
        if (!needDownload) StartCoroutine(LoadingHint(seq));

        IStimulusPresenter p = null;
        StimContext ctx = null;
        var job = _preJob;
        if (job != null && job.id == s.id && job.key == StimKey(s))
        {
            _preJob = null;                              // 注视阶段已开始准备的 scene / video：接过来
            p = job.p; ctx = job.ctx;
            _cur = p; _curCtx = ctx;
            if (!job.done)
            {
                _loading = true;                         // 还在准备（下载 / Prepare）：等它，期间出错按当前刺激上报
                while (!job.done && seq == _loadSeq && _cur == p) yield return null;
                if (seq == _loadSeq) _loading = false;
            }
            if (seq != _loadSeq || _cur != p) { p.End(); yield break; }   // 等的时候已经切走了
            if (!p.IsReady)
            {
                if (_hsState == "error") yield break;    // 接过来之后才失败：已按当前刺激报错，5 秒后重试
                Debug.Log($"[StimPlayer] {s.id} 注视阶段的提前准备没成功，按当前刺激重新准备");
                p.End();
                p = null;                                // 提前准备时出的错没上报：重来一次，这次照常上报
                _cur = null; _curCtx = null;
            }
        }
        else DropPrepared();

        if (p == null)
        {
            p = CreatePresenter(_curKind);
            if (p == null)
            {
                Fail($"unknown stimulus kind '{_curKind}' (supported: {StimSpec.KindImage}, {StimSpec.KindVideo}, "
                     + $"{StimSpec.KindMimicry}, {StimSpec.KindScene})");
                Debug.LogWarning("[StimPlayer] " + _hsError);
                yield break;
            }
            ctx = NewContext(s);
            _cur = p; _curCtx = ctx;                     // 先登记，加载期间被切走时 StopMedia 能把它 End 掉
            _loading = true;                             // 预缓存让路给当前要播的刺激（AssetCache.Loading）
            yield return p.Prepare(s, ctx);
            if (seq == _loadSeq) _loading = false;
        }
        if (seq != _loadSeq || _cur != p) { p.End(); yield break; }   // 加载期间已经切走了
        if (!p.IsReady)
        {
            if (_hsState != "error") Fail("prepare failed");
            yield break;
        }

        // 视频：注视点留到第一帧真正出来（VideoCore.FirstFrame → ctx.Visible）再收，中间不留一段没有注视点的灰屏
        if (_curKind != StimSpec.KindVideo) ShowFixation(false, "");
        _seekVer = _st != null && _st.seek != null ? _st.seek.ver : -1;
        p.SetPaused(_st != null && _st.paused);         // Begin 之前告诉它要不要先暂停
        p.Begin();
        _curBegun = true;
        Debug.Log($"[StimPlayer] 呈现 {s.id}（{_curKind}）");
    }

    private string LoadingText => L("加载中…", "読み込み中…", "Loading…");

    // 本地已有文件的刺激：加载超过 1.5 秒还没开始呈现才把「+」换成「加载中…」
    private IEnumerator LoadingHint(int seq)
    {
        float t0 = Time.realtimeSinceStartup;
        while (Time.realtimeSinceStartup - t0 < 1.5f)
        {
            if (seq != _loadSeq || _curBegun || _hsState != "loading") yield break;
            yield return null;
        }
        if (seq == _loadSeq && !_curBegun && _hsState == "loading") ShowFixation(true, LoadingText);
    }

    private void LateUpdate()
    {
        if (_cur == null || !_curBegun) return;
        float t = _onsetAt >= 0f ? Time.realtimeSinceStartup - _onsetAt : -1f;
        _cur.Tick(t);
        if (_cur != null && !_completeSent && _cur.Completed)
        {
            _completeSent = true;
            _curCtx?.Event("complete", "");
        }
    }

    private string PosedText(Cue c)
    {
        if (c == null || string.IsNullOrEmpty(c.emotion)) return "+";
        int k = System.Array.IndexOf(StimText.EmotionKeys, c.emotion);
        string[] labels = StimText.Labels(_lang);
        string name = k >= 0 ? labels[k] : c.emotion;
        string head = L($"请做出「{name}」的表情并保持", $"「{name}」の表情をして、そのまま保ってください",
                        $"Make a \"{name}\" face and hold it");
        return head + $"\n{c.i} / {c.n}";
    }

    private void Fail(string why)
    {
        _hsState = "error";
        if (string.IsNullOrEmpty(_hsError)) _hsError = why;
        _errorAt = Time.realtimeSinceStartup;
        ShowFixation(true, L("加载失败，正在重试…", "読み込みに失敗しました。再試行中…", "Load failed, retrying…"));
    }

    private void ApplyPauseSeek(PbState st)
    {
        if (_cur == null || !_curBegun) return;
        if (st.seek != null && st.seek.ver != _seekVer)
        {
            _seekVer = st.seek.ver;
            _cur.Seek(st.seek.pos_s);
        }
        _cur.SetPaused(st.paused);
    }

    // ── 回报 ────────────────────────────────────────────────────────
    private IEnumerator ReportLoop()
    {
        var wait = new WaitForSeconds(1f);
        while (true)
        {
            yield return ReportOnce();
            yield return wait;
        }
    }

    private string FtSrcName =>
        Time.realtimeSinceStartup - _feaLastValidAt >= 2f ? "none"
        : _lastFtSrc == 1 ? "visual" : _lastFtSrc == 2 ? "audio" : "none";

    private static bool UserPresent => OVRManager.instance != null ? OVRManager.instance.isUserPresent : OVRPlugin.userPresent;

    private static string B(bool v) => v ? "true" : "false";

    private IEnumerator ReportOnce()
    {
        // 状态是快照，被 failover 中止了下一秒就会发新的
        yield return StimNet.Post("/api/stimlib/playback/status", BuildReport(), null, abortOnFailover: true);
    }

    // cached_ids / cached_keys（约定 §1）：每次现算。prefetch ∪ {stimulus, upcoming} 里有媒体文件的刺激，
    // 当前 sha 的文件确实在磁盘上（存在且长度 > 0）才列；cached_keys 为 "<id>@<sha>"（sha 为空时 "<id>@"）。
    // 还没收到过后端状态时两者都是 []。
    private void CollectCached(List<string> ids, List<string> keys)
    {
        var st = _st;
        if (st == null || _cache == null) return;
        var seen = new HashSet<string>();
        if (st.prefetch != null) foreach (var s in st.prefetch) AddCached(s, seen, ids, keys);
        AddCached(st.stimulus, seen, ids, keys);
        AddCached(st.upcoming, seen, ids, keys);
    }

    private void AddCached(StimSpec s, HashSet<string> seen, List<string> ids, List<string> keys)
    {
        if (!Has(s) || !s.HasMedia) return;
        string key = StimKey(s);
        if (!seen.Add(key) || !_cache.IsCached(s)) return;
        keys.Add(key);
        if (!ids.Contains(s.id)) ids.Add(s.id);
    }

    private static void AppendStrArray(StringBuilder sb, List<string> items)
    {
        sb.Append('[');
        for (int i = 0; i < items.Count; i++)
        {
            if (i > 0) sb.Append(',');
            sb.Append('"').Append(StimNet.Esc(items[i])).Append('"');
        }
        sb.Append(']');
    }

    private string BuildReport()
    {
        bool focused = PollFocus();
        float pos = _cur != null ? _cur.Position : 0f;
        var sb = new StringBuilder(768);
        sb.Append("{\"stimulus_id\":\"").Append(StimNet.Esc(_curId)).Append("\",\"state\":\"").Append(StimNet.Esc(_hsState))
          .Append("\",\"kind\":\"").Append(StimNet.Esc(_curKind))
          .Append("\",\"position_s\":").Append(Fin(pos).ToString(Inv))
          .Append(",\"onset_headset_ms\":").Append(_onsetMs > 0 ? _onsetMs.ToString(Inv) : "null")
          .Append(",\"error\":\"").Append(StimNet.Esc(_hsError))
          .Append("\",\"fea_ok\":").Append(B(Time.realtimeSinceStartup - _feaLastValidAt < 2f))
          .Append(",\"clock_offset_ms\":").Append(_clockKnown ? _clockOffset.ToString(Inv) : "null");
        var ids = new List<string>();
        var keys = new List<string>();
        CollectCached(ids, keys);
        sb.Append(",\"cached_ids\":");
        AppendStrArray(sb, ids);
        sb.Append(",\"cached_keys\":");
        AppendStrArray(sb, keys);
        float prog = _cache != null ? _cache.Progress : -1f;
        sb.Append(",\"dl_id\":\"").Append(StimNet.Esc(_cache != null ? _cache.CurrentId : "")).Append('"')
          .Append(",\"dl_progress\":").Append((prog >= 0f ? prog : -1f).ToString("0.###", Inv))
          .Append(",\"prefetch_error\":\"").Append(StimNet.Esc(_cache != null ? _cache.PrefetchError : "")).Append('"');
        // ── 约定 §1.5 新增字段 ──
        float batt = SystemInfo.batteryLevel;
        sb.Append(",\"app_version\":\"").Append(StimNet.Esc(Application.version)).Append('"')
          .Append(",\"instance_id\":\"").Append(InstanceId).Append('"')
          .Append(",\"ft_perm\":").Append(B(FacePerm))
          .Append(",\"et_perm\":").Append(B(EyePerm))
          .Append(",\"ft_src\":\"").Append(FtSrcName).Append('"')
          .Append(",\"fea_hz\":").Append(FeaHz.ToString("0.#", Inv))
          .Append(",\"display_hz\":").Append(DisplayHz.ToString("0.#", Inv))
          .Append(",\"backlog\":").Append(FeaBacklog)
          .Append(",\"dropped\":").Append(_feaDropped)
          .Append(",\"backend_url\":\"").Append(StimNet.Esc(BackendConfig.BaseUrl)).Append('"')
          .Append(",\"transport\":\"").Append(BackendConfig.Transport).Append('"')
          .Append(",\"battery\":").Append((batt >= 0f && !float.IsNaN(batt) ? batt : -1f).ToString("0.##", Inv))
          .Append(",\"battery_state\":\"").Append(SystemInfo.batteryStatus.ToString()).Append('"')
          .Append(",\"user_present\":").Append(B(UserPresent))
          // C1：App 焦点（受试者按 Meta 键 / 系统弹窗 → false，后端按 app_unfocused 自动暂停）
          .Append(",\"app_focus\":").Append(B(focused))
          .Append(",\"focus_lost_ms\":").Append(_focusLostMs > 0 ? _focusLostMs.ToString(Inv) : "null")
          .Append(",\"app_paused\":").Append(B(_appPaused))
          .Append(",\"phase_seen\":\"").Append(StimNet.Esc(_phaseSeen)).Append('"')
          .Append(",\"version_seen\":").Append(_versionSeen)
          // 约定之外的附加字段（只增不改）：手柄是否连着（C14）、设备型号（X10）
          .Append(",\"controller\":").Append(B(RatingPanel.ControllerConnected))
          .Append(",\"device\":\"").Append(StimNet.Esc(SystemInfo.deviceModel)).Append('"');
        sb.Append('}');
        return sb.ToString();
    }

    private string L(string zh, string ja, string en) => StimText.L(_lang, zh, ja, en);

    // ── UI：注视点 / 提示 / 空闲状态卡 ─────────────────────────────
    private void BuildUi()
    {
        _fixRoot = new GameObject("StimPlayerFixation");
        var c = _fixRoot.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = _eyeCamera;
        var r = _fixRoot.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(1600, 300);
        _fixRoot.transform.localScale = Vector3.one * 0.001f;
        _fixText = StimUi.MakeText(r, "+", 120, Vector2.zero, new Vector2(1600, 300), Color.white);
        _fixRoot.SetActive(false);

        _rating = new RatingPanel(this, _rig, _eyeCamera, panelWidth, panelDistance, () => _lang, PlaceInFront);
        _rating.OnSubmitted = OnRatingSubmitted;

        BuildIdleCard();
        BuildPauseNote();
    }

    // 暂停提示：正前方 1.8 m、偏上 0.42 m 的一行小字（0.8 m 宽），在注视点（±0.15 m）和自评面板（上沿约 +0.33 m @ 2 m）
    // 之上，不挡刺激画面中央，也不挡面板的射线（文字不接收射线）
    private void BuildPauseNote()
    {
        _pauseRoot = new GameObject("StimPlayerPausedNote");
        var c = _pauseRoot.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = _eyeCamera;
        var r = _pauseRoot.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(1000, 150);
        _pauseRoot.transform.localScale = Vector3.one * (0.8f / 1000f);

        var bg = new GameObject("Bg");
        bg.transform.SetParent(r, false);
        var bgr = bg.AddComponent<RectTransform>();
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;
        var bgi = bg.AddComponent<Image>();
        ModernUI.Round(bgi, 30f);
        bgi.color = new Color(0.06f, 0.07f, 0.09f, 0.8f);
        bgi.raycastTarget = false;

        _pauseText = StimUi.MakeText(r, "", 58, Vector2.zero, new Vector2(960, 140), Color.white);
        _pauseRoot.SetActive(false);
    }

    // 正式实验（sequence）被暂停时显示「已暂停，请稍候」；休息（自己有提示）/ 结束 / 空闲时不显示。不隐藏刺激画面
    private void UpdatePauseNote()
    {
        if (_pauseRoot == null || _rig == null) return;
        var st = _st;
        bool show = _active && st != null && st.paused && st.mode == "sequence"
                    && st.phase != "break" && st.phase != "done" && st.phase != "idle";
        if (!show)
        {
            if (_pauseRoot.activeSelf) _pauseRoot.SetActive(false);
            return;
        }
        if (!_pauseRoot.activeSelf)
        {
            _pauseText.text = L("已暂停，请稍候", "一時停止中です。お待ちください", "Paused, please wait");
            PlaceInFront(_pauseRoot, 1.8f, 0.42f);
            _pauseRoot.SetActive(true);
            return;
        }
        // 转头太多就重新摆到正前方
        Transform eye = _rig.centerEyeAnchor;
        if (eye != null)
        {
            Vector3 fwd = eye.forward; fwd.y = 0f;
            if (fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _pauseRoot.transform.forward) > 45f)
                PlaceInFront(_pauseRoot, 1.8f, 0.42f);
        }
    }

    // 休息阶段的提示：倒计时（phase_duration_s − phase_elapsed_s，两次轮询之间按本机时间往下数）、
    // 最后 10 秒提示戴好头显；休息中被暂停（休息结束时的在线检查没过 / 实验员暂停）提示等实验员继续
    private string BreakText()
    {
        var st = _st;
        if (st != null && st.paused)
            return L("请戴好头显，等待实验员继续", "ヘッドセットを装着して、実験者の再開をお待ちください",
                     "Please put the headset on and wait for the experimenter");
        if (st == null || st.phase_duration_s <= 0f)
            return L("休息一下\n可以闭眼放松，稍后继续", "少し休憩しましょう\n目を閉じてリラックスしてください",
                     "Take a short break\nYou can close your eyes");
        float since = _stAt >= 0f ? Time.realtimeSinceStartup - _stAt : 0f;
        float rem = st.phase_duration_s - st.phase_elapsed_s - since;
        if (rem <= 10f)
            return L("即将继续，请戴好头显、注视前方", "まもなく再開します。ヘッドセットを装着して正面を見てください",
                     "Resuming soon. Put the headset on and look straight ahead");
        int sec = Mathf.CeilToInt(rem);
        string mmss = (sec / 60).ToString(Inv) + ":" + (sec % 60).ToString("00", Inv);
        return L($"休息一下  剩余 {mmss}\n可以闭眼放松", $"休憩中  残り {mmss}\n目を閉じてリラックスしてください",
                 $"Take a short break  {mmss} left\nYou can close your eyes");
    }

    private void UpdateBreakText()
    {
        if (!_active || _st == null || _st.phase != "break" || _fixRoot == null || !_fixRoot.activeSelf) return;
        if (Time.realtimeSinceStartup < _breakNextRefresh) return;
        _breakNextRefresh = Time.realtimeSinceStartup + 0.2f;
        ShowFixation(true, BreakText());
    }

    // 空闲状态卡（约定 §1.6）：mode=idle 或连不上后端时显示在正前方，实验开始后隐藏
    private void BuildIdleCard()
    {
        _idleRoot = new GameObject("StimPlayerIdleCard");
        var c = _idleRoot.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = _eyeCamera;
        var r = _idleRoot.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(1200, 520);
        _idleRoot.transform.localScale = Vector3.one * (0.9f / 1200f);   // 0.9 m 宽

        var bg = new GameObject("Bg");
        bg.transform.SetParent(r, false);
        var bgr = bg.AddComponent<RectTransform>();
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;
        var bgi = bg.AddComponent<Image>();
        ModernUI.Round(bgi, 36f);
        bgi.color = new Color(0.06f, 0.07f, 0.09f, 0.85f);
        bgi.raycastTarget = false;

        _idleTitle = StimUi.MakeText(r, "", 54, new Vector2(0, 190), new Vector2(1120, 90), Color.white);
        _idleBody = StimUi.MakeText(r, "", 34, new Vector2(0, -50), new Vector2(1120, 380), new Color(0.85f, 0.88f, 0.95f),
                                    TextAnchor.UpperLeft);
        _idleRoot.SetActive(false);
    }

    private void ShowIdleCard(bool show)
    {
        if (_idleRoot == null) return;
        if (show && !_idleRoot.activeSelf) PlaceInFront(_idleRoot, 1.6f, -0.05f);
        if (_idleRoot.activeSelf != show) _idleRoot.SetActive(show);
    }

    private void UpdateIdleCard()
    {
        if (_idleRoot == null || _rig == null) return;
        bool show = !_active;
        ShowIdleCard(show);
        if (!show) return;

        // 转头太多就重新摆到正前方
        Transform eye = _rig.centerEyeAnchor;
        if (eye != null)
        {
            Vector3 fwd = eye.forward; fwd.y = 0f;
            if (fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _idleRoot.transform.forward) > 45f)
                PlaceInFront(_idleRoot, 1.6f, -0.05f);
        }

        if (Time.realtimeSinceStartup < _idleNextRefresh) return;
        _idleNextRefresh = Time.realtimeSinceStartup + 0.5f;

        string url = BackendConfig.BaseUrl;
        string tr = BackendConfig.Transport;
        var sb = new StringBuilder(256);
        if (BackendConnected)
        {
            _idleTitle.text = L("等待实验开始", "実験開始を待っています", "Waiting for the experiment to start");
            sb.Append(L("后端：", "バックエンド：", "Backend: ")).Append(url).Append("（").Append(tr).Append("）")
              .Append(L("  已连接", "  接続済み", "  connected"));
        }
        else
        {
            bool starting = _lastPollOkAt < 0f && Time.realtimeSinceStartup < 5f;
            _idleTitle.text = starting ? L("正在连接后端…", "バックエンドに接続中…", "Connecting to backend…")
                                       : L("后端未连接：", "バックエンド未接続：", "Backend not connected: ") + url;
            sb.Append(L("后端：", "バックエンド：", "Backend: ")).Append(url).Append("（").Append(tr).Append("）");
            if (!string.IsNullOrEmpty(_lastPollError)) sb.Append("\n  ").Append(_lastPollError);
            sb.Append('\n').Append(tr == "usb"
                ? L("  请检查 USB 线、adb reverse tcp:9500 tcp:9500、start.bat",
                    "  USB ケーブル・adb reverse tcp:9500 tcp:9500・start.bat を確認してください",
                    "  Check the USB cable, adb reverse tcp:9500 tcp:9500 and start.bat")
                : L("  请检查 Wi-Fi 与服务器上的 start.bat",
                    "  Wi-Fi とサーバーの start.bat を確認してください",
                    "  Check Wi-Fi and start.bat on the server"));
        }

        sb.Append('\n').Append("FEA：");
        float hz = FeaHz;
        string src = FtSrcName;
        if (src == "visual") sb.Append(L("正常", "正常", "OK")).Append(' ').Append(hz.ToString("0", Inv)).Append(" Hz");
        else if (src == "audio") sb.Append(L("音频驱动（不可用，请检查面部追踪设置）", "音声駆動（使用不可。顔トラッキング設定を確認）",
                                             "audio-driven (unusable, check face tracking settings)"));
        else sb.Append(L("无数据（请戴好头显）", "データなし（ヘッドセットを正しく装着してください）", "no data (put the headset on)"));
        if (FeaBacklog > 0 || _feaDropped > 0)
            sb.Append(L("  积压 ", "  未送信 ", "  backlog ")).Append(FeaBacklog)
              .Append(L("  丢弃 ", "  破棄 ", "  dropped ")).Append(_feaDropped);

        sb.Append('\n').Append(L("权限：面部追踪 ", "権限：顔トラッキング ", "Permissions: face ")).Append(FacePerm ? "○" : "×")
          .Append(L("  眼动追踪 ", "  視線トラッキング ", "  eye ")).Append(EyePerm ? "○" : "×");
        sb.Append('\n').Append(L("对时：", "時刻同期：", "Clock: "))
          .Append(_clockKnown ? _clockOffset.ToString(Inv) + " ms" : L("未知", "未取得", "unknown"));
        sb.Append('\n').Append("v").Append(Application.version).Append("  ID ").Append(InstanceId);
        _idleBody.text = sb.ToString();
    }

    private void PlaceInFront(GameObject go, float dist, float yOffset)
    {
        Transform eye = _rig.centerEyeAnchor;
        Vector3 fwd = eye.forward; fwd.y = 0f;
        if (fwd.sqrMagnitude < 1e-4f) fwd = Vector3.forward;
        fwd.Normalize();
        go.transform.position = eye.position + fwd * dist + Vector3.up * yOffset;
        go.transform.rotation = Quaternion.LookRotation(fwd, Vector3.up);
    }

    private void ShowFixation(bool show, string text)
    {
        if (_fixRoot == null) return;
        if (show)
        {
            _fixText.text = text;
            _fixText.fontSize = text == "+" ? 160 : 64;
            if (!_fixRoot.activeSelf) PlaceInFront(_fixRoot, 2.0f, 0f);
        }
        _fixRoot.SetActive(show);
    }

    private void HideRating() => _rating?.Hide();

    private void Update()
    {
        HandlePermissionGrants();
        SampleFea();
        _rating?.Tick();
        if (_rig == null && Time.realtimeSinceStartup >= _nextRigSearch)
        {
            _nextRigSearch = Time.realtimeSinceStartup + 0.5f;
            EnsureRig();
        }
        UpdateIdleCard();
        UpdateFocusReport();
        UpdateBreakText();
        UpdatePauseNote();
    }

    private void OnDestroy()
    {
        BackendConfig.Changed -= OnBackendChanged;
        OVRPermissionsRequester.PermissionGranted -= OnPermissionGranted;
        OVRManager.InputFocusLost -= OnXrStateChanged;
        OVRManager.InputFocusAcquired -= OnXrStateChanged;
        OVRManager.HMDMounted -= OnXrStateChanged;
        OVRManager.HMDUnmounted -= OnXrStateChanged;
        _cur?.End();
        _preJob?.p?.End();
    }
}
