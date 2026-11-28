// KeepHeadsetAwake.cs
// 采集期间不让头显息屏：显示超时关掉，失焦也继续跑。
//
// 为什么需要：一次 blendshape 时序采集要连续几分钟到十几分钟，中途息屏会让
// OVRFaceExpressions 停止更新、/api/fea 断流，时间轴上就多出一段空洞
// （切窗脚本会因此断段，白采一段）。
//
// **不需要挂到任何 GameObject**：用 [RuntimeInitializeOnLoadMethod] 在场景加载后
// 自动创建一个常驻对象。之前几次踩过「脚本没挂进场景所以完全没生效」的坑，
// 这种全局性的设置不该依赖人去记得挂。
//
// 能做到与做不到，说清楚：
//   ✔ 关闭显示超时（Screen.sleepTimeout）—— 一直亮着不自动黑屏
//   ✘ Application.runInBackground 在 Android 上**不起作用**（Unity 文档写明忽略）。头显失焦（弹出系统菜单）
//     时 App 仍在跑，靠的是 AndroidManifest 里的 com.oculus.vr.focusaware，不是这个属性。下面仍设置它，
//     只是为了编辑器 / PC 上的行为一致。
//   ✘ focusaware 只保证 App 继续跑、继续回报，**面部追踪照样停**：受试者按手柄 Meta 键打开系统菜单
//     （或系统弹窗挡住 App）期间没有 blendshape。StimulusPlayer 把它作为 app_focus = false / focus_lost_ms 回报
//     （约定 §1.5），后端立即按 app_unfocused 自动暂停并提示操作员（以前要等 4 秒、笼统地报 fea_stalled）。
//   ✘ **摘下头显时的自动休眠管不了**：那是接近传感器 + 系统电源策略，
//     App 层无权覆盖。需要在设备侧处理：
//       - 头显 设置 → 电源/显示 里把息屏时间调长；
//       - 开发者模式下可用（tools/quest.ps1 prox off|on 封装了这两条）：
//           adb shell am broadcast -a com.oculus.vrpowermanager.prox_close          # 停用接近传感器（摘下也不睡）
//           adb shell am broadcast -a com.oculus.vrpowermanager.automation_disable  # 恢复正常
//         注意 prox_open 不是「恢复」：它模拟「头显被摘下」，会让头显进入休眠、blendshape 断流。
//     停用传感器后，摘下头显就不会在数据里表现为一段干净的暂停（后端靠 user_present 判断戴没戴），
//     实验中是否停用由操作员权衡。

using UnityEngine;

public class KeepHeadsetAwake : MonoBehaviour
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Bootstrap()
    {
        var go = new GameObject("~KeepHeadsetAwake");
        go.AddComponent<KeepHeadsetAwake>();
        DontDestroyOnLoad(go);       // 跨场景常驻，切场景也不失效
    }

    private void Awake()
    {
        Apply("startup");
    }

    // 系统在恢复焦点/从后台回来时可能把 wake lock 收回去，这里重新申明一次
    private void OnApplicationFocus(bool hasFocus)
    {
        if (hasFocus) Apply("focus");
    }

    private void OnApplicationPause(bool paused)
    {
        if (!paused) Apply("resume");
    }

    private static void Apply(string reason)
    {
        Screen.sleepTimeout = SleepTimeout.NeverSleep;
        Application.runInBackground = true;          // Android 上无效（见文件头），仅编辑器 / PC 生效
        Debug.Log($"[KeepAwake] 已关闭显示超时（{reason}）；"
                  + "注意：摘下头显触发的休眠属系统电源策略，App 无法覆盖。");
    }
}
