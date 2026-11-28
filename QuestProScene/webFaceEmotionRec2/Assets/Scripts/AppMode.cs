// AppMode.cs
// 头显 App 的运行模式开关（接口约定 2026-11-22 §1.3）。
//
// CollectionOnly = true（默认，采集用 APK）：
//   - VRStimulusControlPanel 不自动实例化（它的把手 / 激光会出现在刺激视野里，B/Start 还会唤出生成控制台）；
//   - StimulusPlayer 启动时禁用场景里的 VREmotionSelectionUI 和 QuestProFaceCapture（连同它们的激光、面板、
//     /api/fea 单帧推流、A 键写 JSON），只留 StimulusPlayer 自己的 blendshape 批量上传；
//   - HeadsetViewStreamer 保留（操作员看头显视角用）。
// 想跑旧的「情感偏好生成」流程（Path A，靠 QuestProFaceCapture 推 /api/fea）时，把它改成 false 重新打包。

public static class AppMode
{
    /// <summary>只做刺激库采集：关掉旧 UI 与旧采集脚本。</summary>
    public static bool CollectionOnly = true;
}
