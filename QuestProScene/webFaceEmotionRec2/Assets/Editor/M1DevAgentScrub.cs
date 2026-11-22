// M1DevAgentScrub.cs
// 打包时把 Meta DevAgent（Immersive Debugger 的 AI 助手）的连接凭据从 APK 里抹掉（审计 U16）。
//
// 为什么不能只改 YAML：Assets/Resources/DevAgentSettings.asset 在 Resources 下，一定会被打进包；
// 而 Meta 的编辑器代码会反复往里写凭据——
//   - Settings.SyncSettingsIfNeeded（编辑器每次加载）：accessToken 为空就向本机 AgentBridge 要一个写进去并存盘；
//   - DevAgentBuildProcessor.OnPreprocessBuild（callbackOrder 1）：不管 enabled 是什么，都把服务器 token
//     和本机局域网 IP 注入进去，打完包 OnPostprocessBuild 再还原。
// 手工清空 YAML 下次打开编辑器 / 下次打包就又回来了，只能在打包流程里、Meta 注入**之后**再抹一遍。
//
// 做法（IPreprocessBuildWithReport / IPostprocessBuildWithReport 都按 callbackOrder 从小到大执行）：
//   - M1DevAgentSnapshot（order -1000，最先跑）：记下打包前的原值；打包成功后（仍在 Meta 还原之前）
//     确认资产还是清空状态，不是就报错（说明有别的处理器在我们之后又注入了）；
//   - M1DevAgentScrub（order 1000，在 Meta 注入之后）：accessToken / serverAddress 清空、enabled 关掉，
//     内存和磁盘都改（打包用的是哪一份都安全）；打包成功后（在 Meta 还原之后）写回原值并存盘，
//     编辑器里的 DevAgent 照常可用，磁盘上的资产与打包前一致。
//   打包失败时 Unity 不调 OnPostprocessBuild：资产保持清空状态，下次打开编辑器 Meta 会自己补回 token。
// 采集 APK 用不到 DevAgent。确实要在头显上用 DevAgent 调试时，设环境变量 M1_KEEP_DEVAGENT=1 再打包。
//
// 注意：这只管「不打进 APK」。磁盘上的 DevAgentSettings.asset 平时仍含 Meta 写入的 token，提交前要还原或忽略它。

using System;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

/// <summary>DevAgentSettings 资产的读写与打包前快照（两个处理器共用）。</summary>
public static class M1DevAgentSettings
{
    public const string AssetPath = "Assets/Resources/DevAgentSettings.asset";
    public const string KeepEnvVar = "M1_KEEP_DEVAGENT";

    public struct Values
    {
        public bool enabled;
        public string serverAddress;
        public string accessToken;
        public override string ToString() =>
            $"enabled={enabled} serverAddress={(string.IsNullOrEmpty(serverAddress) ? "<空>" : "<有>")} "
            + $"accessToken={(string.IsNullOrEmpty(accessToken) ? "<空>" : "<有>")}";
    }

    internal static bool HaveSnapshot;
    internal static Values Snapshot;
    internal static bool Scrubbed;

    public static bool KeepDevAgent => Environment.GetEnvironmentVariable(KeepEnvVar) == "1";

    private static ScriptableObject Load() => AssetDatabase.LoadAssetAtPath<ScriptableObject>(AssetPath);

    /// <summary>读当前（内存中的）值；资产不存在或字段对不上时返回 false。</summary>
    public static bool TryRead(out Values v)
    {
        v = default;
        var asset = Load();
        if (asset == null) return false;
        var so = new SerializedObject(asset);
        var en = so.FindProperty("enabled");
        var addr = so.FindProperty("serverAddress");
        var tok = so.FindProperty("accessToken");
        if (tok == null)
        {
            Debug.LogWarning($"[M1Build] {AssetPath} 里找不到 accessToken 字段（Meta SDK 改了结构？），无法检查 DevAgent 凭据");
            return false;
        }
        v.enabled = en != null && en.boolValue;
        v.serverAddress = addr != null ? addr.stringValue : "";
        v.accessToken = tok.stringValue;
        return true;
    }

    /// <summary>写入并存盘（内存和磁盘一致）。</summary>
    public static bool Write(Values v)
    {
        var asset = Load();
        if (asset == null) return false;
        var so = new SerializedObject(asset);
        var en = so.FindProperty("enabled");
        var addr = so.FindProperty("serverAddress");
        var tok = so.FindProperty("accessToken");
        if (tok == null) return false;
        if (en != null) en.boolValue = v.enabled;
        if (addr != null) addr.stringValue = v.serverAddress ?? "";
        tok.stringValue = v.accessToken ?? "";
        so.ApplyModifiedPropertiesWithoutUndo();
        EditorUtility.SetDirty(asset);
        AssetDatabase.SaveAssetIfDirty(asset);
        return true;
    }
}

/// <summary>最先跑：记下打包前（Meta 注入之前）的原值；打包成功后在 Meta 还原之前确认 APK 用的是清空后的值。</summary>
public class M1DevAgentSnapshot : IPreprocessBuildWithReport, IPostprocessBuildWithReport
{
    public int callbackOrder => -1000;

    public void OnPreprocessBuild(BuildReport report)
    {
        M1DevAgentSettings.Scrubbed = false;
        M1DevAgentSettings.HaveSnapshot = M1DevAgentSettings.TryRead(out M1DevAgentSettings.Snapshot);
    }

    public void OnPostprocessBuild(BuildReport report)
    {
        if (!M1DevAgentSettings.Scrubbed) return;
        if (M1DevAgentSettings.TryRead(out var now) && (!string.IsNullOrEmpty(now.accessToken) || now.enabled))
            Debug.LogError($"[M1Build] 打包结束时 DevAgentSettings 又被写入了凭据（{now}）：APK 里可能带着 DevAgent token，"
                           + "检查是否有 callbackOrder > 1000 的打包处理器");
    }
}

/// <summary>在 Meta DevAgentBuildProcessor（order 1）之后清空凭据；打包成功后（Meta 还原之后）写回原值。</summary>
public class M1DevAgentScrub : IPreprocessBuildWithReport, IPostprocessBuildWithReport
{
    public int callbackOrder => 1000;

    public void OnPreprocessBuild(BuildReport report)
    {
        M1DevAgentSettings.Scrubbed = false;
        if (M1DevAgentSettings.KeepDevAgent)
        {
            Debug.LogWarning($"[M1Build] {M1DevAgentSettings.KeepEnvVar}=1：保留 DevAgent 凭据，APK 里会带 accessToken");
            return;
        }
        if (!M1DevAgentSettings.TryRead(out _)) return;    // 没有这个资产：没什么可抹的

        var blank = new M1DevAgentSettings.Values { enabled = false, serverAddress = "", accessToken = "" };
        if (!M1DevAgentSettings.Write(blank) || !M1DevAgentSettings.TryRead(out var after)
            || !string.IsNullOrEmpty(after.accessToken) || after.enabled)
            throw new BuildFailedException($"[M1Build] 清空 {M1DevAgentSettings.AssetPath} 的 DevAgent 凭据失败，停止打包（不能把 token 打进 APK）");
        M1DevAgentSettings.Scrubbed = true;
        Debug.Log("[M1Build] 已清空 DevAgentSettings 的 accessToken / serverAddress 并关闭 DevAgent（不打进 APK）");
    }

    public void OnPostprocessBuild(BuildReport report)
    {
        if (!M1DevAgentSettings.Scrubbed) return;
        M1DevAgentSettings.Scrubbed = false;
        if (!M1DevAgentSettings.HaveSnapshot) return;
        if (M1DevAgentSettings.Write(M1DevAgentSettings.Snapshot))
            Debug.Log("[M1Build] 已把 DevAgentSettings 还原成打包前的值（编辑器里的 DevAgent 照常可用）");
    }
}
