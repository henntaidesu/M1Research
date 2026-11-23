# CLAUDE.md

## Overview

M1 research project: collect a Meta Quest Pro facial-expression dataset and train on it. Subjects wear a Quest Pro and watch ComfyUI-generated 360° emotion-eliciting panoramas; the headset streams 70-dim FEA blendshapes (+ gaze, stimulus events, self-reports) to a FastAPI backend that writes them to `DataSet/MyDataSet/`. Models trained on that data predict emotion from FEA time series. Public image-FER datasets (`DataSet/PublicDataSet/`) remain for comparison training/evaluation.

Refactored on 2026-11-18 from `D:\AiProject\webFaceEmotionRec` (kept intact). The webcam real-time detection page, research log, about page, Postgres store, adb USB control and online `/api/predict` were dropped — see `Docs/重构报告_2026-11-18.md`.

## Layout

- `comfyui/` — bundled ComfyUI runtime (66 GB, not project source; ignore when searching). Launch with `start_comfyUI.bat`.
- `QuestProScene/webFaceEmotionRec2/` — Unity 6 headset app. `Assets/Scripts/BackendConfig.cs` holds the server address (`http://nas.makurochan.com:9500`, must match `config.PUBLIC_BASE_URL`). `Library/` is not copied; Unity rebuilds it on first open.
- `CoreCode/backend/` — FastAPI on port 9501. `main.py` serves; `train_timeline.py` is the CLI for training the FEA time-series model.
- `CoreCode/frontend/` — Vue 3 + Vite on port 9500; proxies `/api`, `/health` to 9501 and `/comfyui` to ComfyUI.
- `DataSet/MyDataSet/` — own data (`AffectData/`, `Capture/`, `Stimulus/`) and its pipeline scripts. `DataSet/PublicDataSet/` — FER2013/FER+/RAF-DB/AffectNet ImageFolders + prepare scripts.
- `Docs/` — task specs (任务书), operator guides, contracts, roadmap. The Quest Pro connection/APK guides (`QuestPro连接指南.md`, `QuestPro_PathB_打包APK完整指南.md`) are historical (LAN IP, QuestProFaceCapture, Build And Run); build/install/launch now go through `tools/quest.ps1` (see `tools/README.md`).

## Commands

All Python runs in the conda env `webFaceEmotionRec` (torch + CUDA). Use the env's python directly if `conda run` output is noisy: `C:\Users\49879\miniconda3\envs\webFaceEmotionRec\python.exe`.

```powershell
.\start.bat                                   # backend + frontend
cd CoreCode/backend; python main.py           # backend only (CUDA required unless REQUIRE_CUDA=0)
cd CoreCode/frontend; npm run dev             # frontend only; npm run build to check it compiles

# Quest Pro over USB (Windows PowerShell 5.1; see tools/README.md)
powershell -File tools\quest.ps1 doctor       # adb / device / tunnel / backend health
powershell -File tools\quest.ps1 build        # Unity batch build -> QuestProScene/Builds/m1collect.apk
powershell -File tools\quest.ps1 install      # -Reinstall when the signing key changed (wipes app data)
powershell -File tools\quest.ps1 up           # per-session entry: doctor -> grant -> tunnel -> launch -Usb -> watch (keep it open)
powershell -File tools\quest.ps1 launch -Usb  # debug only: adb reverse tcp:9500 + start app with backend_url=127.0.0.1:9500, no watch
powershell -File tools\quest.ps1 status       # headset report + preflight + battery/thermal
powershell -File tools\quest.ps1 prox off     # disable proximity sensor for desk testing; prox on before a subject (state in QuestProScene/Logs/prox_state.json)

# Official data chain (contract §4.1)
python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture
python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --out CoreCode/backend/Eval/yield.json
python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset
python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso
```

No test suite or linter. The cross-component contract for the real-device collection chain (FEA row layout, fea.csv columns, preflight keys, trial quality/attempt rules, quest.ps1) is `Docs/采集链路真机化_接口约定_2026-11-22.md`; keep Unity, backend and data scripts consistent with it.
Real-device gotchas: the Quest system toggle 设置 → 动作追踪 → 面部追踪 must be on (logcat `Face: app 1, global 0` = off; preflight `ft_src` fails); pressing the controller Meta button opens the system menu, the app loses focus and FEA stops. The APK reports `app_focus` / `app_paused`, so the run auto-pauses with `app_unfocused` (priority user_absent > app_unfocused > headset_offline > fea_stalled; `fea_stalled` is only the generic fallback, e.g. with old APKs), and `resume` returns 409 while a fresh report still shows the condition unless `force: true`.

## Key facts

- `config.ROOT` is the repo root (`src` → `backend` → `CoreCode` → root). Data paths: `DATASET_DIR` = PublicDataSet, `MY_DATASET_DIR` = MyDataSet, `CAPTURE_DIR`/`AFFECT_DATA_DIR`/`IMAGE_DIR` under it. Training outputs (`checkpoints/`, `Model/`, `Eval/`, `predict_checkpoints/`) live in `CoreCode/backend/`. `conf.ini` is at the repo root.
- **Two collection paths, one trainer format.** Path A: headset `POST /api/fea` during a web "情感偏好生成" session → `AffectData/<subject>/<session>_fea.csv` (`use_store/csv_store.py`). Path B: Unity `SessionUploader` → `/api/session/*` → `Capture/<subject>/<session>/` (`use_capture/session_store.py`). `prepare_timeline_dataset.py` reads only the Capture format; `export_affect_timeline.py` converts A → B.
- **Labels bind to trials, never forward-fill.** Self-reports are submitted after the stimulus ends, so forward-filling by submit time shifts every label one trial late (fixed 2026-11-19). `prepare_trial_dataset.py` (trial-level, main) and `prepare_timeline_dataset.py` both bind `selfreport.trial` → `stimulus.csv` [onset, offset]; quality=bad trials are dropped. LOSO uses fixed epochs (no selection on the held-out subject). Collection-flow and stimulus-rebuild plan: `Docs/数据采集流程优化与刺激重建方案_2026-11-19.md`.
- **Self-reports are the only label independent of FEA.** Rule labels from `classify_fea` are computed from the same FEA (circular), so slicing defaults to `--label-source selfreport`. Fewer than 3 subjects ⇒ no val split; use LOSO.
- 7 classes, fixed order `angry disgust fear happy neutral sad surprise`: `config.TRAIN_CLASSES`, `use_model/fea_emotion.py` `_EN_ORDER`, Unity `VREmotionSelectionUI.cs` `EmotionKeys` must agree. 70-dim FEA order is `fea_emotion.OVR_FACE_EXPRESSIONS`; legacy 63-dim input is zero-padded. `prepare_timeline_dataset.py` duplicates the rule table — run `check_rule_parity.py` after changing either.
- **Deployment:** headset and laptop go to external networks and dial out to the home server's public address on port 9500 (only 9500 is open; Vite proxies `/api` to 9501). The server cannot reach the headset; liveness is the headset's `/api/stimulus/control?client=vr` heartbeat. Headset view is peer-to-peer WebRTC (backend only relays SDP); over WAN configure TURN in `conf.ini [webrtc]`.
- **Auth:** `conf.ini [auth] password` empty ⇒ login disabled. Endpoints the Unity app calls are allowlisted in `use_web/auth.py` `_PUBLIC_EXACT` (Unity sends no cookie). Site is plain http.
- **Image-stimulus experiment (`use_stimlib`, page `/cn/experiment`, the default landing page):** scene presets (`Stimulus/scenes.json`, 场景1..N) → generate candidate panoramas per scene in a backend thread (Qwen-Image 360 via `config.COMFYUI_URL`) → pick one image per scene → (video line) generate videos for the selected pairs → protocol (`Stimulus/protocol.json`: `line` image/video (default image when the file is missing), rest baseline, then fixation/stimulus/rating/recovery per scene, fixed or seeded-random order, optional breaks + `rest_after_break_s`) → run. Each run writes Capture format directly to `Capture/<subject>/<session>/` (fea.csv in server clock + events/stimulus/selfreport/meta; stimulus.csv ends with a `sha` column), so `prepare_timeline_dataset.py` reads it unchanged. Headset side is `StimulusPlayer.cs` (auto-bootstrapped; touches the skybox only while playback is active; samples FEA every frame (~90 Hz) and batch-posts `/api/stimlib/fea` with an RTT-based clock offset). The backend owns the clock; the stimulus phase is timed from the headset's `playing`/`shown` ack. Ratings also go to `Stimulus/lib/ratings.csv`. Guides: `Docs/图片刺激实验_操作流程.md` (main flow), `Docs/刺激库_图片线与视频线_使用说明.md` (image-vs-video comparison). In `use_web/app.py`, route function names must not reuse the `stimlib_*` module aliases (one shadowing bug already happened).
- **Video line (2026-11-23):** generator `mode=video` (③ "为所有已选图生成视频") runs per selected pair: Wan2.2 TI2V-5B I2V 121 frames at 1280×640 → structure-drift QC (> 3 px mean ⇒ reseed, up to 3 attempts; `meta.video_qc`) → static-region lock (`video_stab`) → best-cut flow-warped loop (`video_loop`) → whole number of periods ≈30 s, 24 fps, 2048×1024 H.264 crf20, no audio (`video_info`, `video_params.version`=2). `still.jpg`/`thumb.jpg` are replaced by processed frame 0 (`matched=true`), so `sha.still` and `sha.video` both change and headset caches must be re-prefetched after a batch. Per-video operator review `meta.video_review` (`POST /api/stimlib/items/{pair}/video_review`, valid only while its sha == `sha.video`); pair-level qc=reject still hides both lines. `protocol.resolve` on line=video blocks on: no video, generator busy on the pair, `matched` not true, no `video_qc` (old pipeline), drift fail without a valid review ok, review reject. Never generate during a session (`POST /generate` returns 409 in sequence mode). Headset caches are checked by `cached_keys` ("<id>@<sha>"). Contract: `Docs/采集链路真机化_接口约定_2026-11-22.md` §1.5, §1.8, §2.3, §2.11–2.13; operator steps: `Docs/图片刺激实验_操作流程.md` "视频线正式流程".
- **Stimulus kinds (v2, 2026-11-19):** besides scene-selected panoramas, protocols can add `extra_ids` from `Stimulus/catalog/<id>.json` (`use_stimlib/catalog.py`; kinds skybox_image/skybox_video/scene/mimicry; per-`trial_class` templates in `trialtypes.py`). Unity side is `Assets/Scripts/Stimulus/` (`IStimulusPresenter` implementations, `RatingPanel` full/quick, `EventReporter` → `/api/stimlib/events`, scenes via `SceneStimulus` + `StimulusSceneRegistry`). ethics_tier 2 stimuli require `consent_tier2` at start. Contract: plan doc §B.6.
- Image FER: `use_train` (efficientnet_b2 / vr_cnn, VR eye-band occlusion augmentation) and `use_eval`. The built-in HSEmotion model (`use_model/models.py`, MTCNN + enet_b2_7) is loaded lazily only as an evaluation baseline; `torch_patch.py` must stay imported before `facenet_pytorch`/`hsemotion`.
- Heavy deps (torch/timm/torchvision) are imported lazily inside training functions to keep backend startup fast.
