// StimulusPlayer.cs
// 刺激库播放器：照后端 /api/stimlib/playback 的状态在头显里呈现刺激（后端 use_stimlib/playback.py）。
// 跨组件约定见 Docs/采集链路真机化_接口约定_2026-11-22.md §1（字段名、行下标、状态字段都以它为准）。
//
// **不需要挂到任何 GameObject**：用 [RuntimeInitializeOnLoadMethod] 自动实例化。
// 空闲（mode=idle）时不碰天空盒，只在正前方显示一张小状态卡（等待实验开始 + 后端 / blendshape / 权限状态）；
// 网页一开始播放就接管天空盒并隐藏状态卡，停止后还原。
//
// 启动时（AppMode.CollectionOnly = true，默认）：
//   - 禁用场景里的 VREmotionSelectionUI / QuestProFaceCapture（连同激光、面板、/api/fea 单帧推流、A 键写 JSON），
//     VRStimulusControlPanel 不再自动实例化；HeadsetViewStreamer 保留；
//   - OVRPermissionsRequester.Request(FaceTracking, EyeTracking)，授权后重新启用 OVRFaceExpressions / OVREyeGaze
//     （它们在没权限时会把自己 disable 掉）；运行中用 adb pm grant 授权的，每秒检查一次也会补上；
//   - 追踪原点设为 FloorLevel（场景刺激的地面在真实地面上）；显示刷新率能设 90 Hz 就设 90。
//
// 本脚本只管：轮询后端、对时、blendshape 采集上传、状态回报、阶段分发、注视 / 表演 / 休息 / 结束提示、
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
//   instructions          （规格 v3 §K2）指导语卡片 InfoCard，5 页：扳机 / A 下一页，B / X 短按上一页；
//                         最后一页扳机（或 A）→ 打点 instructions_done（detail pages=<n>），卡片显示「まもなく始まります」，
//                         10 秒后后端仍停在本阶段就允许再按一次。暂停中不响应翻页
//   posed_intro           表演校准说明卡片 + 倒计时
//   posed_ready / posed / posed_relax   表演校准：「次は X の表情です／準備してください」→「X の表情をつくり、
//                         そのまま保ってください」+ 下方小字「i / n ・ あと N 秒」→「表情を戻して、楽にしてください」
//   rest / break          静息（「+」+ 上方说明）/ 休息提示 + 倒计时（phase_duration_s − phase_elapsed_s，两次轮询之间
//                         按本机时间往下数），最后 10 秒提示戴好头显、注视前方；休息中被暂停提示等实验员。
//                         两者下方都有一行小字「気分が悪くなったら B ボタンを長押ししてください」（§K3）
//   fixation              upcoming.trial_class = practice / closing 时「+」上方显示「練習」/「最後に、リラックスできる映像を…」
//   done                  灰色全景 + 结束语：state.end_status = stopped / error →「実験を中止しました…」，其余 →「実験は終了しました…」
// 正式实验（mode=sequence）被暂停时，正前方偏上显示一行字「已暂停，请稍候」（注视点上方约 +6°；
// 自评面板 / 说明卡片在时摆到它们上沿之上，不挡面板）。
// 受试者暂停（§B4）：sequence 模式下任何阶段长按 B 或 Y ≥ 1.5 秒 → 打点 subject_pause（detail hold_ms=<n> btn=B|Y），
//   并立即在本地把暂停提示换成「一時停止しました。実験者がまいります。」（不等后端）；后端确认暂停后按
//   state.paused && auto_pause_reason == subject_request 显示同一句，操作员继续后收起（后端 10 秒内一直没暂停也收起）。
//   已暂停（其它原因）时长按照样打点：后端把原因升级为 subject_request（规格 A6）。
// 受试者看到的文字默认日语（研究在日本做）；后端 playback 状态的 lang = zh / en 时切换。
// 语音提示（2026-12-03，VoiceGuide；后端 state.voice = protocol.headset_voice，只在 sequence 模式）：把上面的指导语 /
//   阶段提示念出来（VOICEVOX 离线合成的 Resources/Voice/ja/*.wav；zh / en 没有音频，不念）。念什么、什么时候念见
//   VoiceFor：指导语每翻到一页念该页（缺手柄时先念「コントローラーを手に取り…」）；posed_intro / posed_ready（「次は X の
//   表情です。準備してください」）/ posed（只念开始信号「どうぞ」，不占 hold）/ posed_relax；静息、休息开始 / 最后 10 秒 /
//   延长；练习 / 结束刺激的注视说明；本场第一次自评与练习自评的标题；暂停提示条每次出现念一次；结束语。
//   刺激 / 恢复阶段不念，进入它们时停掉正在念的。每段语音打点 voice（detail key=a+b dur_ms=N phase=P），数据脚本
//   把语音播放区间从静息 / 注视基线里去掉（capture_io.voice_intervals）。头显没戴着（UserPresent = false）时先不念，
//   戴上时那个场合还在就念。
// 单人模式（2026-12-03，state.solo；没有实验员在场，约定 §2.16）：
//   - 指导语第 4 页、暂停提示、休息延长、结束语换成「自己继续 / 自己摘下头显」的说法（文字与语音 *_solo）；
//   - 暂停中长按扳机或 A ≥ 1.5 秒（只认暂停之后按下的）→ 打点 subject_resume，本地显示「再開します…」；
//     后端按「继续」守卫继续（仍报没戴 / 失焦时拒绝，5 秒后可以再按）。暂停中评分面板不接受点击（RatingPanel.InputBlocked）；
//   - 读完指导语后后端核对佩戴（state.solo_gate = 没通过的项）：指导语卡片换成「開始前の確認」，按 SoloGateKey 告诉
//     受试者该做什么（戴好 / 调整位置 / 打开面部追踪 / 拿起手柄），并念 solo_gate_fit / ctrl_pickup / solo_gate_wait。
// 连接设置（规格 v3 §P2；2026-11-26 起只用 USB）：空闲卡片上的「接続設定」按钮打开 ConnectionPanel（只有「USB（PC 経由）」，
//   测 /health 与 /m1web.json 通了才切换 BackendConfig）；只在空闲时可用，实验一开始（Takeover）就关掉。
//   状态回报 transport / conn_mode 真机上恒为 usb（Wi-Fi 的 server / lan 方式与 UDP 9599 信标已去掉）。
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
//   规格 v3 §C：ctrl_r / ctrl_l（OVRInput.IsControllerConnected）、ctrl_r_batt / ctrl_l_batt（0–100；没连 / 取不到
//     ——OpenXR 下该 API 恒返回 0——为 null）、os_version、device_model、build_rev（Resources/build_info.json 的
//     git_rev，dirty 时加 -dirty；M1Build 打包时写）、fea_sensor_hz（最近 5 秒 sdk_ms 去重后的更新率）。
// 打点事件（场景惊吓、片段播完、视频卡顿 / 循环 / 出错）由 EventReporter 每 0.5 秒批量 POST /api/stimlib/events。
//
// blendshape（约定 §1.4）：**每帧**（Update）采一行，ValidExpressions 为 false 的帧不记。每行是 84 个元素的 JSON 数组：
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
//   - 超时 = 8 秒 + 每 100 行 1 秒（封顶 30 秒）；在连接设置面板上换地址时在途批次直接中止，下一秒走新地址重发。
// 换后端地址（只有连接设置面板会换；2026-11-26 起没有 failover）：旧地址上的在途 blendshape 批次、状态回报、
// 刺激下载会被中止并改走新地址。USB 隧道断了不切换，等 quest.ps1 watch 重建，数据留在积压队列。
// 暂停（OnApplicationPause(true)，摘下头显休眠等）时当场尽力发一次 app_paused = true 的状态回报。
// 时钟：每次轮询记往返时间，服务器在响应里带 server_ms；取最近 20 次中往返最短那次估计
// 偏移 = server_ms − (发出+收到)/2，随 blendshape 一起上传，后端据此把每帧换算到服务器时钟，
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
    [Tooltip("语音提示的音量（0–1，再乘头显系统音量）")]
    public float voiceVolume = 1.0f;
    public float panelDistance = 2.0f;
    public float panelWidth = 2.2f;

    private string Base => BackendConfig.BaseUrl;
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

    // ── 后端状态（JsonUtility：null 的嵌套对象会变成字段全空的实例，用 id 判空）──
    [System.Serializable] private class SeekInfo { public float pos_s; public int ver; }
    // run.settings 是开始时的 protocol 快照；这里只取指导语要用的几个（旧后端没有的字段保持缺省）
    [System.Serializable] private class RunSettings { public int break_every; public int posed_reps; public string[] practice_ids; public float stimulus_s; }
    [System.Serializable]
    private class RunInfo
    {
        public string run_id; public int index; public int total;
        public float est_expected_s;      // 预计总时长（秒）：指导语第 1 页「全体でおよそ N 分」
        public int n_practice;            // 规格 A2：练习试次数（没有该字段 = 0：指导语不提练习）
        public int n_closing;             // 规格 A2：结束（情绪恢复）刺激数（没有该字段 = 0：不显示「最後に、リラックスできる映像…」）
        public string purpose;            // formal / pilot / norming（有就用：norming 不做表演校准）
        public long ended_ms;             // 结束的服务器时刻（0 = 还没结束 / 旧后端）：单人模式结束画面何时回到空闲卡片
        public RunSettings settings;
    }
    [System.Serializable] private class Cue { public string emotion; public int rep; public int i; public int n; }
    // va_points / intensity_points：自评档数（2026-12-03 起默认 5 / 3）；旧后端没有这两个字段 → 0 → 面板按 9 / 5
    // ask_arousal / rating_after_s（2026-12-04）：不问唤醒度时面板只有不快－快 / 情绪 / 强度；rating_after_s > 0 = 边看边评：
    // 刺激呈现这么多秒后评分面板叠在仍在播放的画面上，评分阶段也不撤画面。旧后端没有这两个字段 → 问唤醒度、看完再评
    [System.Serializable] private class RatingOpts
    {
        public bool require_label7; public bool ask_intensity; public int va_points; public int intensity_points;
        public bool ask_arousal = true; public float rating_after_s;
        public bool allow_neutral = true;    // 情绪一行给不给「特になし」（2026-12-04；旧后端不发 = 给）
    }
    [System.Serializable]
    private class PbState
    {
        public int version; public string mode; public string phase; public StimSpec stimulus; public bool paused;
        public SeekInfo seek; public bool waiting_headset; public string lang; public StimSpec[] prefetch; public RunInfo run;
        public long server_ms; public Cue cue; public RatingOpts rating_opts; public StimSpec upcoming;
        public float phase_duration_s;    // 本阶段设定时长（秒）；null / 0 = 无固定时长
        public float phase_elapsed_s;     // 本阶段已进行（秒，不含暂停）
        public string auto_pause_reason;  // subject_request / user_absent / app_unfocused / …（规格 A6）
        public string end_status;         // done / stopped / error / ""（规格 A2：stopped / error 也进 done 阶段）
        public string end_reason;         // stopped 时的停止原因；participant_request = 受试者自己退出（2026-12-04）
        public bool voice;                // 语音提示开关（protocol.headset_voice，开始时锁定；旧后端没有该字段 = 不念）
        public long phase_started_ms;     // 本阶段开始的服务器时刻：区分同名阶段的两次出现（语音每次出现念一次）
        public bool solo;                 // 单人模式（没有实验员在场，2026-12-03）：换掉等实验员的说法，暂停中长按扳机 / A 继续
        public string[] solo_gate;        // 单人模式读完指导语后的佩戴核对还没通过的项（空 / 没有 = 没在核对）
    }

    [System.Serializable] private class BuildInfo { public string git_rev; public bool dirty; public long built_ms; }

    // ── blendshape 采集 ──
    private struct FeaRow { public long ms; public string json; }
    private class FeaBatch { public string id; public int count; public string json; }

    private const int FeaBacklogMax = 10800;          // 120 秒 × 90 Hz：上传失败 / 时钟未知时最多积压这么多行
    private const int FeaBatchMax = 1200;             // 一批最多这么多行（积压补传时每批约 13 秒）
    private const int FeaPostTimeoutMaxSec = 30;      // blendshape 上传超时：8 秒 + 每 100 行 1 秒，封顶 30 秒

    /// <summary>blendshape 批次上传超时（秒）：平时约 90 行的批次 9 秒，积压补传的 1200 行批次 20 秒。</summary>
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
    private readonly Queue<float> _sensorTimes = new Queue<float>();   // sdk_ms 变化的时刻（fea_sensor_hz）
    private double _lastSdkMs = double.NaN;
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
    private long _lastRttMs = -1;                     // 最近一次成功轮询的往返时间（连接设置面板显示）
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
    private string _lang = "ja";         // 研究在日本做：第一次连上后端之前（空闲卡）也用日语
    private string _curId = "";          // 正在呈现（或正在加载）的刺激
    // 全景正中（+Z）在世界里的朝向（yaw，度）与它属于哪个刺激：FaceSubject 在开始呈现时按头部朝向定下。
    // 这个试次的评分面板固定摆在这个方向（2026-12-04），收起媒体（灰屏评分）后也沿用
    private float _frontYaw = float.NaN;
    private string _frontFor = "";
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
    private Text _fixText, _fixHint, _fixFoot;
    private const int MsgFontSize = 60;  // 注视画布上的提示语（2.0 m、0.001 m/单位 → em ≈ 1.7°）
    private const int FootFontSize = 44; // 注视画布下方的小字（B 长押提示、表演校准进度）≈ 1.26°
    private int _pauseSpot = -1;         // 暂停提示当前位置：0 注视点上方 / 1 静息基线说明上方 / 2 自评面板上方 / 3 说明卡片上方
    private InfoCard _card;              // 指导语 / 表演校准说明卡片
    private float _cardNextRefresh;

    // ── 指导语（instructions 阶段，规格 v3 §K2）──
    private int _instrPage;
    private string _instrRun = "";       // 当前页码属于哪一场（run_id）：换场重新从第 1 页开始
    private float _instrPageAt;          // 本页出现的时刻：0.4 秒内的按键不算（防止一按翻两页 / 误触开始）
    private float _instrSentAt = -1f;    // 已打点 instructions_done 的时刻（-1 = 没有）
    private const float InstrMinDwell = 0.4f, InstrResendAfter = 10f;

    // ── 受试者暂停（长按 B / Y，规格 v3 §B4）──
    private const float SubjectHoldSec = 1.5f, ShortPressSec = 0.8f, SubjectLatchMaxSec = 10f;
    private float _holdBAt = -1f, _holdYAt = -1f;    // 按下的时刻（-1 = 没按着）
    private bool _holdFired;                          // 本次按住已经触发过暂停（松开时不再算「短按返回」）
    private float _subjPauseAt = -1f;                 // 本地已发出 subject_pause 的时刻（-1 = 没有）
    private bool _subjPauseSeenPaused;                // 发出之后见过后端 paused = true
    // 单人模式：暂停中长按扳机 / A ≥ 1.5 秒 → 打点 subject_resume（后端按「继续」守卫继续）
    private const float ResumeLatchSec = 5f;          // 发出后 5 秒后端仍在暂停（守卫拒绝 / 打点丢了）：收起「再開します…」，可以再按
    private bool _resumeHeld;                         // 扳机 / A 正按着
    private float _holdResumeAt = -1f;                // 这次按下的时刻（只认暂停中按下的；-1 = 不计时）
    private float _resumeReqAt = -1f;                 // 本地已发出 subject_resume 的时刻（-1 = 没有）
    private RatingPanel _rating;
    private QuitPanel _quit;                          // 受试者中途退出的确认框 + 暂停提示条旁的「実験をやめる」（2026-12-04）
    private GameObject _idleRoot;
    private Text _idleTitle, _idleBody;
    private float _idleNextRefresh;
    private GameObject _pauseRoot;       // 正式实验被暂停时的小字提示
    private Text _pauseText;
    private int _pauseNoteKind;          // 暂停提示条当前显示的是哪句：0 没显示 / 1「一時停止中」/ 2 受试者请求的暂停
    private int _pauseEpisode;           // 暂停提示条第几次出现（语音每次出现念一次）
    private float _breakNextRefresh;

    // ── 语音提示（VoiceGuide）──
    private VoiceGuide _voice;
    private string _voiceId = "";        // 最近一次决定的语音场合（VoiceFor 的返回值）；变了才念 / 停
    private string _voiceRun = "";       // _voiceOnce / _voiceRatingRun 属于哪一场
    private string _voiceRatingRun = ""; // 已念过「第一次自评」说明的那一场（run_id）
    private readonly HashSet<string> _voiceOnce = new HashSet<string>();   // 休息的各段提示：每次休息每段只念一次
    private readonly List<string> _voiceKeys = new List<string>(8);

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
        _voice = new VoiceGuide(gameObject, voiceVolume);
        _lastUserPresent = UserPresent;
        _gray = new Texture2D(4, 2, TextureFormat.RGB24, false);
        SetGrayLevel(grayLevel);

        Debug.Log($"[StimPlayer] 启动 app_version={Application.version} build_rev={BuildRev} instance_id={InstanceId} "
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

    // ── blendshape 采集 ────────────────────────────────────────────────────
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
    /// 按约定 §1.4 的固定下标拼一行 blendshape（84 个元素的 JSON 数组），写进 sb（先清空）。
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
        if (!double.IsNaN(sdkMs) && sdkMs != _lastSdkMs)      // 传感器真正更新的帧（渲染帧率可能高于追踪帧率）
        {
            _lastSdkMs = sdkMs;
            _sensorTimes.Enqueue(_feaLastValidAt);
        }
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
            Debug.LogWarning($"[StimPlayer] blendshape 积压超过 {FeaBacklogMax} 行（约 120 秒），丢弃最旧的行，累计丢弃 {_feaDropped}");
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

    /// <summary>最近 5 秒面部追踪数据（sdk_ms 去重）的实际更新率（Hz）。</summary>
    private float SensorHz
    {
        get
        {
            float cut = Time.realtimeSinceStartup - FeaRateWindow;
            while (_sensorTimes.Count > 0 && _sensorTimes.Peek() < cut) _sensorTimes.Dequeue();
            return _sensorTimes.Count / FeaRateWindow;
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

    // 墙钟跳变检测（审查 2026-11-26）：NowMs() 用的是系统墙钟，Android 按网络 / NTP 校时会让它突然跳一段。
    // 跳变前的往返样本仍可能是「往返最短」的那个，旧偏移会沿用到它被挤出队列（20 次轮询 ≈ 6–8 s），
    // 这期间上传的 blendshape 行整体错位；轮询途中往回跳还会得到负的往返时间、永远胜出。
    private double _syncMono = -1;
    private long _syncWall;

    private void UpdateClock(long t0, long t1, long serverMs)
    {
        if (serverMs <= 0) return;
        if (t1 < t0 || t1 - t0 > 10000) return;          // 轮询途中墙钟往回跳 / 异常往返：样本作废
        double mono = Time.realtimeSinceStartupAsDouble;
        if (_syncMono >= 0)
        {
            double drift = (t1 - _syncWall) - (mono - _syncMono) * 1000.0;
            if (drift > 250 || drift < -250)
            {
                Debug.LogWarning($"[StimPlayer] 系统时钟跳变约 {drift:F0} ms：丢弃旧的对时样本，重新估计时钟偏移");
                _sync.Clear();
                _syncMono = mono;
                _syncWall = t1;
                return;                                  // 这一次往返可能跨过了跳变：本样本也不用，下次轮询重新开始
            }
        }
        _syncMono = mono;
        _syncWall = t1;
        _sync.Enqueue(new[] { t1 - t0, serverMs - (t0 + t1) / 2 });
        while (_sync.Count > 20) _sync.Dequeue();
        long bestRtt = long.MaxValue;
        foreach (var s in _sync) if (s[0] < bestRtt) { bestRtt = s[0]; _clockOffset = s[1]; }
        _clockKnown = true;
    }

    // 换了后端地址：往返时间样本作废（偏移沿用到新样本进来为止，通常同一台服务器）。
    // 旧地址失效（failover）时，还在旧地址上等的请求不会自己改道：中止能安全重发的那些——
    // blendshape 批次（同一 batch_id 下一秒走新地址重发）、状态回报（快照）、正在进行的刺激下载（AssetCache 走新地址重下）。
    // 事件 / 自评不中止：它们不保证幂等，等自己的 8 秒超时后再重试。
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

    // 进入暂停（摘下头显休眠等）时当场尽力发一次 app_paused = true 的回报：协程要等恢复才会再跑，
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
        }
    }

    private void OnApplicationFocus(bool focus)
    {
        _reportReq = true;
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
#if UNITY_EDITOR
        if (_snapEye != null) return true;      // 编辑器截图：替身眼睛，UI 已由 EditorSnapshotInit 建好
#endif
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
                    if (url == Base)
                    {
                        UpdateClock(t0, t1, st.server_ms);   // 切换地址前发出的请求不进对时样本
                        _lastRttMs = t1 - t0;
                    }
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

    // 单人模式结束后（2026-12-03）：结束画面停 SoloDoneHoldSec 秒后回到空闲卡片，下一位能直接在头显里「実験を開始」。
    // 后端结束后一直停在 mode=idle / phase=done（下一场开始才清），所以这里自己计时：优先用服务器时刻
    // （server_ms − run.ended_ms，App 重启也不重算），旧后端没有 ended_ms 时用本机第一次看到这一场结束的时刻。
    // 实验员模式不放：结束文字「実験者がまいります」一直留着，等实验员来。
    private const float SoloDoneHoldSec = 60f;
    private string _doneRun = "";
    private float _doneSeenAt = -1f;

    private bool SoloDoneExpired(PbState st)
    {
        if (st.phase != "done" || !st.solo) return false;
        string rid = st.run != null ? st.run.run_id ?? "" : "";
        if (rid != _doneRun || _doneSeenAt < 0f) { _doneRun = rid; _doneSeenAt = Time.realtimeSinceStartup; }
        if (st.run != null && st.run.ended_ms > 0 && st.server_ms > 0)
            return st.server_ms - st.run.ended_ms >= (long)(SoloDoneHoldSec * 1000f);
        return Time.realtimeSinceStartup - _doneSeenAt >= SoloDoneHoldSec;
    }

    private static string RatingKey(PbState st) =>
        (Has(st.stimulus) ? st.stimulus.id : "") + "#" + (st.run != null ? st.run.index : -1);

    private void Apply(PbState st)
    {
        _st = st;
        _stAt = Time.realtimeSinceStartup;
        if (!string.IsNullOrEmpty(st.lang)) _lang = st.lang;
        // 换了试次（刺激 / 序号变了）才清：边看边评时提交后刺激阶段还会再轮询到一两次，不能清掉又把面板弹出来
        if (RatingKey(st) != _ratedKey) _ratedKey = "";
        UpdateSubjectLatch(st);
        if (_resumeReqAt >= 0f && (!st.paused || st.mode != "sequence"
                                   || Time.realtimeSinceStartup - _resumeReqAt > ResumeLatchSec))
            _resumeReqAt = -1f;
        // 单人模式暂停中：扳机 / A 是「继续」，评分面板不接受点击
        if (_rating != null) _rating.InputBlocked = st.solo && st.paused && st.mode == "sequence";

        if (st.mode == "idle" && (st.phase == "idle" || string.IsNullOrEmpty(st.phase) || SoloDoneExpired(st)))
        {
            Release();
            MarkApplied(st);
            return;
        }
        if (!EnsureRig()) return;
        Takeover();
        if (st.phase != "instructions" && st.phase != "posed_intro") HideCard();

        switch (st.phase)
        {
            case "instructions":                // 规格 v3 §K2：指导语卡片（页码 / 翻页在 UpdateSubjectInput）
                StopMedia();
                DropPrepared();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(false, "");
                {
                    string runId = st.run != null ? st.run.run_id ?? "" : "";
                    if (_phaseSeen != "instructions" || runId != _instrRun)
                    {
                        _instrRun = runId;
                        _instrPage = 0;
                        _instrSentAt = -1f;
                        _instrPageAt = Time.realtimeSinceStartup;
                    }
                }
                RefreshCard();
                break;
            case "posed_intro":                 // 表演校准说明卡片 + 倒计时
                StopMedia();
                DropPrepared();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(false, "");
                RefreshCard();
                break;
            case "posed_ready":                 // 下一个表情 +「準備してください」
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, PosedReadyText(st.cue), null, PosedFoot(st, false));
                break;
            case "stimulus":
                // 边看边评：面板由 UpdateEarlyRating 每帧按已呈现时长亮出，这里不撤（每次轮询都会走到这里）
                if (!EarlyRating(st)) HideRating();   // 注视点 / 「加载中」提示由 LoadAndShow 自己管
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
            {
                // 边看边评（2026-12-04）：画面不撤，评分面板留在仍在播放的刺激上（到 stimulus_s 还没评才会进这个阶段）
                bool keep = EarlyRating(st) && st.stimulus.id == _curId && !_loading;
                if (!keep)
                {
                    StopMedia();
                    SetGrayLevel(_lastLuma >= 0 ? _lastLuma : grayLevel);
                    SetSky(_gray);
                }
                ShowFixation(false, "");
                if (RatingKey(st) == _ratedKey) { HideRating(); break; }   // 刚提交成功，迟到的旧回包：不再弹面板（C5）
                ShowRatingPanel(st);
                break;
            }
            case "done":                        // 规格 v3 §K4：按 end_status 显示结束 / 中止
                StopMedia();
                DropPrepared();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, EndText(st.end_status));
                break;
            case "posed":                       // 表演校准：提示做某类表情（下方小字：进度 + 倒计时，Update 里刷新）
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, PosedText(st.cue), null, PosedFoot(st, true));
                break;
            case "posed_relax":
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, L("放松表情，休息一下", "表情を戻して、楽にしてください", "Relax your face"));
                break;
            case "break":
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, BreakText(), null, UnwellText);   // 倒计时在 Update 里每 0.2 秒刷新
                break;
            case "rest":                        // 静息基线（整场开头 / 结束静息 / 暂停后重新取基线）
                StopMedia();
                SetGrayLevel(grayLevel);
                SetSky(_gray);
                HideRating();
                // 「+」与试次注视点完全相同（同一位置、同一字号），说明文字单独放在它上方，B 长押提示在下方；
                // 说明写明要看多久并倒数（RestHint，Update 里每 0.2 秒刷新）
                ShowFixation(true, "+", RestHint(), UnwellText);
                break;
            default:   // fixation / recovery / rating_done
                StopMedia();
                string caption = null;
                if (st.phase == "fixation")
                {
                    SetGrayLevel(LumaFor(st.upcoming));
                    PrepareUpcoming(st.upcoming);
                    caption = TrialCaption(st.upcoming);
                }
                else if (st.phase == "recovery" || st.phase == "rating_done") SetGrayLevel(_lastLuma >= 0 ? _lastLuma : grayLevel);
                SetSky(_gray);
                HideRating();
                ShowFixation(true, "+", caption);
                break;
        }
        // 阶段生效打点（审查 2026-11-26）：后端只知道自己进入阶段的时刻，头显下一次轮询（WAN 下常晚 0.15–0.4 s，
        // 网络卡顿时可到 3 s）才真正切换画面。表演提示的起点据此校正（capture_io.posed_rows）；不是刺激事件
        // （prepare_trial_dataset / analyze_yield 的 NON_STIM_EVENTS 里有它）。
        // 表演 hold 换下一个表情时版本号也会变：极短的 posed_relax 没被轮询到时阶段名不变，照样打点
        if (_events != null && (st.phase != _phaseSeen || (st.phase == "posed" && st.version != _versionSeen)))
            _events.Add(Has(st.stimulus) ? st.stimulus.id : "", "phase_applied", st.phase + " v=" + st.version,
                        StimNet.NowMs());
        MarkApplied(st);
    }

    // 注视阶段「+」上方的说明（规格 v3 §A2）：练习试次「練習」，情绪恢复刺激「最後に、リラックスできる映像を…」。
    // 后者是对受试者的承诺：只在本场确实有结束刺激（state.run.n_closing > 0，没有该字段按 0）时说
    private string TrialCaption(StimSpec up)
    {
        if (!Has(up)) return null;
        if (up.trial_class == "practice") return L("练习", "練習", "Practice");
        if (up.trial_class == "closing" && _st?.run != null && _st.run.n_closing > 0)
            return L("最后，请观看一段让人放松的影像", "最後に、リラックスできる映像をご覧ください",
                     "Finally, please enjoy a relaxing video");
        return null;
    }

    // 静息 / 休息卡下方一行（规格 v3 §K3）
    private string UnwellText => L("如感不适，请长按 B 键", "気分が悪くなったら B ボタンを長押ししてください",
                                   "If you feel unwell, press and hold the B button");

    // 结束语（规格 v3 §K4）：stopped / error = 中止；done / ""（旧后端）= 正常结束
    private bool QuitEnded(string endStatus) => endStatus == "stopped" && _st != null && _st.end_reason == "participant_request";

    private string EndText(string endStatus)
    {
        if (QuitEnded(endStatus))               // 受试者自己按了「実験をやめる」（2026-12-04）
            return _st.solo
                ? L("实验已结束。\n感谢您的配合。\n请摘下头显。", "実験を終了しました。\nご協力ありがとうございました。\nヘッドセットを外してください。",
                    "The experiment has ended.\nThank you for taking part.\nPlease take off the headset.")
                : L("实验已结束。\n感谢您的配合。\n请稍候，实验员马上过来。",
                    "実験を終了しました。\nご協力ありがとうございました。\nそのままお待ちください。\n実験者がまいります。",
                    "The experiment has ended.\nThank you for taking part.\nPlease wait; the experimenter is coming.");
        if (_st != null && _st.solo)            // 单人模式：没有实验员会来，请他自己摘下头显
        {
            if (endStatus == "stopped" || endStatus == "error")
                return L("实验已中止。\n请摘下头显。", "実験を中止しました。\nヘッドセットを外してください。",
                         "The experiment has been stopped.\nPlease take off the headset.");
            return L("实验已结束。\n辛苦了，请摘下头显。", "実験は終了しました。\nお疲れさまでした。\nヘッドセットを外してください。",
                     "The experiment is over.\nThank you! Please take off the headset.");
        }
        if (endStatus == "stopped" || endStatus == "error")
            return L("实验已中止。\n请稍候，实验员马上过来。",
                     "実験を中止しました。\nそのままお待ちください。\n実験者がまいります。",
                     "The experiment has been stopped.\nPlease wait; the experimenter is coming.");
        return L("实验已结束。\n请保持佩戴头显，稍候片刻。",
                 "実験は終了しました。\nヘッドセットをつけたまま、\nそのままお待ちください。",
                 "The experiment is over.\nPlease keep the headset on and wait.");
    }

    // phase_seen / version_seen：头显已经应用的阶段与状态版本
    private void MarkApplied(PbState st)
    {
        _phaseSeen = st.phase ?? "";
        _versionSeen = st.version;
    }

    /// <summary>本场是边看边评（rating_opts.rating_after_s > 0）且这个刺激要评分。</summary>
    private static bool EarlyRating(PbState st) =>
        st != null && st.mode == "sequence" && st.rating_opts != null && st.rating_opts.rating_after_s > 0f
        && Has(st.stimulus) && st.stimulus.RatingMode != "none";

    private void ShowRatingPanel(PbState st)
    {
        if (!Has(st.stimulus) || st.stimulus.RatingMode == "none" || _rating == null) return;
        _ratingKey = RatingKey(st);
        var o = st.rating_opts;
        _rating.Show(st.stimulus.id, st.stimulus.RatingMode,
                     o != null && o.require_label7, o != null && o.ask_intensity,
                     st.stimulus.trial_class == "practice",    // 规格 v3 §K5：练习试次顶部一行提示
                     o != null ? o.va_points : 0, o != null ? o.intensity_points : 0,
                     o == null || o.ask_arousal, o == null || o.allow_neutral,
                     _frontFor == st.stimulus.id ? _frontYaw : float.NaN);   // 固定在全景正前方；不知道时按头部朝向
    }

    // 边看边评：刺激阶段已呈现（不含暂停，轮询之间本地往下数）≥ rating_after_s 后，把评分面板叠在画面上。
    // 只在头显确实在放这个刺激时亮（还在加载 / 等确认时不亮）；提交成功后同一试次不再亮（_ratedKey）
    private void UpdateEarlyRating()
    {
        var st = _st;
        if (st == null || _rating == null || st.phase != "stimulus" || !EarlyRating(st) || st.waiting_headset) return;
        if (RatingKey(st) == _ratedKey) { if (_rating.Visible) HideRating(); return; }
        if (_rating.Visible || st.stimulus.id != _curId || _loading) return;
        float since = !st.paused && _stAt >= 0f ? Time.realtimeSinceStartup - _stAt : 0f;
        if (st.phase_elapsed_s + since < st.rating_opts.rating_after_s) return;
        ShowRatingPanel(st);
    }

    private void OnRatingSubmitted(string stimId)
    {
        if (!string.IsNullOrEmpty(_ratingKey) && _ratingKey.StartsWith(stimId + "#")) _ratedKey = _ratingKey;
    }

    // ── 天空盒接管 / 还原 ──────────────────────────────────────────
    private void Takeover()
    {
        _conn?.Close();                                  // 连接设置只在空闲时可用（规格 v3 §P2）
        _start?.Close();                                 // 头显内开始同上（开始成功后就是从这里关掉的）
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
        _voice?.Preload(_lang);                          // 指导语第一页就要念：先把这一语言的语音全部载入
        Debug.Log("[StimPlayer] 接管天空盒");
    }

    private void Release()
    {
        DropPrepared();
        if (!_active) return;
        _active = false;
        StopMedia();
        HideRating();
        HideCard();
        ShowFixation(false, "");
        _instrRun = "";
        _subjPauseAt = -1f;
        _subjPauseSeenPaused = false;
        _voice?.Stop();
        _voiceId = "";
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
        _frontYaw = yaw;
        _frontFor = _curId;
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
        // 离开刺激（进入别的阶段 / 换下一个刺激 / 播放结束）时连同错误一起清掉：以前保留 "error" 与 _hsError，
        // 下一个试次的注视期、甚至下一场的指导语期间还在回报上一个试次的错误，后端按新的试次号再记一次
        // headset_error（审查 2026-11-26）。该错误在刺激阶段里已经回报过、后端已记事件。
        _hsState = "";
        _hsError = "";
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

    private string LoadingText => L("加载中…", "読み込み中です…", "Loading…");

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

    private string PosedName(Cue c)
    {
        int k = System.Array.IndexOf(StimText.EmotionKeys, c.emotion);
        string[] labels = StimText.PosedLabels(_lang);
        return k >= 0 ? labels[k] : c.emotion;
    }

    // posed（hold）：做这个表情并保持。进度与倒计时在下方小字（PosedFoot）
    private string PosedText(Cue c)
    {
        if (c == null || string.IsNullOrEmpty(c.emotion)) return "+";
        string name = PosedName(c);
        return c.emotion == "neutral"
            ? L("请保持面无表情", "表情をつくらず、\n無表情のまま保ってください", "Keep a neutral face and hold it")
            : L($"请做出「{name}」的表情并保持", $"「{name}」の表情をつくり、\nそのまま保ってください",
                $"Make a \"{name}\" face and hold it");
    }

    // posed_ready（规格 v3 §A2）：下一个是什么表情 +「準備してください」
    private string PosedReadyText(Cue c)
    {
        if (c == null || string.IsNullOrEmpty(c.emotion))
            return L("请准备", "準備してください", "Get ready");
        string name = PosedName(c);
        return c.emotion == "neutral"
            ? L("下一个：面无表情\n请准备", "次は「無表情」です。\n準備してください", "Next: neutral face\nGet ready")
            : L($"下一个：「{name}」\n请准备", $"次は「{name}」の表情です。\n準備してください",
                $"Next: \"{name}\"\nGet ready");
    }

    // 表演校准下方小字：「i / n」，hold 阶段再加「あと N 秒」（暂停时不往下数）
    private string PosedFoot(PbState st, bool countdown)
    {
        var c = st?.cue;
        string prog = c != null && c.n > 0 ? $"{c.i} / {c.n}" : "";
        if (!countdown) return prog;
        float rem = Remaining(st);
        if (float.IsNaN(rem)) return prog;
        int sec = Mathf.Max(1, Mathf.CeilToInt(rem - 0.05f));
        string left = L($"还剩 {sec} 秒", $"あと {sec} 秒", $"{sec} s left");
        return prog.Length > 0 ? prog + "  ・  " + left : left;
    }

    /// <summary>本阶段剩余秒数（phase_duration_s − phase_elapsed_s，两次轮询之间按本机时间往下数，暂停时不数）；无固定时长为 NaN。</summary>
    private float Remaining(PbState st)
    {
        if (st == null || st.phase_duration_s <= 0f) return float.NaN;
        float since = _stAt >= 0f && !st.paused ? Time.realtimeSinceStartup - _stAt : 0f;
        return Mathf.Max(0f, st.phase_duration_s - st.phase_elapsed_s - since);
    }

    private void Fail(string why)
    {
        _hsState = "error";
        if (string.IsNullOrEmpty(_hsError)) _hsError = why;
        _errorAt = Time.realtimeSinceStartup;
        // 受试者不需要看到「失败」：只说在准备。具体原因在状态回报的 error 里给实验员
        ShowFixation(true, L("正在准备，请稍候", "準備に時間がかかっています\nしばらくお待ちください", "Preparing, please wait"));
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
          // 规格 v3 §P2：transport = conn_mode = usb | lan | server（面板选择按方式，intent / 文件覆盖按地址推断）
          .Append(",\"transport\":\"").Append(BackendConfig.Transport).Append('"')
          .Append(",\"conn_mode\":\"").Append(BackendConfig.ConnMode).Append('"')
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
        // ── 规格 v3 §C ──
        sb.Append(",\"ctrl_r\":").Append(B(OVRInput.IsControllerConnected(OVRInput.Controller.RTouch)))
          .Append(",\"ctrl_l\":").Append(B(OVRInput.IsControllerConnected(OVRInput.Controller.LTouch)))
          .Append(",\"ctrl_r_batt\":").Append(CtrlBattJson(OVRInput.Controller.RTouch))
          .Append(",\"ctrl_l_batt\":").Append(CtrlBattJson(OVRInput.Controller.LTouch))
          .Append(",\"os_version\":\"").Append(StimNet.Esc(SystemInfo.operatingSystem)).Append('"')
          .Append(",\"device_model\":\"").Append(StimNet.Esc(SystemInfo.deviceModel)).Append('"')
          .Append(",\"build_rev\":\"").Append(StimNet.Esc(BuildRev)).Append('"')
          .Append(",\"fea_sensor_hz\":").Append(SensorHz.ToString("0.#", Inv));
        sb.Append('}');
        return sb.ToString();
    }

    // 手柄电量 0–100；没连着 / 取不到为 null。OVRInput 的这个接口在 OpenXR 下已弃用、恒返回 0，
    // 0 一律当「取不到」（真没电的手柄也连不上）
    private static string CtrlBattJson(OVRInput.Controller c)
    {
        if (Application.isEditor || !OVRInput.IsControllerConnected(c)) return "null";
#pragma warning disable 0618
        int b = OVRInput.GetControllerBatteryPercentRemaining(c);
#pragma warning restore 0618
        return b > 0 && b <= 100 ? b.ToString(Inv) : "null";
    }

    private static string _buildRev;

    /// <summary>打包时的 git 版本（Resources/build_info.json：git_rev，dirty 时加 -dirty）；没有该文件（编辑器 / 旧打包）为空串。</summary>
    public static string BuildRev
    {
        get
        {
            if (_buildRev != null) return _buildRev;
            _buildRev = "";
            try
            {
                var ta = Resources.Load<TextAsset>("build_info");
                if (ta != null)
                {
                    var bi = JsonUtility.FromJson<BuildInfo>(ta.text);
                    if (bi != null && !string.IsNullOrEmpty(bi.git_rev)) _buildRev = bi.git_rev + (bi.dirty ? "-dirty" : "");
                }
            }
            catch (System.Exception e) { Debug.LogWarning("[StimPlayer] 读取 build_info.json 失败：" + e.Message); }
            return _buildRev;
        }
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
        r.sizeDelta = new Vector2(1600, 520);
        _fixRoot.transform.localScale = Vector3.one * 0.001f;       // 2.0 m 处 1° ≈ 35 单位
        // 主文字：「+」（160 号 ≈ 4.6°，位置 / 字号与旧版完全相同）或提示语（60 号 ≈ 1.7°，最多 3 行，居中）
        _fixText = StimUi.MakeText(r, "+", 120, Vector2.zero, new Vector2(1600, 360), Color.white);
        // 「+」上方的说明（静息基线用）：不和「+」挤在同一段文字里，「+」才能留在正中、大小与试次一致
        _fixHint = StimUi.MakeText(r, "", MsgFontSize, new Vector2(0, 200), new Vector2(1600, 100), Color.white);
        // 下方小字（B 长押提示、表演校准的进度 / 倒计时）：y = −215 单位（≈ −6.1°），与 3 行提示语（≈ ±110）不重叠
        _fixFoot = StimUi.MakeText(r, "", FootFontSize, new Vector2(0, -215), new Vector2(1600, 70),
                                   new Color(0.86f, 0.88f, 0.92f, 1f));
        _fixRoot.SetActive(false);

        _rating = new RatingPanel(this, _rig, _eyeCamera, panelWidth, panelDistance, () => _lang, PlaceInFront);
        _rating.OnSubmitted = OnRatingSubmitted;
        _rating.PlaceAtYawFn = PlaceAtYaw;
        _quit = new QuitPanel(_rig, _eyeCamera, () => _lang, () => HasRig ? EyeAnchor : null);
        _quit.OnConfirm = OnQuitConfirmed;
        _rating.OnQuit = () => OpenQuit("rating");

        _card = new InfoCard(_eyeCamera);
        _conn = new ConnectionPanel(this, _rig, _eyeCamera, () => _lang, PlaceInFront, () => HasRig ? EyeAnchor : null,
                                    ConnStatusNow, CanOpenConn);
        _start = new StartPanel(this, _rig, _eyeCamera, () => _lang, PlaceInFront, () => HasRig ? EyeAnchor : null,
                                CanOpenConn);
        BuildIdleCard();
        BuildPauseNote();
    }

    // ── 连接设置（规格 v3 §P2）──
    private ConnectionPanel _conn;

    private ConnectionPanel.Status ConnStatusNow() => new ConnectionPanel.Status
    {
        mode = BackendConfig.ConnMode, url = BackendConfig.BaseUrl, preferred = BackendConfig.PreferredUrl,
        connected = BackendConnected, starting = _lastPollOkAt < 0f && Time.realtimeSinceStartup < 5f,
        error = _lastPollError, rttMs = BackendConnected ? _lastRttMs : -1,
    };

    // 只在空闲时：没接管天空盒，且最后一次收到的状态不是正式实验（App 在实验中途重启、还没连上时也允许——正好用来恢复连接）
    private bool CanOpenConn() => !_active && (_st == null || _st.mode != "sequence");

    // ── 头显内开始（2026-12-03，约定 §2.17；StartPanel.cs）──
    private StartPanel _start;

    // 空闲卡片上的「実験を開始」：连着后端、后端空闲（不在运行 / 收尾中的实验）、且电脑推来了本机令牌（中继模式没有）
    private bool CanShowStart() => CanOpenConn() && BackendConnected && _st != null && _st.mode == "idle"
                                   && StartPanel.HasToken && !(_start != null && _start.IsOpen);

    // 暂停提示：与注视点 / 自评面板同在 2.0 m 处的一行字（0.8 m × 0.1 m ≈ 22.6° × 2.9°，字 52 号 ≈ 1.5°）。
    // 只有注视点 / 刺激时摆在正前方偏上 0.21 m（≈ +6°，「+」上沿约 +2.3°）；静息基线的说明（_fixHint，
    // 画布 y = 150…250 单位 = 0.15…0.25 m）在时摆到说明上沿之上 3 cm（中心 0.33 m ≈ +9.4°），不盖住说明；
    // 自评面板在时摆在面板上沿之上 3 cm，不压面板、不挡面板的射线（文字不接收射线）
    private const float PauseDist = 2.0f, PauseLowY = 0.21f, PauseH = 0.104f;
    private const float FixHintTopM = 0.25f;   // _fixHint 上沿（相对眼高，m）：中心 200 + 高 100/2，× 0.001 m/单位

    private void BuildPauseNote()
    {
        _pauseRoot = new GameObject("StimPlayerPausedNote");
        var c = _pauseRoot.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = _eyeCamera;
        var r = _pauseRoot.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(800, 104);
        _pauseRoot.transform.localScale = Vector3.one * 0.001f;

        var bg = new GameObject("Bg");
        bg.transform.SetParent(r, false);
        var bgr = bg.AddComponent<RectTransform>();
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;
        var bgi = bg.AddComponent<Image>();
        ModernUI.Round(bgi, 30f);
        bgi.color = new Color(0.05f, 0.06f, 0.08f, 0.92f);   // 与自评面板同一底色
        bgi.raycastTarget = false;

        _pauseText = StimUi.MakeText(r, "", 52, Vector2.zero, new Vector2(770, 100), Color.white);
        _pauseRoot.SetActive(false);
    }

    private bool FixHintVisible => _fixRoot != null && _fixRoot.activeSelf && _fixHint != null
                                   && !string.IsNullOrEmpty(_fixHint.text);

    // 暂停提示的高度（相对眼高，m）：自评面板可见时放在面板上沿之上；说明卡片可见时放在卡片之上；
    // 静息基线说明可见时放在说明之上
    private float PauseY(out int spot)
    {
        float top = _rating != null ? _rating.TopEdgeOffsetM : float.NaN;
        if (!float.IsNaN(top)) { spot = 2; return top * (PauseDist / _rating.Distance) + 0.03f + PauseH / 2f; }
        if (_card != null && _card.Visible) { spot = 3; return _card.TopEdgeOffsetM * (PauseDist / InfoCard.Dist) + 0.03f + PauseH / 2f; }
        if (FixHintVisible) { spot = 1; return FixHintTopM + 0.03f + PauseH / 2f; }
        spot = 0;
        return PauseLowY;
    }

    private void PlacePauseNote()
    {
        float y = PauseY(out _pauseSpot);
        var panel = _pauseSpot == 2 ? _rating.VisibleRoot : null;
        if (panel != null && Mathf.Abs(_rating.Distance - PauseDist) < 0.01f)
        {
            // 与面板同一朝向、正好在它上方（面板摆在本试次全景正前方；不知道正前方时按出现那一刻的头部朝向）
            _pauseRoot.transform.rotation = panel.transform.rotation;
            _pauseRoot.transform.position = panel.transform.position + Vector3.up * (y - RatingPanel.PanelYOffset);
        }
        else if (_pauseSpot == 3 && Mathf.Abs(InfoCard.Dist - PauseDist) < 0.01f)
        {
            _pauseRoot.transform.rotation = _card.Root.transform.rotation;
            _pauseRoot.transform.position = _card.Root.transform.position + Vector3.up * (y - InfoCard.YOffset);
        }
        else PlaceInFront(_pauseRoot, PauseDist, y);
    }

    /// <summary>受试者请求的暂停（本地刚长按过，或后端确认 auto_pause_reason = subject_request）。</summary>
    private bool SubjectPauseShown(PbState st) =>
        _subjPauseAt >= 0f || (st != null && st.paused && st.auto_pause_reason == "subject_request");

    private string SubjectPauseText => L("已暂停，实验员马上过来。", "一時停止しました。実験者がまいります。",
                                         "Paused. The experimenter is coming.");

    // 单人模式（state.solo）的暂停提示：没有实验员，告诉受试者自己怎么继续（一行放得下：≤ 约 27 个全角字）
    private bool Solo => _st != null && _st.solo;
    private string PauseNoteText(bool subj)
    {
        if (Solo)
        {
            if (_resumeReqAt >= 0f) return L("正在继续…", "再開します…", "Resuming…");
            return subj ? L("已暂停　长按扳机继续", "一時停止しました　トリガー長押しで再開", "Paused · hold the trigger to resume")
                        : L("已暂停　长按扳机继续", "一時停止中　トリガー長押しで再開", "Paused · hold the trigger to resume");
        }
        return subj ? SubjectPauseText : L("已暂停，请稍候", "一時停止中　お待ちください", "Paused, please wait");
    }

    // 暂停提示的文字：宽度跟着文字走（800–1500 单位 ≈ 22.6°–41°），受试者暂停的那句一行放得下
    private void SetPauseText(string text)
    {
        if (_pauseText.text == text) return;
        _pauseText.text = text;
        float w = Mathf.Clamp(_pauseText.preferredWidth + 70f, 800f, 1500f);
        ((RectTransform)_pauseRoot.transform).sizeDelta = new Vector2(w, 104f);
        _pauseText.rectTransform.sizeDelta = new Vector2(w - 30f, 100f);
    }

    // 正式实验（sequence）被暂停时显示「已暂停，请稍候」；休息（自己有提示）/ 结束 / 空闲时不显示。不隐藏刺激画面。
    // 受试者长按请求的暂停（本地立即 / 后端确认后）显示「一時停止しました。実験者がまいります。」，休息中也显示
    private void UpdatePauseNote()
    {
        if (_pauseRoot == null || !HasRig) return;
        var st = _st;
        bool live = _active && st != null && st.mode == "sequence" && st.phase != "done" && st.phase != "idle";
        bool subj = live && SubjectPauseShown(st);
        bool show = subj || (live && st.paused && st.phase != "break");
        if (!show)
        {
            if (_pauseRoot.activeSelf) _pauseRoot.SetActive(false);
            _pauseNoteKind = 0;
            return;
        }
        SetPauseText(PauseNoteText(subj));
        _pauseNoteKind = subj ? 2 : 1;
        if (!_pauseRoot.activeSelf)
        {
            _pauseEpisode++;
            PlacePauseNote();
            _pauseRoot.SetActive(true);
            return;
        }
        // 自评面板 / 说明卡片 / 静息说明出现或收起：换高度；转头太多：重新摆到正前方
        PauseY(out int spot);
        Transform eye = EyeAnchor;
        bool turned = false;
        if (eye != null)
        {
            Vector3 fwd = eye.forward; fwd.y = 0f;
            turned = fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _pauseRoot.transform.forward) > 45f;
        }
        if (turned || spot != _pauseSpot) PlacePauseNote();
    }

    // 休息阶段的提示：倒计时（phase_duration_s − phase_elapsed_s，两次轮询之间按本机时间往下数）、
    // 最后 10 秒提示戴好头显；休息中被暂停（休息结束时的在线检查没过 / 实验员暂停）提示等实验员继续
    private string BreakText()
    {
        var st = _st;
        bool subj = SubjectPauseShown(st);       // 受试者自己请求的暂停：上方暂停提示说「実験者がまいります」，这里只请他休息
        if (st != null && st.paused && !subj && st.solo)    // 单人模式：休息结束时的在线检查没过 → 自己长按扳机继续
            return _resumeReqAt >= 0f ? L("正在继续…", "再開します…", "Resuming…")
                 : L("休息延长中\n准备好后，长按扳机继续", "休憩を延長しています\n準備ができたら、\nトリガーを長押しして再開してください",
                     "The break has been extended\nWhen you are ready,\npress and hold the trigger to resume");
        if (st != null && st.paused && !subj)
            return L("休息延长中\n请保持佩戴头显，等待实验员的指示", "休憩を延長しています\nヘッドセットを着けたまま、\n実験者の合図をお待ちください",
                     "The break has been extended\nPlease keep the headset on\nand wait for the experimenter");
        if (st == null || st.phase_duration_s <= 0f || subj)
            return L("休息一下\n可以闭上眼睛", "ひと休みしてください\n目を閉じていてもかまいません",
                     "Take a short break\nYou can close your eyes");
        float since = _stAt >= 0f ? Time.realtimeSinceStartup - _stAt : 0f;
        float rem = st.phase_duration_s - st.phase_elapsed_s - since;
        if (rem <= 10f)
            return L("即将继续\n请调整好头显，注视正前方", "まもなく再開します\nヘッドセットを整えて、正面をご覧ください",
                     "Resuming soon\nAdjust the headset and look straight ahead");
        int sec = Mathf.CeilToInt(rem);
        string mmss = (sec / 60).ToString(Inv) + ":" + (sec % 60).ToString("00", Inv);
        return L($"休息中　剩余 {mmss}\n可以闭上眼睛", $"休憩中　残り {mmss}\n目を閉じていてもかまいません",
                 $"Short break · {mmss} left\nYou can close your eyes");
    }

    // 静息的说明（2026-12-03 用户要求写明要看多久）：「正面の「＋」を N 秒間見ていてください」+ 下一行剩余秒数。
    // N = 本段时长 phase_duration_s（开头 / 结束静息、休息或暂停之后补的静息各不相同）；拿不到时不写秒数。
    // 暂停中不倒数（继续后后端会重新开始一段静息）。剩余 = phase_duration_s − phase_elapsed_s，两次轮询之间按本机时间往下数
    private string RestHint()
    {
        var st = _st;
        float dur = st != null ? st.phase_duration_s : 0f;
        if (dur <= 0f)
            return L("请放松，注视正前方的「+」", "楽にして、正面の「＋」を見ていてください", "Relax and keep looking at the \"+\"");
        int n = Mathf.RoundToInt(dur);
        string head = L($"请放松，注视正前方的「+」{n} 秒", $"楽にして、正面の「＋」を{n}秒間見ていてください",
                        $"Relax and look at the \"+\" for {n} seconds");
        if (st.paused) return head;
        float since = _stAt >= 0f ? Time.realtimeSinceStartup - _stAt : 0f;
        int rem = Mathf.Clamp(Mathf.CeilToInt(dur - st.phase_elapsed_s - since), 0, n);
        return head + "\n" + L($"剩余 {rem} 秒", $"あと {rem} 秒", $"{rem} s left");
    }

    // 带倒计时的提示每 0.2 秒刷新：休息（主文字）、静息（上方说明）、表演校准 hold（下方小字）
    private void UpdateBreakText()
    {
        if (!_active || _st == null || _fixRoot == null || !_fixRoot.activeSelf) return;
        if (_st.phase != "break" && _st.phase != "posed" && _st.phase != "rest") return;
        if (Time.realtimeSinceStartup < _breakNextRefresh) return;
        _breakNextRefresh = Time.realtimeSinceStartup + 0.2f;
        if (_st.phase == "break") ShowFixation(true, BreakText(), null, UnwellText);
        else if (_st.phase == "rest") ShowFixation(true, "+", RestHint(), UnwellText);
        else ShowFixation(true, PosedText(_st.cue), null, PosedFoot(_st, true));
    }

    // ── 说明卡片（instructions / posed_intro）─────────────────────────
    private void HideCard()
    {
        if (_card != null && _card.Visible) _card.Root.SetActive(false);
    }

    private StimInstructionText.Ctx InstrCtx()
    {
        var st = _st;
        var run = st?.run;
        var set = run?.settings;
        // 「最初の N 回は練習です」只在本场确实有练习试次时说：只认 state.run.n_practice（没有该字段 = 0），
        // 不再按 settings.practice_ids 推断（续跑时已做过的练习不会再做）
        int practice = run != null ? Mathf.Max(0, run.n_practice) : 0;
        float est = run != null ? run.est_expected_s : 0f;
        return new StimInstructionText.Ctx
        {
            // 预计时长取整到 5 分钟（「およそ」），不到 5 分钟不提
            minutes = est >= 150f ? Mathf.Max(5, Mathf.RoundToInt(est / 300f) * 5) : 0,
            breaks = set != null && set.break_every > 0,
            posed = set == null || (set.posed_reps > 0 && (run.purpose ?? "") != "norming"),
            practice = practice,
            askIntensity = st?.rating_opts == null || st.rating_opts.ask_intensity,
            askArousal = st?.rating_opts == null || st.rating_opts.ask_arousal,
            allowNeutral = st?.rating_opts == null || st.rating_opts.allow_neutral,
            ratingAfter = st?.rating_opts != null ? Mathf.RoundToInt(st.rating_opts.rating_after_s) : 0,
            stimMax = set != null ? Mathf.RoundToInt(set.stimulus_s) : 0,
            solo = st != null && st.solo,
        };
    }

    // 单人模式读完指导语后的佩戴核对（state.solo_gate）：卡片上给受试者看的那一项（先处理能自己解决的）；null = 没在核对
    private static readonly string[] GateOrder = { "user_present", "ft_src", "fea_hz", "controllers", "app_focus", "online", "clock" };
    private static string SoloGateKey(PbState st)
    {
        if (st == null || !st.solo || st.solo_gate == null || st.solo_gate.Length == 0) return null;
        foreach (var k in GateOrder)
            if (System.Array.IndexOf(st.solo_gate, k) >= 0) return k;
        return st.solo_gate[0];
    }

    // 按当前阶段刷新卡片内容（翻页、倒计时、手柄提示）；第一次显示时摆到正前方，转头超过 45° 重新摆
    private void RefreshCard()
    {
        var st = _st;
        if (_card == null || st == null || (st.phase != "instructions" && st.phase != "posed_intro")) { HideCard(); return; }
        string title, page = "", body, footL = "", footR;
        var style = InfoCard.FootStyle.Action;
        string gate = st.phase == "instructions" ? SoloGateKey(st) : null;
        if (gate != null)
        {
            // 单人模式的佩戴核对：后端已收到「開始」，在等戴好 / 面部追踪正常；告诉受试者现在该做什么
            title = StimInstructionText.GateTitle(_lang);
            body = StimInstructionText.GateBody(_lang, gate);
            footR = StimInstructionText.Checking(_lang);
            style = InfoCard.FootStyle.Passive;
        }
        else if (st.phase == "instructions")
        {
            int n = StimInstructionText.Pages;
            _instrPage = Mathf.Clamp(_instrPage, 0, n - 1);
            bool last = _instrPage == n - 1;
            title = StimInstructionText.Title(_lang, _instrPage);
            page = $"{_instrPage + 1} / {n}";
            body = StimInstructionText.Body(_lang, _instrPage, InstrCtx());
            if (_instrPage > 0) footL = StimInstructionText.Back(_lang);
            footR = last ? StimInstructionText.Start(_lang) : StimInstructionText.Next(_lang);
            // 已按「开始」/ 暂停中：不响应翻页，返回提示也收起
            if (_instrSentAt >= 0f)
            {
                footR = StimInstructionText.Starting(_lang); footL = ""; style = InfoCard.FootStyle.Passive;
            }
            else if (st.paused || _subjPauseAt >= 0f)
            {
                footR = StimInstructionText.Paused(_lang); footL = ""; style = InfoCard.FootStyle.Passive;
            }
            else if (!Application.isEditor && !RatingPanel.ControllerConnected)
            {
                footR = L("请拿起手柄，扣一下扳机", "コントローラーを手に取り、トリガーを引いてください",
                          "Pick up a controller and pull the trigger");
                style = InfoCard.FootStyle.Warn;
            }
        }
        else
        {
            title = StimInstructionText.PosedIntroTitle(_lang);
            body = StimInstructionText.PosedIntroBody(_lang);
            float rem = Remaining(st);
            footR = float.IsNaN(rem) ? StimInstructionText.Starting(_lang)
                                     : StimInstructionText.StartsIn(_lang, Mathf.Max(1, Mathf.CeilToInt(rem - 0.05f)));
            style = InfoCard.FootStyle.Passive;
        }
        _card.Set(title, page, body, footL, footR, style);
        if (!_card.Visible)
        {
            PlaceInFront(_card.Root, InfoCard.Dist, InfoCard.YOffset);
            _card.Root.SetActive(true);
        }
        else
        {
            Transform eye = EyeAnchor;
            Vector3 fwd = eye.forward; fwd.y = 0f;
            if (fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _card.Root.transform.forward) > 45f)
                PlaceInFront(_card.Root, InfoCard.Dist, InfoCard.YOffset);
        }
    }

    private void UpdateCard()
    {
        if (!_active || _card == null || !_card.Visible) return;
        if (Time.realtimeSinceStartup < _cardNextRefresh) return;
        _cardNextRefresh = Time.realtimeSinceStartup + 0.25f;
        RefreshCard();
    }

    // ── 语音提示（VoiceGuide；台词清单 tools/voicevox/voice_lines.json）──────────
    private static string RunId(PbState st) => st?.run != null ? st.run.run_id ?? "" : "";

    // 指导语卡片底栏是否在提示「拿起手柄」（与 RefreshCard 的条件相同）
    private static bool CtrlMissing => !Application.isEditor && !RatingPanel.ControllerConnected;

    /// <summary>指导语第 page 页念哪几条（与 StimInstructionText.Body 的分支一一对应）。</summary>
    private void InstrVoice(int page, List<string> keys)
    {
        var c = InstrCtx();
        switch (page)
        {
            case 0:
                keys.Add(VoiceKeys.InstrP0Intro);
                if (c.minutes > 0) keys.Add(VoiceKeys.InstrMinPrefix + c.minutes.ToString(Inv));   // 超过 120 分钟没有音频：跳过
                if (c.breaks) keys.Add(VoiceKeys.InstrBreaks);
                keys.Add(VoiceKeys.InstrP0Next);
                break;
            case 1:
                keys.Add(VoiceKeys.InstrP1Look);
                keys.Add(c.posed ? VoiceKeys.InstrP1FacePosed : VoiceKeys.InstrP1Face);
                keys.Add(VoiceKeys.InstrP1Talk);
                break;
            case 2:
                // 边看边评的开场白 / 结尾（instr_p2_during / instr_p2_next）要重新生成语音（gen_voice.py）；没生成时跳过
                keys.Add(c.ratingAfter > 0 ? VoiceKeys.InstrP2During : VoiceKeys.InstrP2Intro);
                keys.Add(VoiceKeys.InstrP2Valence);
                if (c.askArousal) keys.Add(VoiceKeys.InstrP2Arousal);
                keys.Add(c.allowNeutral ? VoiceKeys.InstrP2Label : VoiceKeys.InstrP2LabelPick);
                if (c.askIntensity) keys.Add(VoiceKeys.InstrP2Intensity);
                if (c.ratingAfter > 0) keys.Add(VoiceKeys.InstrP2Next);
                break;
            case 3:
                keys.Add(c.solo ? VoiceKeys.InstrP3Solo : VoiceKeys.InstrP3);
                break;
            default:
                keys.Add(VoiceKeys.InstrP4Start);
                if (c.practice > 0) keys.Add(VoiceKeys.InstrPracticePrefix + c.practice.ToString(Inv));   // 6 次以上没有音频：跳过
                break;
        }
    }

    /// <summary>
    /// 现在这个场合该念什么：返回场合 id（阶段 + 本阶段开始时刻 + 子状态），keys 填要念的条目（空 = 不念，并停掉正在念的）。
    /// id 变了 UpdateVoice 才动作，所以每个场合只念一次；暂停后回到同一场合会再念一次（例如静息被暂停后重新开始，
    /// 再提醒一次「楽にして…」），休息的各段除外（_voiceOnce）。
    /// </summary>
    private string VoiceFor(PbState st, List<string> keys)
    {
        keys.Clear();
        string ph = st.phase ?? "";
        string at = ph + "#" + st.phase_started_ms.ToString(Inv);
        // 暂停提示条（UpdatePauseNote 摆出来的）优先：每次出现念一次；从「一時停止中」变成受试者请求的暂停再念一次
        if (_pauseNoteKind != 0)
        {
            if (st.solo) keys.Add(_pauseNoteKind == 2 ? VoiceKeys.PauseSubjectSolo : VoiceKeys.PauseWaitSolo);
            else keys.Add(_pauseNoteKind == 2 ? VoiceKeys.PauseSubject : VoiceKeys.PauseWait);
            return "pause#" + _pauseEpisode.ToString(Inv) + "#" + _pauseNoteKind.ToString(Inv);
        }
        switch (ph)
        {
            case "instructions":
            {
                string run = "instr#" + RunId(st);
                string gate = SoloGateKey(st);  // 单人模式的佩戴核对：每换一项念一次
                if (gate != null)
                {
                    if (gate == "user_present" || gate == "ft_src" || gate == "fea_hz") keys.Add(VoiceKeys.SoloGateFit);
                    else if (gate == "controllers") keys.Add(VoiceKeys.CtrlPickup);
                    else keys.Add(VoiceKeys.SoloGateWait);
                    return run + "#gate#" + gate;
                }
                if (_instrSentAt >= 0f) return run + "#sent";                 // 已按「开始」：停掉正在念的
                if (CtrlMissing) { keys.Add(VoiceKeys.CtrlPickup); return run + "#ctrl"; }
                InstrVoice(Mathf.Clamp(_instrPage, 0, StimInstructionText.Pages - 1), keys);
                return run + "#p" + _instrPage.ToString(Inv) + "#" + _instrPageAt.ToString("0.###", Inv);   // 每翻到一页念一次（翻回来也念）
            }
            case "posed_intro":
                keys.Add(VoiceKeys.PosedIntro);
                return at;
            case "posed_ready":
                if (st.cue != null && !string.IsNullOrEmpty(st.cue.emotion)) keys.Add(VoiceKeys.PosedNextPrefix + st.cue.emotion);
                return at + "#" + (st.cue != null ? st.cue.i : 0).ToString(Inv);
            case "posed":                       // hold：只给开始信号，不念长句（不占 hold 的时间）
                keys.Add(VoiceKeys.PosedGo);
                return at + "#" + (st.cue != null ? st.cue.i : 0).ToString(Inv);
            case "posed_relax":
                keys.Add(VoiceKeys.PosedRelax);
                return at;
            case "rest":
                keys.Add(VoiceKeys.Rest);
                return at;
            case "break":
            {
                // 与 BreakText 同一判断：暂停中 = 延长；最后 10 秒 = 即将继续；其余 = 开始
                float since = _stAt >= 0f ? Time.realtimeSinceStartup - _stAt : 0f;
                float rem = st.phase_duration_s - st.phase_elapsed_s - since;
                string stage = st.paused ? "ext" : (st.phase_duration_s > 0f && rem <= 10f ? "soon" : "start");
                string id = at + "#" + stage;
                if (!_voiceOnce.Contains(id))
                    keys.Add(stage == "ext" ? (st.solo ? VoiceKeys.BreakExtendedSolo : VoiceKeys.BreakExtended)
                                            : (stage == "soon" ? VoiceKeys.BreakSoon : VoiceKeys.BreakStart));
                return id;
            }
            case "fixation":
            {
                var up = st.upcoming;
                string cap = TrialCaption(up);  // 与「+」上方的说明同一条件
                if (cap != null) keys.Add(up.trial_class == "practice" ? VoiceKeys.FixPractice : VoiceKeys.FixClosing);
                return at + "#" + (Has(up) ? up.id : "");
            }
            case "rating":
            {
                string key = RatingKey(st);
                if (key == _ratedKey || !Has(st.stimulus) || st.stimulus.RatingMode == "none") return at + "#" + key + "#x";
                bool first = _voiceRatingRun != RunId(st);
                if (first || st.stimulus.trial_class == "practice")   // 本场第一次自评、练习的自评才念
                {
                    if (st.stimulus.RatingMode == "quick") keys.Add(VoiceKeys.RatingQuick);
                    else
                    {
                        keys.Add(VoiceKeys.RatingPrompt);
                        if (first) keys.Add(VoiceKeys.RatingHowto);
                    }
                }
                return at + "#" + key;
            }
            case "done":
            {
                bool stopped = st.end_status == "stopped" || st.end_status == "error";
                if (QuitEnded(st.end_status)) keys.Add(st.solo ? VoiceKeys.EndQuitSolo : VoiceKeys.EndQuit);
                else if (st.solo) keys.Add(stopped ? VoiceKeys.EndStoppedSolo : VoiceKeys.EndDoneSolo);
                else keys.Add(stopped ? VoiceKeys.EndStopped : VoiceKeys.EndDone);
                return at + "#" + (st.end_status ?? "") + "#" + (st.end_reason ?? "");
            }
            default:                            // stimulus / recovery / rating_done …：不念，进入时停掉正在念的
                return at;
        }
    }

    private void UpdateVoice()
    {
        if (_voice == null) return;
        _voice.Tick();
        var st = _st;
        // 结束（phase=done）时后端已经回到 mode=idle（同一把锁里切的，头显看不到 sequence + done）：done 也要念
        bool live = st != null && (st.mode == "sequence" || (st.mode == "idle" && st.phase == "done"));
        if (!_active || !live || !st.voice)
        {
            if (_voiceId.Length > 0) { _voice.Stop(); _voiceId = ""; }
            return;
        }
        string run = RunId(st);
        if (run != _voiceRun)
        {
            _voiceRun = run;
            _voiceOnce.Clear();
        }
        string id = VoiceFor(st, _voiceKeys);
        if (id == _voiceId) return;
        // 头显没戴着（距离传感器说没人）：先不念，戴上时这个场合还在就念（单人模式开始时受试者还在电脑前，
        // 戴上之后才该听到第 1 页）。prox off 时 UserPresent 恒为 true
        if (_voiceKeys.Count > 0 && !Application.isEditor && !UserPresent) return;
        _voiceId = id;
        if (_voiceKeys.Count == 0)
        {
            _voice.Stop();
            return;
        }
        int ms = _voice.Play(_lang, _voiceKeys);
        if (ms <= 0) return;                    // 这一语言没有音频（zh / en）
        if (st.phase == "break") _voiceOnce.Add(id);
        if (st.phase == "rating") _voiceRatingRun = run;
        string keys = string.Join("+", _voiceKeys);
        _events?.Add(Has(st.stimulus) ? st.stimulus.id : "", "voice",
                     $"key={keys} dur_ms={ms.ToString(Inv)} phase={st.phase}", NowMs());
        Debug.Log($"[Voice] {keys}（{ms} ms，{st.phase}）");
    }

    // ── 受试者输入：指导语翻页、长按 B / Y 请求暂停 ───────────────────
    private bool InSequence(PbState st) =>
        _active && st != null && st.mode == "sequence" && st.phase != "done" && st.phase != "idle"
        && !string.IsNullOrEmpty(st.phase);

    private void UpdateSubjectInput()
    {
        var st = _st;
        float now = Time.realtimeSinceStartup;
        bool b = OVRInput.Get(OVRInput.RawButton.B), y = OVRInput.Get(OVRInput.RawButton.Y);
        bool shortB = false;
        if (b && _holdBAt < 0f) _holdBAt = now;
        if (y && _holdYAt < 0f) _holdYAt = now;
        if (!b && _holdBAt >= 0f)
        {
            shortB = !_holdFired && now - _holdBAt < ShortPressSec;
            _holdBAt = -1f;
        }
        if (!y && _holdYAt >= 0f) _holdYAt = -1f;
        if (_holdBAt < 0f && _holdYAt < 0f) _holdFired = false;

        // 长按 B 或 Y ≥ 1.5 秒：请求暂停（sequence 模式、实验进行中；一次按住只触发一次）
        if (!_holdFired && InSequence(st))
        {
            float hb = _holdBAt >= 0f ? now - _holdBAt : 0f, hy = _holdYAt >= 0f ? now - _holdYAt : 0f;
            if (hb >= SubjectHoldSec || hy >= SubjectHoldSec)
            {
                _holdFired = true;
                RequestSubjectPause(Mathf.RoundToInt(Mathf.Max(hb, hy) * 1000f), hb >= hy ? "B" : "Y");
            }
        }

        // 单人模式（state.solo）：暂停中长按扳机或 A ≥ 1.5 秒 → 请求继续。只认暂停之后才按下的（暂停前就按着的不算），
        // 一次按住只触发一次；发出后 5 秒内不再发（ResumeLatchSec）
        bool soloPaused = InSequence(st) && st.solo && st.paused && !QuitOpen;   // 确认框开着时扳机是点按钮
        bool hold = OVRInput.Get(OVRInput.RawButton.RIndexTrigger) || OVRInput.Get(OVRInput.RawButton.LIndexTrigger)
                 || OVRInput.Get(OVRInput.RawButton.A);
        if (hold && !_resumeHeld) _holdResumeAt = soloPaused ? now : -1f;
        _resumeHeld = hold;
        if (!hold || !soloPaused) _holdResumeAt = -1f;
        if (_holdResumeAt >= 0f && _resumeReqAt < 0f && now - _holdResumeAt >= SubjectHoldSec)
        {
            RequestSubjectResume(Mathf.RoundToInt((now - _holdResumeAt) * 1000f));
            _holdResumeAt = -1f;
        }

        // 指导语翻页：扳机 / A 下一页（最后一页 = 开始），B（短按）/ X 上一页
        if (st == null || st.phase != "instructions" || _card == null || !_card.Visible) return;
        if (st.paused || _subjPauseAt >= 0f) return;                   // 暂停中：等实验员（单人模式：等受试者长按继续）
        if (QuitOpen) return;                                           // 「実験をやめますか？」开着：扳机是点确认框
        if (_instrSentAt >= 0f || SoloGateKey(st) != null)
        {
            if (SoloGateKey(st) != null) return;                        // 单人模式的佩戴核对中：后端已收到「開始」
            if (now - _instrSentAt < InstrResendAfter) return;
            _instrSentAt = -1f;                                         // 10 秒了后端还在本阶段：允许再按一次
            RefreshCard();
        }
        if (now - _instrPageAt < InstrMinDwell) return;
        bool next = OVRInput.GetDown(OVRInput.RawButton.A) || OVRInput.GetDown(OVRInput.RawButton.RIndexTrigger)
                 || OVRInput.GetDown(OVRInput.RawButton.LIndexTrigger);
        bool back = shortB || OVRInput.GetDown(OVRInput.RawButton.X);
        if (next) InstrNext();
        else if (back) InstrBack();
    }

    private void InstrNext()
    {
        if (_instrPage < StimInstructionText.Pages - 1)
        {
            _instrPage++;
            _instrPageAt = Time.realtimeSinceStartup;
        }
        else
        {
            _instrSentAt = Time.realtimeSinceStartup;
            _events?.Add("", "instructions_done", "pages=" + StimInstructionText.Pages, NowMs());
            Debug.Log("[StimPlayer] 指导语读完：打点 instructions_done");
        }
        RefreshCard();
    }

    private void InstrBack()
    {
        if (_instrPage <= 0) return;
        _instrPage--;
        _instrPageAt = Time.realtimeSinceStartup;
        RefreshCard();
    }

    // 受试者长按请求暂停：打点 + 立即本地显示（不等后端）
    private void RequestSubjectPause(int holdMs, string btn)
    {
        _subjPauseAt = Time.realtimeSinceStartup;
        _subjPauseSeenPaused = _st != null && _st.paused && _st.auto_pause_reason == "subject_request";
        _events?.Add(_curId ?? "", "subject_pause", $"hold_ms={holdMs} btn={btn}", NowMs());
        Debug.Log($"[StimPlayer] 受试者长按 {btn} {holdMs} ms：请求暂停（subject_pause）");
        UpdatePauseNote();
        if (_card != null && _card.Visible) RefreshCard();
    }

    // 单人模式受试者长按扳机 / A 请求继续：打点 + 本地立即显示「再開します…」（后端继续或 5 秒没反应后收起，见 Apply）
    private void RequestSubjectResume(int holdMs)
    {
        _resumeReqAt = Time.realtimeSinceStartup;
        _events?.Add(_curId ?? "", "subject_resume", $"hold_ms={holdMs}", NowMs());
        Debug.Log($"[StimPlayer] 单人模式：受试者长按 {holdMs} ms 请求继续（subject_resume）");
        UpdatePauseNote();
        if (_st != null && _st.phase == "break") ShowFixation(true, BreakText(), null, UnwellText);
    }

    // 本地「已请求暂停」的收起条件：后端暂停过又继续了（操作员已处理），或 10 秒内后端一直没暂停（旧后端 / 打点丢了）；
    // 实验结束 / 回到空闲也收起
    private void UpdateSubjectLatch(PbState st)
    {
        if (_subjPauseAt < 0f) return;
        bool end = st.mode != "sequence" || st.phase == "done" || st.phase == "idle";
        if (!end && st.paused) { _subjPauseSeenPaused = true; return; }
        if (end || _subjPauseSeenPaused || Time.realtimeSinceStartup - _subjPauseAt > SubjectLatchMaxSec)
        {
            if (!_subjPauseSeenPaused && !end)
                Debug.LogWarning("[StimPlayer] subject_pause 发出 10 秒后端仍未暂停（旧后端或打点未送达）：收起本地提示");
            _subjPauseAt = -1f;
            _subjPauseSeenPaused = false;
        }
    }

    // 空闲状态卡（约定 §1.6）：mode=idle 或连不上后端时显示在正前方，实验开始后隐藏
    private void BuildIdleCard()
    {
        _idleRoot = new GameObject("StimPlayerIdleCard");
        var c = _idleRoot.AddComponent<Canvas>();
        c.renderMode = RenderMode.WorldSpace;
        c.worldCamera = _eyeCamera;
        var r = _idleRoot.GetComponent<RectTransform>();
        r.sizeDelta = new Vector2(1200, 700);            // 下方一行留给「接続設定」按钮（规格 v3 §P2）
        _idleRoot.transform.localScale = Vector3.one * (0.9f / 1200f);   // 0.9 m 宽

        var bg = new GameObject("Bg");
        bg.transform.SetParent(r, false);
        var bgr = bg.AddComponent<RectTransform>();
        bgr.anchorMin = Vector2.zero; bgr.anchorMax = Vector2.one; bgr.offsetMin = bgr.offsetMax = Vector2.zero;
        var bgi = bg.AddComponent<Image>();
        ModernUI.Round(bgi, 36f);
        bgi.color = new Color(0.06f, 0.07f, 0.09f, 0.85f);
        bgi.raycastTarget = false;

        // 画布 1200 × 700（中心原点）：标题 y = 280，诊断信息 y = 215…−195（10 行 × 32 号），底部按钮 y = −273
        _idleTitle = StimUi.MakeText(r, "", 54, new Vector2(0, 280), new Vector2(1120, 90), Color.white);
        // 标题是给受试者看的（大、白）；下面是给实验员的诊断信息（小、灰），不抢标题
        _idleBody = StimUi.MakeText(r, "", 32, new Vector2(0, 10), new Vector2(1120, 410), new Color(0.62f, 0.66f, 0.74f),
                                    TextAnchor.UpperLeft);
        // 「接続設定」（只在空闲时显示，ConnectionPanel 管射线 / 点击）：右下角 320 × 84（1.6 m 处 ≈ 8.6° × 2.3°）
        _conn.AttachIdleButton(r, new Vector2(1200 / 2f - 40 - 160, -273), new Vector2(320, 84));
        // 「実験を開始」（头显内开始，2026-12-03）：左下角 520 × 84，绿色；只在 CanShowStart 时显示，点了打开 StartPanel
        _conn.AttachIdleAction(r, new Vector2(-1200 / 2f + 40 + 260, -273), new Vector2(520, 84), CanShowStart,
                               () => L("开始实验", "実験を開始", "Start the experiment"), () => _start?.Open());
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
        if (_idleRoot == null || !HasRig) return;
        bool show = !_active && !(_conn != null && _conn.IsOpen)    // 连接设置 / 头显内开始面板打开时让位给面板
                    && !(_start != null && _start.IsOpen);
        ShowIdleCard(show);
        if (!show) return;

        // 转头太多就重新摆到正前方
        Transform eye = EyeAnchor;
        if (eye != null)
        {
            Vector3 fwd = eye.forward; fwd.y = 0f;
            if (fwd.sqrMagnitude > 1e-4f && Vector3.Angle(fwd.normalized, _idleRoot.transform.forward) > 45f)
                PlaceInFront(_idleRoot, 1.6f, -0.05f);
        }

        if (Time.realtimeSinceStartup < _idleNextRefresh) return;
        _idleNextRefresh = Time.realtimeSinceStartup + 0.5f;

        string url = BackendConfig.BaseUrl;
        string tr = BackendConfig.Transport;            // 真机上恒为 usb（2026-11-26 起只用 USB）
        string trName = _conn != null ? _conn.ModeShort(tr) : tr;
        var sb = new StringBuilder(256);
        bool starting = _lastPollOkAt < 0f && Time.realtimeSinceStartup < 5f;
        _conn?.UpdateIdleButton(true);
        if (BackendConnected)
        {
            _idleTitle.text = CanShowStart()
                ? L("准备好后请点「开始实验」", "準備ができたら「実験を開始」を押してください", "When ready, press \"Start the experiment\"")
                : L("请稍候，实验即将开始", "実験の開始までお待ちください", "Please wait for the experiment to start");
            sb.Append(L("连接：", "接続：", "Connection: ")).Append(trName).Append("  ").Append(url)
              .Append(L("  已连接", "  接続済み", "  connected"));
        }
        else
        {
            // 标题只放短句（地址在下面第一行）：旧版把地址拼进标题，日语下会截断
            _idleTitle.text = starting ? L("正在连接后端…", "サーバーに接続中…", "Connecting to backend…")
                                       : L("后端未连接", "サーバーに接続できません", "Backend not connected");
            sb.Append(L("连接：", "接続：", "Connection: ")).Append(trName).Append("  ").Append(url);
            if (!string.IsNullOrEmpty(_lastPollError)) sb.Append("\n  ").Append(_lastPollError);
            sb.Append('\n').Append(L("  请检查 USB 线，并在电脑上运行 quest.ps1 up",
                                     "  USB ケーブルを確認し、PC で quest.ps1 up を実行してください",
                                     "  Check the USB cable and run quest.ps1 up on the PC"));
        }

        sb.Append('\n').Append("blendshape：");
        float hz = FeaHz;
        string src = FtSrcName;
        if (src == "visual") sb.Append(L("正常", "正常", "OK")).Append(' ').Append(hz.ToString("0", Inv)).Append(" Hz");
        else if (src == "audio") sb.Append(L("音频驱动（不可用，请检查面部追踪设置）", "音声ベース（使用不可：本体設定のフェイストラッキングを確認）",
                                             "audio-driven (unusable, check face tracking settings)"));
        else sb.Append(L("无数据（请戴好头显）", "データなし（ヘッドセットを正しく装着してください）", "no data (put the headset on)"));
        if (FeaBacklog > 0 || _feaDropped > 0)
            sb.Append(L("  积压 ", "  未送信 ", "  backlog ")).Append(FeaBacklog)
              .Append(L("  丢弃 ", "  破棄 ", "  dropped ")).Append(_feaDropped);

        sb.Append('\n').Append(L("权限：面部追踪 ", "権限：フェイストラッキング ", "Permissions: face ")).Append(FacePerm ? "○" : "×")
          .Append(L("  眼动追踪 ", "  アイトラッキング ", "  eye ")).Append(EyePerm ? "○" : "×");
        sb.Append('\n').Append(L("对时：", "時刻同期：", "Clock: "))
          .Append(_clockKnown ? _clockOffset.ToString(Inv) + " ms" : L("未知", "未取得", "unknown"));
        sb.Append('\n').Append("v").Append(Application.version);
        if (!string.IsNullOrEmpty(BuildRev)) sb.Append(" (").Append(BuildRev).Append(')');
        sb.Append("  ID ").Append(InstanceId);
        _idleBody.text = sb.ToString();
    }

    // 头部（中心眼）锚点。设备上恒为 _rig.centerEyeAnchor；编辑器截图（M1UiSnapshot）没有 OVRCameraRig，用替身 Transform
    private bool HasRig
    {
        get
        {
#if UNITY_EDITOR
            if (_snapEye != null) return true;
#endif
            return _rig != null;
        }
    }

    private Transform EyeAnchor
    {
        get
        {
#if UNITY_EDITOR
            if (_snapEye != null) return _snapEye;
#endif
            return _rig.centerEyeAnchor;
        }
    }

    private void PlaceInFront(GameObject go, float dist, float yOffset)
    {
        Transform eye = EyeAnchor;
        Vector3 fwd = eye.forward; fwd.y = 0f;
        if (fwd.sqrMagnitude < 1e-4f) fwd = Vector3.forward;
        fwd.Normalize();
        go.transform.position = eye.position + fwd * dist + Vector3.up * yOffset;
        go.transform.rotation = Quaternion.LookRotation(fwd, Vector3.up);
    }

    // 按给定朝向（世界 yaw，度）摆到头部前方 dist 处：评分面板固定在全景正前方用（2026-12-04）
    private void PlaceAtYaw(GameObject go, float dist, float yOffset, float yaw)
    {
        Transform eye = EyeAnchor;
        Vector3 fwd = Quaternion.Euler(0f, yaw, 0f) * Vector3.forward;
        go.transform.position = eye.position + fwd * dist + Vector3.up * yOffset;
        go.transform.rotation = Quaternion.LookRotation(fwd, Vector3.up);
    }

    /// <param name="hint">「+」上方的说明（静息基线、练习 / 情绪恢复试次的注视）；null / 空 = 不显示</param>
    /// <param name="foot">下方小字（B 长押提示、表演校准进度）；null / 空 = 不显示</param>
    private void ShowFixation(bool show, string text, string hint = null, string foot = null)
    {
        if (_fixRoot == null) return;
        if (show)
        {
            _fixText.text = text;
            _fixText.fontSize = text == "+" ? 160 : MsgFontSize;
            _fixHint.text = hint ?? "";
            _fixFoot.text = foot ?? "";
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
        // 连接设置：射线 / 点击 / 局域网发现。先于 UpdateIdleCard：同一帧里点开面板，空闲卡片同一帧就让位
        _conn?.Tick(_idleRoot != null && _idleRoot.activeSelf);
        _start?.Tick();                  // 同一帧里点开的面板不吃这一下扳机（StartPanel.Open 记了点击时刻）
        UpdateIdleCard();
        UpdateFocusReport();
        UpdateSubjectInput();
        UpdateBreakText();
        UpdateEarlyRating();
        UpdateCard();
        UpdatePauseNote();
        UpdateQuitUi();                  // 在 UpdatePauseNote 之后：「実験をやめる」贴在暂停提示条右边
        UpdateVoice();                   // 在 UpdatePauseNote 之后：要用它定下的 _pauseNoteKind
    }

    // ── 受试者中途退出（2026-12-04，约定 §2.20）──
    private bool QuitOpen => _quit != null && _quit.ConfirmOpen;

    // 正式实验进行中：暂停提示条在、评分面板不在 → 提示条右边显示「実験をやめる」；确认框开着时评分面板不接受输入。
    // 实验结束 / 回到空闲 → 关掉确认框（「やめる」之后后端进入 done，就是这里关的）
    private void UpdateQuitUi()
    {
        if (_quit == null) return;
        var st = _st;
        bool live = _active && st != null && st.mode == "sequence" && st.phase != "done" && st.phase != "idle";
        if (!live)
        {
            if (_quit.ConfirmOpen) _quit.Close();
            _quit.HideOffer();
        }
        else if (_pauseRoot != null && _pauseRoot.activeSelf && (_rating == null || !_rating.Visible))
            _quit.ShowOffer(_pauseRoot.transform, ((RectTransform)_pauseRoot.transform).sizeDelta.x);
        else _quit.HideOffer();
        if (_rating != null) _rating.Suspended = _quit.ConfirmOpen;
        _quit.Tick();
    }

    // 评分面板上的「実験をやめる」：确认框朝向评分面板（它固定在全景正前方）
    private void OpenQuit(string from)
    {
        if (_quit == null || !InSequence(_st)) return;
        GameObject panel = _rating != null ? _rating.VisibleRoot : null;
        Vector3 fwd = panel != null ? panel.transform.forward
                    : (_pauseRoot != null && _pauseRoot.activeSelf ? _pauseRoot.transform.forward : Vector3.zero);
        _quit.Open(from, fwd);
    }

    // 确认框里按了「やめる」：打点 subject_quit（后端按 participant_request 停止，数据保留）。之后等后端进入 done
    private void OnQuitConfirmed(string from)
    {
        _events?.Add(_curId ?? "", "subject_quit", $"from={from} phase={_st?.phase}", NowMs());
        Debug.Log($"[StimPlayer] 受试者确认退出（from={from}）：打点 subject_quit");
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

#if UNITY_EDITOR
    // ── 编辑器截图钩子（Assets/Editor/M1UiSnapshot.cs 用；只在编辑器里编译，设备上不存在）──────
    // 编辑模式下没有 OVRCameraRig、没有后端：用替身眼睛 Transform + 相机，走真实的 BuildUi / Apply /
    // UpdateIdleCard / UpdateBreakText / UpdatePauseNote，布局与文案的改动会直接反映到截图里。
    private Transform _snapEye;

    /// <summary>用替身眼睛与相机建 UI（真实的 BuildUi）。返回自评面板。</summary>
    public RatingPanel EditorSnapshotInit(Transform eye, Camera cam)
    {
        _snapEye = eye;
        _eyeCamera = cam;
        if (_gray == null)
        {
            _gray = new Texture2D(4, 2, TextureFormat.RGB24, false);
            _grayNow = -1f;
            SetGrayLevel(grayLevel);
        }
        if (_fixRoot == null) BuildUi();
        return _rating;
    }

    public string EditorLang { get => _lang; set => _lang = value; }
    public GameObject EditorFixRoot => _fixRoot;
    public GameObject EditorIdleRoot => _idleRoot;
    public GameObject EditorPauseRoot => _pauseRoot;
    public GameObject EditorCardRoot => _card != null ? _card.Root : null;
    public GameObject EditorConnRoot => _conn != null ? _conn.Root : null;
    public ConnectionPanel EditorConn => _conn;

    /// <summary>指导语翻到第 page 页（0 起）。sent = 已按过最后一页的「开始」。</summary>
    public void EditorInstrPage(int page, bool sent = false)
    {
        _instrPage = page;
        _instrSentAt = sent ? Time.realtimeSinceStartup : -1f;
        RefreshCard();
    }

    /// <summary>受试者长按 B 1.5 秒（真实的 RequestSubjectPause：本地立即显示，事件队列在编辑器里不存在就不打点）。</summary>
    public void EditorSubjectPause() => RequestSubjectPause(1500, "B");

    /// <summary>喂一份后端播放状态（与 GET /api/stimlib/playback 同形的 JSON），走真实的 Apply。</summary>
    public void EditorApplyState(string json) => Apply(JsonUtility.FromJson<PbState>(json));

    /// <summary>空闲卡用的连接 / blendshape 状态。</summary>
    public void EditorSetBackend(bool connected, string pollError, bool feaOk)
    {
        float now = Time.realtimeSinceStartup;
        _lastPollOkAt = connected ? now : now - 100f;
        _lastPollError = pollError ?? "";
        _feaTimes.Clear();
        if (feaOk)
        {
            _lastFtSrc = 1;
            _feaLastValidAt = now;
            for (int i = 449; i >= 0; i--) _feaTimes.Enqueue(now - i / 90f);
        }
        else
        {
            _lastFtSrc = 0;
            _feaLastValidAt = -10f;
        }
        _clockKnown = connected;
        _clockOffset = connected ? 12 : 0;
        _lastRttMs = connected ? 48 : -1;
    }

    /// <summary>跑一遍每帧更新的 UI（空闲卡 / 休息倒计时 / 暂停提示），节流计时清零。</summary>
    public void EditorTickUi()
    {
        _idleNextRefresh = 0f;
        _breakNextRefresh = 0f;
        _cardNextRefresh = 0f;
        UpdateIdleCard();
        UpdateBreakText();
        UpdateCard();
        UpdatePauseNote();
    }

    /// <summary>刺激加载超过 1.5 秒时的「加载中…」（LoadingHint 的那一步）。</summary>
    public void EditorShowLoading() => ShowFixation(true, LoadingText);

    /// <summary>刺激加载失败（真实的 Fail：「加载失败，正在重试…」）。</summary>
    public void EditorFail(string why) => Fail(why);

    /// <summary>回到空闲：收起自评 / 注视点 / 暂停提示，还原天空盒。</summary>
    public void EditorReset()
    {
        Release();
        _st = null;
        _hsState = "";
        _hsError = "";
        _ratedKey = "";
        _instrRun = "";
        _phaseSeen = "";
        _subjPauseAt = -1f;
        _subjPauseSeenPaused = false;
        HideCard();
        _conn?.EditorReset();
        if (_pauseRoot != null) _pauseRoot.SetActive(false);
        if (_idleRoot != null) _idleRoot.SetActive(false);
        if (_fixRoot != null) _fixRoot.SetActive(false);
    }
#endif
}
