// M1UiSnapshot.cs
// 采集 APK 里受试者能看到的每一种 UI 状态渲染成 PNG，不戴头显也能看布局。
//
// 命令行（编辑器必须先关掉本工程；不要加 -nographics，要真渲染）：
//   Unity.exe -batchmode -quit -projectPath QuestProScene/webFaceEmotionRec2
//             -executeMethod M1UiSnapshot.RenderAll -snapshotOut <目录> -snapshotLang ja|zh|en
//             [-snapshotPano <全景 jpg>] -logFile <日志>
// 菜单：M1/UI Snapshot (render all, ja)。
//
// 做法：新建空场景，放一个替身「中心眼」（高 1.6 m，朝 +Z）和相机，挂一个 StimulusPlayer，
// 通过 #if UNITY_EDITOR 钩子（StimulusPlayer.Editor* / RatingPanel.Editor* / ModernButton.EditorSnap）
// 走真实的 BuildUi / Apply / RatingPanel.Show / OnButton / UpdateIdleCard / UpdatePauseNote 代码，
// 所以改了布局或文案，重新跑一遍就能看到。
//
// 每个状态输出：
//   <state>.png             受试者一只眼看到的画面：1600×1600，垂直 / 水平 FOV 96°（≈ Quest Pro 单眼视场；
//                           真机单眼面板 1800×1920、中心约 22 px/°，这里约 12.6 px/°，只看构图与位置，清晰度看 detail）
//   <state>_detail_<x>.png  正交相机正对每块可见面板（1 画布单位 ≈ 1 px），看文字细节
// manifest.json：每张图、每块面板的距离 / 宽高（m、°）、每个自评按钮的尺寸（m、°）与最近间距、
// 每段文字的 em 高度（°、真机约合 px）与是否溢出。
// mimicry_screen 是占位：真实的 MimicryClipPresenter 需要视频，这里只按它的默认参数（宽 1.2 m、16:9、2.0 m）摆一块面片。
// 规格 v3 §K8 新增：instructions_p1..p5 / instructions_sent / instructions_subject_pause、posed_intro、posed_ready(_neutral)、
// posed_hold、end_done / end_stopped、fixation_practice / fixation_closing、rating_full_practice / rating_quick_practice、
// pause_subject / pause_subject_local / pause_subject_rating / pause_subject_break。
// 规格 v3 §P2 新增：idle_disconnected_found、idle_conn_hover、conn_connected / conn_testing / conn_failed_usb / conn_discovered /
// conn_none_found / conn_switched_lan / conn_failover（ConnectionPanel.Editor* 喂假状态，不开 UDP 端口、不发请求、不写 PlayerPrefs）；
// fixation_closing_no_count、instructions_p5_no_practice（练习 / 结束刺激的文字只在 run.n_practice / n_closing > 0 时出现）。
// 另有 -executeMethod M1UiSnapshot.CheckBuildInfo：写 build_info.json → Resources.Load 读回 → 删除（验证 build_rev）。

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.UI;

public static class M1UiSnapshot
{
    // 默认输出到 QuestProScene/Logs/ui_snapshots（与 prox_state.json 同级，已被 .gitignore 的 QuestProScene/**/Logs/ 忽略）；
    // 命令行 -snapshotOut 可覆盖
    public static string DefaultOut =>
        Path.GetFullPath(Path.Combine(Application.dataPath, "../../Logs/ui_snapshots"));

    private const int EyePx = 1600;          // 方形单眼视图
    private const float EyeFov = 96f;        // 垂直 = 水平（aspect 1）
    private const float EyeHeight = 1.6f;
    private const float DevicePpd = 22f;     // Quest Pro 中心视场约 22 px/°（换算「真机约合几个像素」用）
    private const int DetailMaxPx = 2600;
    private static readonly Color IdleBg = new Color(0.22f, 0.22f, 0.24f);
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;

    // ── manifest ──
    [Serializable] private class Manifest
    {
        public string generated, lang, font, scene_note;
        public EyeInfo eye = new EyeInfo();
        public List<Shot> shots = new List<Shot>();
        public List<BtnInfo> rating_buttons = new List<BtnInfo>();
    }
    [Serializable] private class EyeInfo
    {
        public int width_px, height_px; public float fov_v_deg, fov_h_deg, eye_height_m, px_per_deg_center, device_px_per_deg;
        public string note;
    }
    [Serializable] private class Shot
    {
        public string state, file, description;
        public List<string> detail_files = new List<string>();
        public List<PanelInfo> panels = new List<PanelInfo>();
        public List<TextInfo> texts = new List<TextInfo>();
    }
    [Serializable] private class PanelInfo
    {
        public string name; public float canvas_w, canvas_h, width_m, height_m, distance_m, center_y_offset_m,
            width_deg, height_deg, center_pitch_deg; public bool fully_in_eye_view;
    }
    [Serializable] private class TextInfo
    {
        public string panel, path, text; public int font_size; public float em_m, distance_m, em_deg, em_device_px;
        public float rect_w, rect_h, preferred_w, preferred_h; public int lines, explicit_lines;
        public bool wrapped, overflow_v, overflow_h;
    }
    [Serializable] private class BtnInfo
    {
        public string mode, kind, label; public int idx; public float canvas_w, canvas_h, width_m, height_m, width_deg, height_deg,
            min_gap_m, min_gap_deg, label_font_size, label_em_deg, label_preferred_w; public bool label_overflow;
    }

    // ── 入口 ──
    public static void RenderAll()
    {
        string outDir = Arg("-snapshotOut") ?? DefaultOut;
        string lang = Arg("-snapshotLang") ?? "ja";
        string pano = Arg("-snapshotPano");
        try
        {
            int n = Run(outDir, lang, pano);
            Debug.Log($"[M1UiSnapshot] 完成：{n} 个状态 → {outDir}");
        }
        catch (Exception e)
        {
            Debug.LogError("[M1UiSnapshot] 失败：" + e);
            if (Application.isBatchMode) EditorApplication.Exit(1);
        }
    }

    [MenuItem("M1/UI Snapshot (render all, ja)")]
    public static void RenderAllMenu()
    {
        if (!EditorSceneManager.SaveCurrentModifiedScenesIfUserWantsTo()) return;
        string prev = EditorSceneManager.GetActiveScene().path;
        try { Run(DefaultOut, "ja", null); EditorUtility.RevealInFinder(DefaultOut); }
        finally { if (!string.IsNullOrEmpty(prev)) EditorSceneManager.OpenScene(prev); }
    }

    private static string Arg(string name)
    {
        var a = Environment.GetCommandLineArgs();
        for (int i = 0; i < a.Length - 1; i++) if (a[i] == name) return a[i + 1];
        return null;
    }

    // ── 状态表 ──
    private class State { public string name, desc; public Action setup; }

    private static StimulusPlayer _p;
    private static RatingPanel _r;
    private static Camera _eye, _detail;
    private static string _lang;
    private static Texture2D _pano;

    private static string Js(string s) => "\"" + s + "\"";

    private static string Pb(string phase, string mode = "sequence", string stim = null, bool paused = false,
                             string extra = "", bool reqLabel = true, bool askInt = true, string trialClass = "immersive")
    {
        var s = "{\"version\":1,\"mode\":" + Js(mode) + ",\"phase\":" + Js(phase) + ",\"paused\":" + (paused ? "true" : "false")
              + ",\"lang\":" + Js(_lang)
              + ",\"rating_opts\":{\"require_label7\":" + (reqLabel ? "true" : "false") + ",\"ask_intensity\":" + (askInt ? "true" : "false") + "}";
        if (stim != null)
            s += ",\"stimulus\":{\"id\":\"SNAP_01\",\"kind\":\"skybox_image\",\"rating\":" + Js(stim)
               + ",\"trial_class\":" + Js(trialClass) + "}";
        if (extra.Length > 0) s += "," + extra;
        return s + "}";
    }

    // 指导语用的 run：预计 41 分钟、每 10 个试次休息、表演校准 2 轮、1 个练习试次（规格 v3 §A1 / §K2）
    private const string SnapRun = "\"run\":{\"run_id\":\"SNAP_RUN\",\"index\":0,\"total\":21,\"est_expected_s\":2460,"
                                 + "\"n_practice\":1,\"purpose\":\"formal\","
                                 + "\"settings\":{\"break_every\":10,\"posed_reps\":2,\"practice_ids\":[\"p01:image\"]}}";

    private static List<State> States(string bootLang)
    {
        var L = new List<State>();
        void Add(string n, string d, Action a) => L.Add(new State { name = n, desc = d, setup = a });

        // 自评：full（协议默认 require_label7 = ask_intensity = true）
        Add("rating_full_empty", "full SAM panel just shown (require_label7, ask_intensity)",
            () => _p.EditorApplyState(Pb("rating", stim: "full")));
        Add("rating_full_selected", "full: valence 6, arousal 3, emotion happy, intensity 4 selected; ray hovering 'sad'",
            () =>
            {
                _p.EditorApplyState(Pb("rating", stim: "full"));
                _r.EditorClick("valence", 5); _r.EditorClick("arousal", 2); _r.EditorClick("emotion", 3); _r.EditorClick("intensity", 3);
                _r.EditorHover("emotion", 5);
            });
        Add("rating_full_validation", "full: only valence chosen, subject pressed confirm -> validation message; hovering confirm",
            () =>
            {
                _p.EditorApplyState(Pb("rating", stim: "full"));
                _r.EditorClick("valence", 6);
                _r.EditorShowValidation();
                _r.EditorHover("confirm", 0);
            });
        Add("rating_full_neutral", "full: valence 5, arousal 5, emotion neutral selected -> intensity row greyed out, not required (posts 0)",
            () =>
            {
                _p.EditorApplyState(Pb("rating", stim: "full"));
                _r.EditorClick("valence", 4); _r.EditorClick("arousal", 4); _r.EditorClick("emotion", 4);
                _r.EditorHover(null, 0);
            });
        Add("rating_full_no_intensity","full with ask_intensity=false, require_label7=false (emotion optional)",
            () => _p.EditorApplyState(Pb("rating", stim: "full", reqLabel: false, askInt: false)));
        Add("rating_controller_hint", "full panel, no Touch controller connected -> 'pick up the controller' status",
            () => { _p.EditorApplyState(Pb("rating", stim: "full")); _r.EditorShowControllerHint(); });

        // 自评：quick
        Add("rating_quick_empty", "quick 9x9 affect grid + 7 emotions (require_label7)",
            () => _p.EditorApplyState(Pb("rating", stim: "quick")));
        Add("rating_quick_need_emotion", "quick: grid cell chosen (V3, A7), emotion still missing -> prompt",
            () => { _p.EditorApplyState(Pb("rating", stim: "quick")); _r.EditorClick("grid", 6 * 9 + 2); _r.EditorHover(null, 0); });
        Add("rating_quick_selected", "quick: cell (V7, A6) + 'surprise' selected (auto-submit pending); hovering cell (V8, A8)",
            () =>
            {
                _p.EditorApplyState(Pb("rating", stim: "quick"));
                _r.EditorClick("grid", 5 * 9 + 6); _r.EditorClick("qemotion", 6);
                _r.EditorHover("grid", 7 * 9 + 7);
            });
        Add("rating_controller_hint_quick", "quick panel, no controller connected",
            () => { _p.EditorApplyState(Pb("rating", stim: "quick")); _r.EditorShowControllerHint(); });

        // 空闲卡
        Add("idle_connected", "idle card, backend connected, FEA visual 90 Hz",
            () => { _p.EditorSetBackend(true, "", true); _p.EditorTickUi(); });
        Add("idle_disconnected", "idle card, backend unreachable, no FEA",
            () =>
            {
                WaitPastBoot();
                _p.EditorSetBackend(false, "Cannot connect to destination host", false); _p.EditorTickUi();
            });
        Add("idle_disconnected_bootlang", $"idle card before the first successful poll: app default language ('{bootLang}'), not the run language",
            () => { WaitPastBoot(); _p.EditorLang = bootLang; _p.EditorSetBackend(false, "Cannot connect to destination host", false); _p.EditorTickUi(); });

        Add("idle_disconnected_found", "idle card, backend unreachable, a PC on the same network discovered (hint line)",
            () =>
            {
                WaitPastBoot();
                _p.EditorConn.EditorDiscovery(true, 6f, ("MAKURO-LAPTOP", "http://192.168.10.23:9500", true, "nas.makurochan.com"));
                _p.EditorSetBackend(false, "Cannot resolve destination host", false); _p.EditorTickUi();
            });
        Add("idle_conn_hover", "idle card (connected), controller ray hovering the Connection button",
            () => { _p.EditorSetBackend(true, "", true); _p.EditorTickUi(); _p.EditorConn.EditorHoverIdle(true); });

        // ── 连接设置面板（规格 v3 §P2）──
        string srv = BackendConfig.DefaultBaseUrl, usb = BackendConfig.UsbUrl;
        Add("conn_connected", "connection panel: server connected (RTT 48 ms), discovery just started (searching)",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeServer, srv, true, "", 48);
                c.EditorDiscovery(true, 1f);
                c.EditorOpen();
            });
        Add("conn_testing", "connection panel: testing USB (GET http://127.0.0.1:9500/health), current = server",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeServer, srv, true, "", 52);
                c.EditorDiscovery(true, 2f);
                c.EditorTesting(BackendConfig.ModeUsb, usb);
                c.EditorOpen();
            });
        Add("conn_failed_usb", "connection panel: USB test failed (timeout) -> 'run quest.ps1 up', still on the server",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeServer, srv, true, "", 51);
                c.EditorDiscovery(true, 12f);
                c.EditorResult(false, BackendConfig.ModeUsb, usb, "Request timeout", -1);
                c.EditorOpen();
            });
        Add("conn_discovered", "connection panel: current = USB (3 ms), 2 PCs discovered (one relay, one without relay)",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeUsb, usb, true, "", 3);
                c.EditorDiscovery(true, 9f,
                    ("MAKURO-LAPTOP", "http://192.168.10.23:9500", true, "nas.makurochan.com"),
                    ("LAB-DESKTOP-02", "http://192.168.10.57:9500", false, "localhost"));
                c.EditorOpen();
            });
        Add("conn_none_found", "connection panel: server unreachable (DNS), listening 12 s, nothing found",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeServer, srv, false, "Cannot resolve destination host", -1);
                c.EditorDiscovery(true, 12f);
                c.EditorOpen();
            });
        Add("conn_switched_lan", "connection panel: switched to a discovered PC (LAN) OK, backend_url.txt note",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeLan, "http://192.168.10.23:9500", true, "", 9);
                c.EditorDiscovery(true, 15f, ("MAKURO-LAPTOP", "http://192.168.10.23:9500", true, "nas.makurochan.com"));
                c.EditorResult(true, BackendConfig.ModeLan, "http://192.168.10.23:9500", "", 9, fileNote: true);
                c.EditorOpen();
            });
        Add("conn_failover", "connection panel: USB chosen but unreachable, failover to the server (note line)",
            () =>
            {
                var c = _p.EditorConn;
                c.EditorStatus(BackendConfig.ModeServer, srv, true, "", 61, preferred: usb);
                c.EditorDiscovery(true, 12f);
                c.EditorOpen();
            });

        // 注视 / 提示
        Add("fixation_plus", "fixation cross (fixation / recovery phases)", () => _p.EditorApplyState(Pb("fixation")));
        Add("rest_baseline", "rest baseline at session start", () => _p.EditorApplyState(Pb("rest")));
        Add("relax_msg", "posed_relax phase", () => _p.EditorApplyState(Pb("posed_relax")));
        Add("end_msg", "done phase (end of experiment)", () => _p.EditorApplyState(Pb("done")));
        Add("loading", "stimulus still loading after 1.5 s", () => { _p.EditorApplyState(Pb("fixation")); _p.EditorShowLoading(); });
        Add("load_failed", "stimulus failed to load, retrying", () => { _p.EditorApplyState(Pb("fixation")); _p.EditorFail("snapshot"); });
        Add("pause", "sequence paused during fixation (pause note above the cross)",
            () => { _p.EditorApplyState(Pb("fixation", paused: true)); _p.EditorTickUi(); });
        Add("pause_rest", "sequence paused during the rest baseline (pause note must sit above the rest hint)",
            () => { _p.EditorApplyState(Pb("rest", paused: true)); _p.EditorTickUi(); });
        Add("pause_over_rating","sequence paused while the full rating panel is up",
            () => { _p.EditorApplyState(Pb("rating", stim: "full", paused: true)); _p.EditorTickUi(); });
        Add("break_countdown", "break with 120 s duration, 30 s elapsed",
            () => _p.EditorApplyState(Pb("break", extra: "\"phase_duration_s\":120,\"phase_elapsed_s\":30")));
        Add("break_eyes_closed", "break without fixed duration",
            () => _p.EditorApplyState(Pb("break")));
        Add("break_resume_soon", "break, last 10 s",
            () => _p.EditorApplyState(Pb("break", extra: "\"phase_duration_s\":120,\"phase_elapsed_s\":115")));
        Add("break_paused", "break paused (online check failed / experimenter paused)",
            () => _p.EditorApplyState(Pb("break", paused: true, extra: "\"phase_duration_s\":120,\"phase_elapsed_s\":120")));
        Add("mimicry_prompt", "posed-expression cue ('make a happy face', 2/7)",
            () => _p.EditorApplyState(Pb("posed", extra: "\"cue\":{\"emotion\":\"happy\",\"rep\":1,\"i\":2,\"n\":7}")));
        Add("mimicry_screen", "PLACEHOLDER mimicry video screen (MimicryClipPresenter defaults: 1.2 m wide, 16:9, 2.0 m, y 0)",
            () => { _p.EditorApplyState(Pb("fixation")); MakeMimicryPlaceholder(); });

        // ── 规格 v3 §K8（2026-11-25）──
        for (int pg = 0; pg < StimInstructionText.Pages; pg++)
        {
            int page = pg;
            Add($"instructions_p{page + 1}", $"instructions card, page {page + 1} / {StimInstructionText.Pages} (trigger/A next, B/X back)",
                () => { _p.EditorApplyState(Pb("instructions", extra: SnapRun)); _p.EditorInstrPage(page); _p.EditorTickUi(); });
        }
        Add("instructions_sent", "instructions: last page confirmed (instructions_done sent), waiting for the backend",
            () => { _p.EditorApplyState(Pb("instructions", extra: SnapRun)); _p.EditorInstrPage(StimInstructionText.Pages - 1, true); _p.EditorTickUi(); });
        Add("instructions_subject_pause", "instructions page 4, subject held B 1.5 s -> local pause message above the card",
            () => { _p.EditorApplyState(Pb("instructions", extra: SnapRun)); _p.EditorInstrPage(3); _p.EditorSubjectPause(); _p.EditorTickUi(); });
        Add("posed_intro", "posed calibration intro card (posed_intro_s 8, 2.4 s elapsed)",
            () => { _p.EditorApplyState(Pb("posed_intro", extra: "\"phase_duration_s\":8,\"phase_elapsed_s\":2.4")); _p.EditorTickUi(); });
        Add("posed_ready", "posed_ready: next cue 'happy' (3/14) + get ready",
            () => _p.EditorApplyState(Pb("posed_ready", extra: "\"phase_duration_s\":1,\"phase_elapsed_s\":0.2,\"cue\":{\"emotion\":\"happy\",\"rep\":1,\"i\":3,\"n\":14}")));
        Add("posed_ready_neutral", "posed_ready: next cue 'neutral' (5/14)",
            () => _p.EditorApplyState(Pb("posed_ready", extra: "\"phase_duration_s\":1,\"phase_elapsed_s\":0.2,\"cue\":{\"emotion\":\"neutral\",\"rep\":1,\"i\":5,\"n\":14}")));
        Add("posed_hold", "posed hold 'happy' 3/14 with countdown (hold 4 s, 1.2 s elapsed)",
            () => { _p.EditorApplyState(Pb("posed", extra: "\"phase_duration_s\":4,\"phase_elapsed_s\":1.2,\"cue\":{\"emotion\":\"happy\",\"rep\":1,\"i\":3,\"n\":14}")); _p.EditorTickUi(); });
        Add("end_done", "done phase, end_status=done", () => _p.EditorApplyState(Pb("done", extra: "\"end_status\":\"done\"")));
        Add("end_stopped", "done phase, end_status=stopped (also error)", () => _p.EditorApplyState(Pb("done", extra: "\"end_status\":\"stopped\"")));
        Add("fixation_practice", "fixation before a practice trial (caption above the cross)",
            () => _p.EditorApplyState(Pb("fixation", extra: "\"upcoming\":{\"id\":\"p01:image\",\"kind\":\"skybox_image\",\"trial_class\":\"practice\"}")));
        // kind 用 skybox_image：编辑器里没有 AssetCache，skybox_video 的提前准备（PrepareUpcoming）会空引用；说明文字只看 trial_class
        Add("fixation_closing", "fixation before the closing (mood-repair) stimulus (run.n_closing = 1)",
            () => _p.EditorApplyState(Pb("fixation", extra: "\"upcoming\":{\"id\":\"c01:video\",\"kind\":\"skybox_image\",\"trial_class\":\"closing\"},"
                                                          + "\"run\":{\"run_id\":\"SNAP_RUN\",\"index\":20,\"total\":21,\"n_closing\":1}")));
        Add("fixation_closing_no_count", "closing trial_class but run.n_closing missing (old backend) -> no relaxing-video promise",
            () => _p.EditorApplyState(Pb("fixation", extra: "\"upcoming\":{\"id\":\"c01:video\",\"kind\":\"skybox_image\",\"trial_class\":\"closing\"}")));
        Add("instructions_p5_no_practice", "instructions last page, run without practice (n_practice 0) -> no practice sentence",
            () =>
            {
                _p.EditorApplyState(Pb("instructions", extra: SnapRun.Replace("\"n_practice\":1", "\"n_practice\":0")));
                _p.EditorInstrPage(StimInstructionText.Pages - 1); _p.EditorTickUi();
            });
        Add("rating_full_practice", "full rating panel on a practice trial (practice banner on top)",
            () => _p.EditorApplyState(Pb("rating", stim: "full", trialClass: "practice")));
        Add("rating_quick_practice", "quick rating panel on a practice trial (practice banner on top)",
            () => _p.EditorApplyState(Pb("rating", stim: "quick", trialClass: "practice")));
        Add("pause_subject", "paused by the subject (auto_pause_reason=subject_request) during fixation",
            () => { _p.EditorApplyState(Pb("fixation", paused: true, extra: "\"auto_pause_reason\":\"subject_request\"")); _p.EditorTickUi(); });
        Add("pause_subject_local", "subject held B 1.5 s during the rest baseline -> local message before the backend confirms",
            () => { _p.EditorApplyState(Pb("rest")); _p.EditorSubjectPause(); _p.EditorTickUi(); });
        Add("pause_subject_rating", "paused by the subject while the full rating panel is up",
            () => { _p.EditorApplyState(Pb("rating", stim: "full", paused: true, extra: "\"auto_pause_reason\":\"subject_request\"")); _p.EditorTickUi(); });
        Add("pause_subject_break", "subject pause during a break (break text + pause note)",
            () => { _p.EditorApplyState(Pb("break", paused: true, extra: "\"auto_pause_reason\":\"subject_request\",\"phase_duration_s\":120,\"phase_elapsed_s\":40")); _p.EditorTickUi(); });
        return L;
    }

    /// <summary>
    /// -executeMethod M1UiSnapshot.CheckBuildInfo：走 M1Build.WriteBuildInfo 写 build_info.json，
    /// 用 Resources.Load 读回（与头显 StimulusPlayer.BuildRev 同一路径），打印后删掉。不打包。
    /// </summary>
    public static void CheckBuildInfo()
    {
        try
        {
            string rev = M1Build.WriteBuildInfo(PlayerSettings.bundleVersion);
            var ta = Resources.Load<TextAsset>("build_info");
            Debug.Log($"[M1UiSnapshot] build_info: build_rev={rev} resources={(ta != null ? ta.text : "<null>")} player={StimulusPlayer.BuildRev}");
        }
        catch (Exception e)
        {
            Debug.LogError("[M1UiSnapshot] build_info 检查失败：" + e);
        }
        finally
        {
            M1Build.DeleteBuildInfo();
            bool left = File.Exists(Path.Combine(Path.GetDirectoryName(Application.dataPath) ?? ".", M1Build.BuildInfoAsset));
            Debug.Log("[M1UiSnapshot] build_info 已删除：" + !left);
        }
    }

    // 空闲卡在 realtimeSinceStartup < 5 s 且从没连上过时显示「正在连接…」。batchmode 下这个时钟在 NewScene 之后
    // 从 0 重新计，所以拍「未连接」之前在这里等过 5 秒（最多 10 秒）
    private static void WaitPastBoot()
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        while (Time.realtimeSinceStartup < 5.5f && sw.ElapsedMilliseconds < 10000) System.Threading.Thread.Sleep(100);
        Debug.Log($"[M1UiSnapshot] realtimeSinceStartup = {Time.realtimeSinceStartup:0.0}");
    }

    private static GameObject _mimicry;

    private static void MakeMimicryPlaceholder()
    {
        _p.EditorFixRoot.SetActive(false);            // 真机上视频第一帧出来时 VisibleFn 收起注视点
        _mimicry = GameObject.CreatePrimitive(PrimitiveType.Quad);
        _mimicry.name = "MimicryScreen_placeholder";
        UnityEngine.Object.DestroyImmediate(_mimicry.GetComponent<Collider>());
        _mimicry.transform.localScale = new Vector3(1.2f, 1.2f * 9f / 16f, 1f);
        _mimicry.transform.position = _eye.transform.position + Vector3.forward * 2.0f;
        _mimicry.transform.rotation = Quaternion.LookRotation(Vector3.forward, Vector3.up);
        var tex = new Texture2D(16, 9, TextureFormat.RGB24, false) { filterMode = FilterMode.Point };
        for (int y = 0; y < 9; y++) for (int x = 0; x < 16; x++)
            tex.SetPixel(x, y, ((x + y) & 1) == 0 ? new Color(0.35f, 0.4f, 0.5f) : new Color(0.25f, 0.28f, 0.35f));
        tex.Apply();
        _mimicry.GetComponent<MeshRenderer>().sharedMaterial = StimUi.UnlitMaterial(Color.white, tex);
    }

    // ── 主流程 ──
    private static int Run(string outDir, string lang, string panoPath)
    {
        Directory.CreateDirectory(outDir);
        _lang = lang;
        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);

        var eyeGo = new GameObject("SnapEye");
        eyeGo.transform.position = new Vector3(0f, EyeHeight, 0f);
        eyeGo.transform.rotation = Quaternion.identity;
        _eye = eyeGo.AddComponent<Camera>();
        _eye.enabled = false;
        _eye.fieldOfView = EyeFov;
        _eye.nearClipPlane = 0.05f; _eye.farClipPlane = 500f;

        var detGo = new GameObject("SnapDetail");
        _detail = detGo.AddComponent<Camera>();
        _detail.enabled = false;
        _detail.orthographic = true;
        _detail.nearClipPlane = 0.01f; _detail.farClipPlane = 5f;

        if (!string.IsNullOrEmpty(panoPath) && File.Exists(panoPath))
        {
            _pano = new Texture2D(2, 2, TextureFormat.RGB24, true);
            _pano.LoadImage(File.ReadAllBytes(panoPath));
        }

        var host = new GameObject("~StimulusPlayer");
        _p = host.AddComponent<StimulusPlayer>();
        _r = _p.EditorSnapshotInit(eyeGo.transform, _eye);
        string bootLang = _p.EditorLang;
        _p.EditorLang = lang;

        var man = new Manifest
        {
            generated = DateTime.Now.ToString("s", Inv),
            lang = lang,
            scene_note = "Empty scene; stand-in center eye at (0, 1.6, 0) looking +Z. Real StimulusPlayer/RatingPanel code via #if UNITY_EDITOR hooks. "
                       + "Background: experiment phases use the app's own gray skybox (grayLevel 0.5, or the stimulus luma on device); idle uses solid "
                       + "dark gray (on device the idle card floats over the base scene).",
        };
        float ppd = EyePx / 2f / Mathf.Tan(EyeFov * 0.5f * Mathf.Deg2Rad) * Mathf.Deg2Rad;
        man.eye = new EyeInfo
        {
            width_px = EyePx, height_px = EyePx, fov_v_deg = EyeFov, fov_h_deg = EyeFov, eye_height_m = EyeHeight,
            px_per_deg_center = R(ppd), device_px_per_deg = DevicePpd,
            note = "Square single-eye view approximating Quest Pro per-eye FOV (~96 deg). Device panel is 1800x1920/eye at ~22 px/deg "
                 + "in the center; this view has fewer px/deg, so judge legibility from *_detail_*.png and the em_deg / em_device_px numbers.",
        };

        int count = 0;
        foreach (var s in States(bootLang))
        {
            _p.EditorReset();
            if (_mimicry != null) { UnityEngine.Object.DestroyImmediate(_mimicry); _mimicry = null; }
            _p.EditorLang = lang;
            _eye.clearFlags = CameraClearFlags.SolidColor;
            _eye.backgroundColor = IdleBg;
            _r.EditorHover(null, 0);

            s.setup();
            if (_pano != null && _eye.clearFlags == CameraClearFlags.Skybox && RenderSettings.skybox != null)
            {
                if (RenderSettings.skybox.HasProperty("_MainTex")) RenderSettings.skybox.SetTexture("_MainTex", _pano);
                if (RenderSettings.skybox.HasProperty("_Tex")) RenderSettings.skybox.SetTexture("_Tex", _pano);
            }
            Settle();
            if (man.font == null) man.font = FirstFontName();

            var shot = new Shot { state = s.name, description = s.desc, file = s.name + ".png" };
            Render(_eye, EyePx, EyePx, Path.Combine(outDir, shot.file));
            foreach (var root in VisibleRoots())
            {
                var pi = Panel(root);
                shot.panels.Add(pi);
                string det = s.name + "_detail_" + Short(root.name) + ".png";
                RenderDetail(root, Path.Combine(outDir, det));
                shot.detail_files.Add(det);
                if (root.GetComponent<Canvas>() != null) Texts(root, shot.texts);
            }
            if (s.name == "rating_full_empty") Buttons(_r.EditorFullRoot, "full", man.rating_buttons);
            if (s.name == "rating_full_no_intensity") Buttons(_r.EditorFullRoot, "full_no_intensity", man.rating_buttons);
            if (s.name == "rating_quick_empty") Buttons(_r.EditorQuickRoot, "quick", man.rating_buttons);
            man.shots.Add(shot);
            count++;
        }
        _p.EditorReset();
        File.WriteAllText(Path.Combine(outDir, "manifest.json"), JsonUtility.ToJson(man, true));
        return count;
    }

    private static string FirstFontName()
    {
        foreach (var t in UnityEngine.Object.FindObjectsByType<Text>(FindObjectsInactive.Include, FindObjectsSortMode.None))
            if (t.font != null)
                return t.font.name + (t.font.fontNames != null && t.font.fontNames.Length > 0 ? " [" + string.Join(", ", t.font.fontNames) + "]" : "");
        return "";
    }

    // 编辑模式下没有 Update：按钮颜色 / 缩放直接落到目标值，再强制重建画布（动态字体图集变了要再来一次）
    private static void Settle()
    {
        foreach (var b in UnityEngine.Object.FindObjectsByType<ModernButton>(FindObjectsInactive.Include, FindObjectsSortMode.None))
            b.EditorSnap();
        for (int i = 0; i < 3; i++) Canvas.ForceUpdateCanvases();
    }

    private static List<GameObject> VisibleRoots()
    {
        var list = new List<GameObject>();
        foreach (var g in new[] { _r.EditorFullRoot, _r.EditorQuickRoot, _p.EditorIdleRoot, _p.EditorFixRoot, _p.EditorCardRoot,
                                  _p.EditorPauseRoot, _p.EditorConnRoot, _mimicry })
            if (g != null && g.activeInHierarchy) list.Add(g);
        return list;
    }

    private static string Short(string root)
    {
        switch (root)
        {
            case "StimPlayerRating": return "rating";
            case "StimPlayerRatingQuick": return "quick";
            case "StimPlayerIdleCard": return "idle";
            case "StimPlayerFixation": return "fix";
            case "StimPlayerPausedNote": return "pause";
            case "StimPlayerInfoCard": return "card";
            case "StimPlayerConnPanel": return "conn";
            default: return "mimicry";
        }
    }

    // ── 几何 ──
    private static Vector3[] Corners(GameObject root)
    {
        var c = new Vector3[4];
        var rt = root.GetComponent<RectTransform>();
        if (rt != null) { rt.GetWorldCorners(c); return c; }
        // Quad：本地 ±0.5
        var t = root.transform;
        c[0] = t.TransformPoint(-0.5f, -0.5f, 0); c[1] = t.TransformPoint(-0.5f, 0.5f, 0);
        c[2] = t.TransformPoint(0.5f, 0.5f, 0); c[3] = t.TransformPoint(0.5f, -0.5f, 0);
        return c;
    }

    private static float Ang(Vector3 a, Vector3 b)
    {
        Vector3 e = _eye.transform.position;
        return Vector3.Angle(a - e, b - e);
    }

    private static float R(float v) => Mathf.Round(v * 1000f) / 1000f;

    private static PanelInfo Panel(GameObject root)
    {
        var c = Corners(root);
        Vector3 ctr = (c[0] + c[2]) * 0.5f;
        Vector3 e = _eye.transform.position;
        var rt = root.GetComponent<RectTransform>();
        bool inView = true;
        foreach (var p in c)
        {
            var v = _eye.WorldToViewportPoint(p);
            if (v.z <= 0 || v.x < 0 || v.x > 1 || v.y < 0 || v.y > 1) inView = false;
        }
        Vector3 d = ctr - e;
        return new PanelInfo
        {
            name = root.name,
            canvas_w = rt != null ? rt.sizeDelta.x : 0, canvas_h = rt != null ? rt.sizeDelta.y : 0,
            width_m = R(Vector3.Distance(c[0], c[3])), height_m = R(Vector3.Distance(c[0], c[1])),
            distance_m = R(d.magnitude), center_y_offset_m = R(ctr.y - e.y),
            width_deg = R(Ang((c[0] + c[1]) * 0.5f, (c[2] + c[3]) * 0.5f)),
            height_deg = R(Ang((c[0] + c[3]) * 0.5f, (c[1] + c[2]) * 0.5f)),
            center_pitch_deg = R(Mathf.Atan2(d.y, new Vector2(d.x, d.z).magnitude) * Mathf.Rad2Deg),
            fully_in_eye_view = inView,
        };
    }

    private static string PathOf(Transform t, Transform root)
    {
        string p = t.name;
        while (t.parent != null && t.parent != root) { t = t.parent; p = t.name + "/" + p; }
        return p;
    }

    private static void Texts(GameObject root, List<TextInfo> into)
    {
        foreach (var t in root.GetComponentsInChildren<Text>(false))
        {
            if (string.IsNullOrEmpty(t.text)) continue;
            var rt = t.rectTransform;
            float scale = rt.lossyScale.y;
            float em = t.fontSize * scale;
            float dist = Vector3.Distance(rt.position, _eye.transform.position);
            float emDeg = 2f * Mathf.Atan(em * 0.5f / dist) * Mathf.Rad2Deg;
            var size = rt.rect.size;
            int lines = t.cachedTextGenerator != null ? t.cachedTextGenerator.lineCount : 0;
            int explicitLines = t.text.Split('\n').Length;
            into.Add(new TextInfo
            {
                panel = root.name, path = PathOf(t.transform, root.transform),
                text = t.text.Length > 80 ? t.text.Substring(0, 80) + "…" : t.text,
                font_size = t.fontSize, em_m = R(em), distance_m = R(dist), em_deg = R(emDeg), em_device_px = R(emDeg * DevicePpd),
                rect_w = size.x, rect_h = size.y, preferred_w = R(t.preferredWidth), preferred_h = R(t.preferredHeight),
                lines = lines, explicit_lines = explicitLines, wrapped = lines > explicitLines,
                overflow_v = t.preferredHeight > size.y + 0.5f,
                overflow_h = t.preferredWidth > size.x + 0.5f && explicitLines == 1 && lines <= 1,
            });
        }
    }

    private static void Buttons(GameObject root, string mode, List<BtnInfo> into)
    {
        var btns = new List<RectTransform>();
        foreach (Transform ch in root.transform)
            if (ch.name.StartsWith("Btn_") && ch.gameObject.activeSelf) btns.Add((RectTransform)ch);
        float scale = root.transform.lossyScale.x;
        foreach (var b in btns)
        {
            var c = new Vector3[4];
            b.GetWorldCorners(c);
            // 最近的相邻按钮边距（画布单位）
            Rect rb = new Rect(b.anchoredPosition - b.sizeDelta * 0.5f, b.sizeDelta);
            float gap = float.MaxValue;
            foreach (var o in btns)
            {
                if (o == b) continue;
                Rect ro = new Rect(o.anchoredPosition - o.sizeDelta * 0.5f, o.sizeDelta);
                float dx = Mathf.Max(ro.xMin - rb.xMax, rb.xMin - ro.xMax, 0f);
                float dy = Mathf.Max(ro.yMin - rb.yMax, rb.yMin - ro.yMax, 0f);
                gap = Mathf.Min(gap, Mathf.Sqrt(dx * dx + dy * dy));
            }
            float dist = Vector3.Distance(b.position, _eye.transform.position);
            float gapM = gap * scale;
            var label = b.GetComponentInChildren<Text>();
            string[] parts = b.name.Split('_');
            float lblEm = label != null ? label.fontSize * label.rectTransform.lossyScale.y : 0f;
            into.Add(new BtnInfo
            {
                mode = mode, kind = parts.Length > 1 ? parts[1] : "", idx = parts.Length > 2 ? int.Parse(parts[2], Inv) : 0,
                label = label != null ? label.text : "",
                canvas_w = b.sizeDelta.x, canvas_h = b.sizeDelta.y,
                width_m = R(Vector3.Distance(c[0], c[3])), height_m = R(Vector3.Distance(c[0], c[1])),
                width_deg = R(Ang((c[0] + c[1]) * 0.5f, (c[2] + c[3]) * 0.5f)),
                height_deg = R(Ang((c[0] + c[3]) * 0.5f, (c[1] + c[2]) * 0.5f)),
                min_gap_m = R(gapM), min_gap_deg = R(2f * Mathf.Atan(gapM * 0.5f / dist) * Mathf.Rad2Deg),
                label_font_size = label != null ? label.fontSize : 0,
                label_em_deg = R(2f * Mathf.Atan(lblEm * 0.5f / dist) * Mathf.Rad2Deg),
                label_preferred_w = label != null ? R(label.preferredWidth) : 0,
                label_overflow = label != null && !string.IsNullOrEmpty(label.text) && label.preferredWidth > b.sizeDelta.x - 8f,
            });
        }
    }

    // ── 渲染 ──
    // 取景 = 面板本身 ∪ 所有可见子元素的矩形（文字 / 按钮伸出面板外时也拍得到，溢出一眼可见）
    private static void ContentBounds(GameObject root, out Vector3 ctr, out float w, out float h, out float canvasW)
    {
        var rt = root.GetComponent<RectTransform>();
        if (rt == null)
        {
            var c = Corners(root);
            ctr = (c[0] + c[2]) * 0.5f; w = Vector3.Distance(c[0], c[3]); h = Vector3.Distance(c[0], c[1]); canvasW = 1600f;
            return;
        }
        Rect u = rt.rect;
        var cs = new Vector3[4];
        foreach (var ch in root.GetComponentsInChildren<RectTransform>(false))
        {
            if (ch == rt) continue;
            ch.GetWorldCorners(cs);
            foreach (var p in cs)
            {
                Vector3 l = rt.InverseTransformPoint(p);
                u.xMin = Mathf.Min(u.xMin, l.x); u.xMax = Mathf.Max(u.xMax, l.x);
                u.yMin = Mathf.Min(u.yMin, l.y); u.yMax = Mathf.Max(u.yMax, l.y);
            }
        }
        ctr = rt.TransformPoint(u.center);
        w = u.width * rt.lossyScale.x; h = u.height * rt.lossyScale.y; canvasW = u.width;
    }

    private static void RenderDetail(GameObject root, string path)
    {
        ContentBounds(root, out Vector3 ctr, out float w, out float h, out float canvasW);
        const float margin = 1.06f;
        int pxW = Mathf.Clamp(Mathf.RoundToInt(canvasW * margin), 400, DetailMaxPx);
        int pxH = Mathf.Max(64, Mathf.RoundToInt(pxW * h / w));
        _detail.transform.rotation = Quaternion.LookRotation(root.transform.forward, root.transform.up);
        _detail.transform.position = ctr - root.transform.forward * 1.0f;
        _detail.orthographicSize = h * margin * 0.5f;
        _detail.clearFlags = _eye.clearFlags;
        _detail.backgroundColor = _eye.backgroundColor;
        Render(_detail, pxW, pxH, path);
    }

    private static void Render(Camera cam, int w, int h, string path)
    {
        var desc = new RenderTextureDescriptor(w, h, RenderTextureFormat.ARGB32, 24) { sRGB = true, msaaSamples = 4 };
        var rt = RenderTexture.GetTemporary(desc);
        var prev = RenderTexture.active;
        cam.targetTexture = rt;
        cam.aspect = (float)w / h;
        cam.Render();
        RenderTexture.active = rt;
        var tex = new Texture2D(w, h, TextureFormat.RGB24, false, false);
        tex.ReadPixels(new Rect(0, 0, w, h), 0, 0);
        tex.Apply();
        RenderTexture.active = prev;
        cam.targetTexture = null;
        RenderTexture.ReleaseTemporary(rt);
        File.WriteAllBytes(path, tex.EncodeToPNG());
        UnityEngine.Object.DestroyImmediate(tex);
    }
}
