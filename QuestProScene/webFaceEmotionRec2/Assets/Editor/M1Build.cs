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
//   - 规格 v3 §K6（2026-11-25）：打包前写 Assets/Resources/build_info.json
//       {"git_rev": "<git rev-parse --short HEAD>", "dirty": <Unity 工程（Assets / Packages / ProjectSettings）
//        有未提交改动>, "built_ms": <UTC 毫秒>, "version": "<bundleVersion>"}
//     头显在 playback/status 的 build_rev 里回报（git_rev，dirty 时加 -dirty）。dirty 不算 DevAgentSettings.asset
//     （Meta 编辑器反复改写、打包时被 M1DevAgentScrub 清空，不影响 APK）和 build_info.json 自己。
//     打包结束（成功或失败）后删掉该文件：它只属于这一个 APK，不留在工作区里（否则 git status 永远不干净）。
//     git 不可用时 git_rev 为空串（头显报 build_rev ""），照常打包。
//   - 规格 v3 §P2（2026-11-25）：局域网自动发现要 ACCESS_WIFI_STATE + CHANGE_WIFI_MULTICAST_STATE（WifiManager.MulticastLock）。
//     它们写在 Assets/Plugins/Android/AndroidManifest.xml（ProjectSettings useCustomMainManifest: 1 = 打包用的主清单）；
//     M1ManifestGuard 在 Gradle 工程生成后（排在 Meta / Oculus 的清单补丁之后）再检查一遍 unityLibrary 的清单，缺了就补上并写日志。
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
        string rev = WriteBuildInfo(version);
        BuildReport report;
        try
        {
            Debug.Log($"[M1Build] 开始构建 {PackageName} {version}（versionCode {versionCode}，build_rev {rev}）→ {apk}");
            report = BuildPipeline.BuildPlayer(opts);
        }
        finally
        {
            DeleteBuildInfo();
        }
        BuildSummary s = report.summary;
        if (s.result != BuildResult.Succeeded)
        {
            msg = $"构建失败：result={s.result} errors={s.totalErrors} warnings={s.totalWarnings}";
            return false;
        }
        msg = $"构建成功：{apk}（{s.totalSize / (1024f * 1024f):0.0} MB，{s.totalTime.TotalSeconds:0} s，"
              + $"version {version} / code {versionCode}，build_rev {rev}）";
        return true;
    }

    // ── build_info.json ─────────────────────────────────────────────
    public const string BuildInfoAsset = "Assets/Resources/build_info.json";

    [Serializable] private class BuildInfo { public string git_rev; public bool dirty; public long built_ms; public string version; }

    /// <summary>写 Assets/Resources/build_info.json 并导入，返回 build_rev（git_rev[-dirty]，git 不可用时 "?"）。</summary>
    public static string WriteBuildInfo(string version)
    {
        string proj = Path.GetDirectoryName(Application.dataPath) ?? ".";
        string rev = (Git(proj, "rev-parse --short HEAD", out bool ok) ?? "").Trim();
        if (!ok) rev = "";
        bool dirty = false;
        string st = Git(proj, "status --porcelain -- Assets Packages ProjectSettings", out bool ok2);
        if (ok2 && st != null)
        {
            foreach (string raw in st.Split('\n'))
            {
                string line = raw.Trim().Trim('"');
                if (line.Length == 0) continue;
                if (line.EndsWith("DevAgentSettings.asset") || line.Contains("build_info.json")) continue;
                dirty = true;
                Debug.Log("[M1Build] 未提交改动：" + line);
                break;
            }
        }
        var info = new BuildInfo
        {
            git_rev = rev, dirty = dirty, built_ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), version = version,
        };
        string full = Path.Combine(proj, BuildInfoAsset);
        Directory.CreateDirectory(Path.GetDirectoryName(full) ?? ".");
        File.WriteAllText(full, JsonUtility.ToJson(info));
        AssetDatabase.ImportAsset(BuildInfoAsset, ImportAssetOptions.ForceSynchronousImport | ImportAssetOptions.ForceUpdate);
        string buildRev = rev.Length > 0 ? rev + (dirty ? "-dirty" : "") : "?";
        Debug.Log($"[M1Build] 写入 {BuildInfoAsset}：git_rev={rev} dirty={dirty}" + (ok ? "" : "（git 不可用）"));
        return buildRev;
    }

    public static void DeleteBuildInfo()
    {
        if (AssetDatabase.DeleteAsset(BuildInfoAsset)) return;
        try   // 没被导入（异常中断）时直接删文件
        {
            string proj = Path.GetDirectoryName(Application.dataPath) ?? ".";
            foreach (string p in new[] { BuildInfoAsset, BuildInfoAsset + ".meta" })
            {
                string full = Path.Combine(proj, p);
                if (File.Exists(full)) File.Delete(full);
            }
        }
        catch (Exception e) { Debug.LogWarning("[M1Build] 删除 build_info.json 失败：" + e.Message); }
    }

    // 在 dir 下跑一条 git 命令，返回标准输出（失败 ok = false）
    private static string Git(string dir, string args, out bool ok)
    {
        ok = false;
        try
        {
            var psi = new System.Diagnostics.ProcessStartInfo("git", "-C \"" + dir + "\" " + args)
            {
                UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true,
            };
            using (var p = System.Diagnostics.Process.Start(psi))
            {
                if (p == null) return null;
                string o = p.StandardOutput.ReadToEnd();
                p.StandardError.ReadToEnd();
                if (!p.WaitForExit(20000)) { try { p.Kill(); } catch { } return null; }
                ok = p.ExitCode == 0;
                return o;
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning($"[M1Build] git {args} 失败：{e.Message}");
            return null;
        }
    }
}

/// <summary>
/// Gradle 工程生成后确认 unityLibrary/src/main/AndroidManifest.xml 里有 App 运行时要用的权限（规格 v3 §P2：局域网发现）。
/// 正常情况下它们来自 Assets/Plugins/Android/AndroidManifest.xml，这里只是兜底：缺了就补上并写日志（不让打出的 APK 静默缺权限）。
/// callbackOrder 排在 OVRGradleGeneration（99999）之后。
/// </summary>
public class M1ManifestGuard : UnityEditor.Android.IPostGenerateGradleAndroidProject
{
    public static readonly string[] RequiredPermissions =
    {
        "android.permission.INTERNET",
        "android.permission.ACCESS_WIFI_STATE",
        "android.permission.CHANGE_WIFI_MULTICAST_STATE",
    };

    public int callbackOrder => 100000;

    public void OnPostGenerateGradleAndroidProject(string path)
    {
        string file = Path.Combine(path, "src", "main", "AndroidManifest.xml");
        try
        {
            if (!File.Exists(file)) { Debug.LogWarning("[M1Build] 找不到 Gradle 清单：" + file); return; }
            const string ns = "http://schemas.android.com/apk/res/android";
            var doc = new System.Xml.XmlDocument();
            doc.Load(file);
            var root = doc.DocumentElement;
            if (root == null) return;
            var have = new System.Collections.Generic.HashSet<string>();
            foreach (System.Xml.XmlNode n in doc.SelectNodes("/manifest/uses-permission"))
                if (n is System.Xml.XmlElement el) have.Add(el.GetAttribute("name", ns));
            int added = 0;
            foreach (string p in RequiredPermissions)
            {
                if (have.Contains(p)) continue;
                var el = doc.CreateElement("uses-permission");
                el.SetAttribute("name", ns, p);
                root.AppendChild(el);
                added++;
                Debug.LogWarning("[M1Build] Gradle 清单缺权限，已补上：" + p + "（检查 Assets/Plugins/Android/AndroidManifest.xml）");
            }
            if (added > 0) doc.Save(file);
            Debug.Log($"[M1Build] Gradle 清单权限检查：{string.Join(", ", RequiredPermissions)}" + (added > 0 ? $"（补了 {added} 个）" : " 都在"));
        }
        catch (Exception e)
        {
            Debug.LogWarning("[M1Build] Gradle 清单权限检查失败：" + e.Message);
        }
    }
}
