// M1Build.cs
// 采集用 APK 的可复现构建（接口约定 2026-11-22 §1.1）。
//
// 命令行（编辑器必须先关掉本工程；tools/quest.ps1 build 封装了这条）：
//   Unity.exe -batchmode -quit -projectPath QuestProScene/webFaceEmotionRec2 -buildTarget Android
//             -executeMethod M1Build.BuildAndroid -logFile QuestProScene/Builds/build.log
// 菜单：M1/Build Android APK（失败只弹窗，不退出编辑器）。
//
// 做的事（一律用 PlayerSettings / EditorBuildSettings API，不手改 ProjectSettings 的 YAML）：
//   - 场景列表 = Assets/Scenes/SampleScene.unity（以前是空列表，会打出没有 OVRCameraRig 的 Untitled 场景）；
//   - 切到 Android；IL2CPP + ARM64；minSdk 32、targetSdk 34（Meta 推荐值）；
//   - 包名固定 com.DefaultCompany.webFaceEmotionRec2（沿用已安装的包名，adb install -r 后已授予的权限保留）；
//   - bundleVersionCode = 当前 Unix 时间（分钟），bundleVersion = 0.2.<yyyyMMddHHmm>（运行时 Application.version，
//     头显在 playback/status 的 app_version 里回报）；
//   - 输出 <仓库根>/QuestProScene/Builds/m1collect.apk。
// 失败时 batchmode 下 EditorApplication.Exit(1)。
// Meta DevAgent 的 accessToken / 本机 IP 不会打进 APK：M1DevAgentScrub 在每次打包（不只是这里的入口）时清空，
// 打完再还原（见 M1DevAgentScrub.cs）。

using System;
using System.IO;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

public static class M1Build
{
    public const string PackageName = "com.DefaultCompany.webFaceEmotionRec2";
    public const string ScenePath = "Assets/Scenes/SampleScene.unity";
    private const int MinSdk = 32;
    private const int TargetSdk = 34;

    /// <summary>APK 输出路径：仓库根/QuestProScene/Builds/m1collect.apk。</summary>
    public static string ApkPath =>
        Path.GetFullPath(Path.Combine(Application.dataPath, "..", "..", "Builds", "m1collect.apk"));

    /// <summary>-batchmode -executeMethod 入口。失败时以退出码 1 结束 Unity。</summary>
    public static void BuildAndroid()
    {
        bool ok;
        string msg;
        try
        {
            ok = DoBuild(out msg);
        }
        catch (Exception e)
        {
            ok = false;
            msg = "构建异常：" + e;
        }
        if (ok) Debug.Log("[M1Build] " + msg);
        else
        {
            Debug.LogError("[M1Build] " + msg);
            if (Application.isBatchMode) EditorApplication.Exit(1);
        }
    }

    [MenuItem("M1/Build Android APK")]
    public static void BuildAndroidMenu()
    {
        bool ok;
        string msg;
        try
        {
            ok = DoBuild(out msg);
        }
        catch (Exception e)
        {
            ok = false;
            msg = "构建异常：" + e;
        }
        if (ok)
        {
            Debug.Log("[M1Build] " + msg);
            EditorUtility.RevealInFinder(ApkPath);
        }
        else
        {
            Debug.LogError("[M1Build] " + msg);
            EditorUtility.DisplayDialog("M1 Build", msg, "OK");
        }
    }

    private static bool DoBuild(out string msg)
    {
        if (!File.Exists(Path.Combine(Path.GetDirectoryName(Application.dataPath) ?? "", ScenePath)))
        {
            msg = "找不到场景 " + ScenePath;
            return false;
        }

        // 1. 平台
        if (EditorUserBuildSettings.activeBuildTarget != BuildTarget.Android)
        {
            Debug.Log("[M1Build] 切换平台 → Android");
            if (!EditorUserBuildSettings.SwitchActiveBuildTarget(BuildTargetGroup.Android, BuildTarget.Android))
            {
                msg = "切换到 Android 平台失败（是否安装了 Android Build Support 模块？）";
                return false;
            }
        }

        // 2. 场景列表（同时写进 EditorBuildSettings，手动 Build 也带上）
        EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene(ScenePath, true) };

        // 3. PlayerSettings
        var android = NamedBuildTarget.Android;
        PlayerSettings.SetApplicationIdentifier(android, PackageName);
        PlayerSettings.SetScriptingBackend(android, ScriptingImplementation.IL2CPP);
        PlayerSettings.Android.targetArchitectures = AndroidArchitecture.ARM64;
        PlayerSettings.Android.minSdkVersion = (AndroidSdkVersions)MinSdk;
        PlayerSettings.Android.targetSdkVersion = (AndroidSdkVersions)TargetSdk;
        EditorUserBuildSettings.buildAppBundle = false;

        DateTime now = DateTime.Now;
        int versionCode = (int)(DateTimeOffset.UtcNow.ToUnixTimeSeconds() / 60);
        string version = "0.2." + now.ToString("yyyyMMddHHmm");
        PlayerSettings.Android.bundleVersionCode = versionCode;
        PlayerSettings.bundleVersion = version;

        // 4. 构建
        string apk = ApkPath;
        Directory.CreateDirectory(Path.GetDirectoryName(apk) ?? ".");
        var opts = new BuildPlayerOptions
        {
            scenes = new[] { ScenePath },
            locationPathName = apk,
            target = BuildTarget.Android,
            targetGroup = BuildTargetGroup.Android,
            options = BuildOptions.None,
        };
        Debug.Log($"[M1Build] 开始构建 {PackageName} {version}（versionCode {versionCode}）→ {apk}");
        BuildReport report = BuildPipeline.BuildPlayer(opts);
        BuildSummary s = report.summary;
        if (s.result != BuildResult.Succeeded)
        {
            msg = $"构建失败：result={s.result} errors={s.totalErrors} warnings={s.totalWarnings}";
            return false;
        }
        msg = $"构建成功：{apk}（{s.totalSize / (1024f * 1024f):0.0} MB，{s.totalTime.TotalSeconds:0} s，"
              + $"version {version} / code {versionCode}）";
        return true;
    }
}
