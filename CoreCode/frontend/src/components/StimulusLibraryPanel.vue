<template>
  <div class="comfy-panel">
    <!-- ── 顶部：标题 + 步骤 + 头显状态 ── -->
    <div class="comfy-header">
      <div class="header-left">
        <span class="panel-title">{{ T.title }}</span>
        <div class="tabs">
          <button v-for="(label, key) in T.tabs" :key="key" class="tab-btn"
                  :class="{ active: tab === key, adv: key === 'cmp' }" @click="tab = key">{{ label }}</button>
        </div>
      </div>
      <div class="header-right">
        <span class="conn-badge" :class="hsOnline ? 'conn-ok' : 'conn-off'" :title="hs.backend_url || ''">
          <span class="conn-dot"></span>{{ hsOnline ? T.hsOnline : T.hsOffline }}<template v-if="hsOnline && hs.transport"> · {{ transportText }}</template>
        </span>
        <span class="conn-badge" :class="feaOk ? 'conn-ok' : 'conn-off'" :title="feaDetail">
          <span class="conn-dot"></span>FEA {{ feaText }}
        </span>
        <span v-if="pb.auto_pause_reason && pb.mode === 'sequence'" class="conn-badge conn-off"><span class="conn-dot"></span>{{ T.autoPauseTitle }}</span>
      </div>
    </div>

    <div class="body">
      <!-- ═════════ ① 场景预设 ═════════ -->
      <template v-if="tab === 'scenes'">
        <p class="hint">{{ T.scenesIntro }}</p>
        <section class="sec">
          <table class="tbl scenes">
            <thead><tr>
              <th>{{ T.sceneNo }}</th><th>{{ T.sceneName }}</th><th>{{ T.condition }}</th><th>{{ T.prompt }}</th>
              <th>{{ T.selectedImg }}</th><th></th>
            </tr></thead>
            <tbody>
              <template v-for="(s, i) in scenes" :key="s.id">
                <tr v-if="editId !== s.id">
                  <td class="nowrap"><b>{{ T.scenePrefix }}{{ s.no }}</b><div class="muted small">{{ s.id }}</div></td>
                  <td>{{ s.name }}</td>
                  <td><span class="tag" :title="condLabel(s.condition)">{{ s.condition }}</span>
                    <div class="muted small">{{ condLabel(s.condition) }}</div></td>
                  <td class="prompt-cell">{{ s.prompt }}</td>
                  <td>
                    <img v-if="s.selected" :src="s.selected.urls.thumb" class="mini-thumb" @click="panoSrc = s.selected.urls.still" />
                    <span v-else class="muted small">{{ T.noneSelected }}（{{ s.n_candidates }} {{ T.candidates }}）</span>
                  </td>
                  <td class="nowrap">
                    <button class="mini" :disabled="i === 0" @click="move(i, -1)">↑</button>
                    <button class="mini" :disabled="i === scenes.length - 1" @click="move(i, 1)">↓</button>
                    <button class="mini" @click="startEdit(s)">{{ T.edit }}</button>
                    <button class="mini danger" @click="removeScene(s)">{{ T.delete }}</button>
                  </td>
                </tr>
                <tr v-else class="editing"><td colspan="6"><div class="edit-form">
                  <div class="grid4">
                    <label class="field"><span class="field-label">{{ T.sceneName }}</span>
                      <input v-model="form.name" class="ctrl-num wide" /></label>
                    <label class="field"><span class="field-label">{{ T.condition }}</span>
                      <select v-model="form.condition" class="ctrl-select">
                        <option v-for="c in options.conditions" :key="c.key" :value="c.key">{{ c.key }} · {{ condLabel(c.key) }}</option>
                      </select></label>
                  </div>
                  <label class="field"><span class="field-label">{{ T.prompt }}</span>
                    <textarea v-model="form.prompt" rows="3" class="ctrl-area"></textarea></label>
                  <label class="field"><span class="field-label">{{ T.motion }}</span>
                    <input v-model="form.motion" class="ctrl-num wide" /></label>
                  <div class="row">
                    <button class="btn-primary" @click="saveEdit">{{ T.save }}</button>
                    <button class="btn-ghost" @click="editId = null">{{ T.cancel }}</button>
                    <span v-if="sceneErr" class="bad">{{ sceneErr }}</span>
                  </div>
                </div></td></tr>
              </template>
              <tr v-if="editId === '__new__'" class="editing"><td colspan="6"><div class="edit-form">
                <div class="grid4">
                  <label class="field"><span class="field-label">{{ T.sceneName }}</span>
                    <input v-model="form.name" class="ctrl-num wide" /></label>
                  <label class="field"><span class="field-label">{{ T.condition }}</span>
                    <select v-model="form.condition" class="ctrl-select">
                      <option v-for="c in options.conditions" :key="c.key" :value="c.key">{{ c.key }} · {{ condLabel(c.key) }}</option>
                    </select></label>
                </div>
                <label class="field"><span class="field-label">{{ T.prompt }}</span>
                  <textarea v-model="form.prompt" rows="3" class="ctrl-area" :placeholder="T.promptPh"></textarea></label>
                <label class="field"><span class="field-label">{{ T.motion }}</span>
                  <input v-model="form.motion" class="ctrl-num wide" :placeholder="T.motionPh" /></label>
                <div class="row">
                  <button class="btn-primary" @click="saveEdit">{{ T.save }}</button>
                  <button class="btn-ghost" @click="editId = null">{{ T.cancel }}</button>
                  <span v-if="sceneErr" class="bad">{{ sceneErr }}</span>
                </div>
              </div></td></tr>
            </tbody>
          </table>
          <div class="row">
            <button class="btn-primary" @click="startNew">＋ {{ T.newScene }}</button>
            <select v-model="tplPick" class="ctrl-select tpl-select">
              <option value="">{{ T.fromTemplate }}</option>
              <optgroup v-for="c in options.conditions" :key="c.key" :label="`${c.key} · ${condLabel(c.key)}`">
                <option v-for="t in templates.filter((x) => x.condition === c.key)" :key="t.template" :value="t.template">{{ t.name }}</option>
              </optgroup>
            </select>
            <button class="btn-ghost" :disabled="!tplPick" @click="addTemplate">{{ T.add }}</button>
          </div>
        </section>
      </template>

      <!-- ═════════ ② 生成图片 ═════════ -->
      <template v-if="tab === 'gen'">
        <section class="sec">
          <p class="hint">{{ T.genIntro }}</p>
          <div class="field">
            <div class="row"><span class="field-label">{{ T.genScenes }}</span>
              <button class="mini" @click="gp.scene_ids = scenes.map((s) => s.id)">{{ T.all }}</button>
              <button class="mini" @click="gp.scene_ids = scenes.filter((s) => !s.selected).map((s) => s.id)">{{ T.onlyUnselected }}</button>
            </div>
            <div class="preset-btns">
              <button v-for="s in scenes" :key="s.id" class="preset-btn" :class="{ active: gp.scene_ids.includes(s.id) }"
                      @click="toggle(gp.scene_ids, s.id)">{{ T.scenePrefix }}{{ s.no }} {{ s.name }}
                <span class="muted small">({{ s.n_candidates }})</span></button>
            </div>
          </div>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.perScene }}</span>
              <input v-model.number="gp.per_scene" type="number" min="1" max="20" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.seed }}</span>
              <input v-model.number="gp.seed" type="number" min="-1" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.outWidth }}</span>
              <select v-model.number="gp.output.width" class="ctrl-select">
                <option v-for="w in [1536, 2048, 2560, 3072, 3840]" :key="w" :value="w">{{ w }}×{{ w / 2 }}</option>
              </select></label>
            <label class="field"><span class="field-label">{{ T.panoSteps }}</span>
              <input v-model.number="gp.pano.steps" type="number" min="4" max="60" class="ctrl-num" /></label>
          </div>
          <details class="fold">
            <summary>{{ T.videoOptional }}</summary>
            <label class="check"><input v-model="gp.video.enabled" type="checkbox" /> {{ T.videoEnabled }}</label>
            <div v-if="gp.video.enabled" class="grid4">
              <label class="field"><span class="field-label">{{ T.duration }}</span>
                <input v-model.number="gp.output.duration_s" type="number" min="2" max="180" class="ctrl-num" /></label>
              <label class="field"><span class="field-label">{{ T.videoSteps }}</span>
                <input v-model.number="gp.video.steps" type="number" min="4" max="60" class="ctrl-num" /></label>
              <label class="field"><span class="field-label">{{ T.frames }}</span>
                <input v-model.number="gp.video.frames" type="number" min="17" max="241" step="4" class="ctrl-num" /></label>
            </div>
          </details>
          <div class="row">
            <button class="btn-primary" :disabled="gen.running || !gp.scene_ids.length" @click="startGen">{{ T.start }}</button>
            <button class="btn-ghost" :disabled="!gen.running" @click="stopGen">{{ T.stop }}</button>
            <span class="muted">{{ T.total }} {{ gp.scene_ids.length * gp.per_scene }} · {{ T.estimate }} {{ fmtSec(gp.scene_ids.length * gp.per_scene * (gp.video.enabled ? 240 : 75)) }}</span>
          </div>
          <p v-if="genErr" class="status-msg msg-error">{{ genErr }}</p>
        </section>
        <section v-if="gen.total" class="sec">
          <div class="row">
            <span>{{ T.done }} {{ gen.done }}/{{ gen.total }}</span>
            <span v-if="gen.failed" class="bad">{{ T.failed }} {{ gen.failed }}</span>
            <span v-if="gen.avg_pair_s" class="muted">{{ T.perItem }} {{ fmtSec(gen.avg_pair_s) }}</span>
            <span v-if="gen.running && gen.eta_s" class="muted">{{ T.eta }} {{ fmtSec(gen.eta_s) }}</span>
          </div>
          <div class="progress-bar"><div class="progress-fill" :style="{ width: genPct + '%' }"></div></div>
          <p v-if="gen.current" class="muted">#{{ gen.current.index }} {{ gen.current.scene }} · {{ T.stepNames[gen.current.step] || gen.current.step }}</p>
          <div class="log"><div v-for="l in [...gen.log].reverse()" :key="l.ts + l.msg">{{ fmtTime(l.ts) }} {{ l.msg }}</div></div>
        </section>
      </template>

      <!-- ═════════ ③ 选图 ═════════ -->
      <template v-if="tab === 'pick'">
        <p class="hint">{{ T.pickIntro }}</p>
        <div class="row">
          <label class="check"><input v-model="pickOnlyOpen" type="checkbox" /> {{ T.onlyUnselected }}</label>
          <button class="icon-btn" @click="refreshAll">↻</button>
        </div>
        <section v-for="s in pickScenes" :key="s.id" class="sec">
          <div class="row">
            <b>{{ T.scenePrefix }}{{ s.no }}「{{ s.name }}」</b><span class="tag">{{ s.condition }}</span>
            <span v-if="s.selected" class="good">✓ {{ T.selectedOk }}</span>
            <span v-else class="bad">{{ T.noneSelected }}</span>
          </div>
          <p v-if="!itemsByScene[s.id]?.length" class="muted small">{{ T.noCandidates }}</p>
          <div class="lib-grid">
            <div v-for="m in itemsByScene[s.id] || []" :key="m.pair_id" class="card"
                 :class="{ chosen: s.selected_pair === m.pair_id, rejected: m.qc === 'reject' }">
              <img v-if="m.urls.thumb" :src="m.urls.thumb" class="thumb" @click="panoSrc = m.urls.still" />
              <div class="card-body">
                <div class="row tight">
                  <button class="mini accent" :disabled="m.qc === 'reject'" @click="choose(s, m)">
                    {{ s.selected_pair === m.pair_id ? '✓ ' + T.chosen : T.choose }}</button>
                  <button class="mini" @click="panoSrc = m.urls.still">360°</button>
                  <button v-if="m.urls.video" class="mini" @click="videoSrc = m.urls.video">{{ T.video }}</button>
                  <button class="mini" @click="show(m.pair_id + ':image')">{{ T.toHeadset }}</button>
                </div>
                <div class="row tight">
                  <button class="mini" :class="{ 'q-reject on': m.qc === 'reject' }"
                          @click="qc(m, m.qc === 'reject' ? 'pending' : 'reject')">{{ m.qc === 'reject' ? T.unreject : T.reject }}</button>
                  <button class="mini danger" @click="removePair(m)">{{ T.delete }}</button>
                  <span class="muted small">{{ T.lum }} {{ fmt(m.features?.image?.luminance, 2) }}</span>
                </div>
              </div>
            </div>
          </div>
        </section>
      </template>

      <!-- ═════════ ④ 实验流程 ═════════ -->
      <template v-if="tab === 'proto'">
        <section class="sec">
          <p class="hint">{{ T.protoIntro }}</p>
          <div class="field">
            <div class="row"><span class="field-label">{{ T.protoScenes }}</span>
              <button class="mini" @click="pf.scene_ids = scenes.map((s) => s.id)">{{ T.all }}</button></div>
            <div class="preset-btns">
              <button v-for="s in scenes" :key="s.id" class="preset-btn" :class="{ active: pf.scene_ids.includes(s.id) }"
                      @click="toggle(pf.scene_ids, s.id)">{{ T.scenePrefix }}{{ s.no }} {{ s.name }}{{ s.selected ? '' : ' ⚠' }}</button>
            </div>
          </div>
          <div class="field">
            <div class="row"><span class="field-label">{{ T.catalogTitle }}</span>
              <button class="icon-btn" @click="loadCatalog">↻</button></div>
            <p class="hint">{{ T.catalogHint }}</p>
            <p v-if="!catalog.length" class="muted small">{{ T.catalogEmpty }}</p>
            <table v-else class="tbl">
              <thead><tr><th></th><th>ID</th><th>{{ T.catKind }}</th><th>{{ T.emotion }}</th><th>{{ T.condition }}</th>
                <th>{{ T.catEthics }}</th><th>QC</th><th>{{ T.catEnabled }}</th><th></th></tr></thead>
              <tbody>
                <tr v-for="c in catalog" :key="c.id">
                  <td><input type="checkbox" :checked="pf.extra_ids.includes(c.id)" @change="toggle(pf.extra_ids, c.id)" /></td>
                  <td class="mono" :title="c.name">{{ c.id }}</td>
                  <td>{{ T.kinds[c.kind] || c.kind }}</td><td>{{ c.target_emotion }}</td><td>{{ c.condition }}</td>
                  <td :class="c.ethics_tier >= 2 ? 'bad' : ''">{{ c.ethics_tier }}</td>
                  <td><select :value="c.qc" class="ctrl-select" @change="patchCat(c, { qc: $event.target.value })">
                    <option value="pending">pending</option><option value="ok">ok</option><option value="reject">reject</option>
                  </select></td>
                  <td><input type="checkbox" :checked="c.enabled" @change="patchCat(c, { enabled: $event.target.checked })" /></td>
                  <td class="bad small">{{ (c.problems || []).join('；') }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.order }}</span>
              <select v-model="pf.order" class="ctrl-select">
                <option value="random">{{ T.orderRandom }}</option>
                <option value="fixed">{{ T.orderFixed }}</option>
              </select></label>
            <label class="field"><span class="field-label">{{ T.line }}</span>
              <select v-model="pf.line" class="ctrl-select">
                <option value="image">{{ T.image }}</option>
                <option value="video">{{ T.video }}</option>
              </select></label>
          </div>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.rest }}</span>
              <input v-model.number="pf.rest_s" type="number" min="0" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.fixation }}</span>
              <input v-model.number="pf.fixation_s" type="number" min="0" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.stimulus }}</span>
              <input v-model.number="pf.stimulus_s" type="number" min="1" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.ratingTimeout }}</span>
              <input v-model.number="pf.rating_timeout_s" type="number" min="0" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.recovery }}</span>
              <input v-model.number="pf.recovery_s" type="number" min="0" class="ctrl-num" /></label>
          </div>
          <div class="sec-title small-title">{{ T.effTitle }}</div>
          <p class="hint">{{ T.effHint }}</p>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.posedReps }}</span>
              <input v-model.number="pf.posed_reps" type="number" min="0" max="5" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.posedHold }}</span>
              <input v-model.number="pf.posed_hold_s" type="number" min="1" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.breakEvery }}</span>
              <input v-model.number="pf.break_every" type="number" min="0" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.breakS }}</span>
              <input v-model.number="pf.break_s" type="number" min="0" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.longRecovery }}</span>
              <input v-model.number="pf.long_recovery_arousal" type="number" min="0" max="9" class="ctrl-num" /></label>
            <label class="field"><span class="field-label">{{ T.minCov }}</span>
              <input v-model.number="pf.min_fea_coverage" type="number" min="0" max="1" step="0.05" class="ctrl-num" /></label>
          </div>
          <div class="row">
            <label><input v-model="pf.require_label7" type="checkbox" /> {{ T.requireLabel7 }}</label>
            <label><input v-model="pf.ask_intensity" type="checkbox" /> {{ T.askIntensity }}</label>
            <label><input v-model="pf.requeue_bad" type="checkbox" /> {{ T.requeueBad }}</label>
          </div>
          <div class="flow-line">
            <span class="step">{{ T.phases.rest }} {{ pf.rest_s }}s</span> →
            <template v-if="pf.posed_reps"><span class="step">{{ T.phases.posed }} {{ pf.posed_reps }}×7</span> →</template>
            <span class="step loop">[ {{ T.phases.fixation }} {{ pf.fixation_s }}s → {{ T.phases.stimulus }} {{ pf.stimulus_s }}s →
              {{ T.phases.rating }} → {{ T.phases.recovery }} {{ pf.recovery_s }}s ] × {{ pf.scene_ids.length + pf.extra_ids.length }}</span> →
            <span class="step">{{ T.phases.done }}</span>
          </div>
          <div class="row">
            <button class="btn-primary" @click="saveProto">{{ T.save }}</button>
            <span v-if="protoSaved" class="good">✓ {{ T.saved }}</span>
          </div>
          <p v-if="protoErr" class="status-msg msg-error">{{ protoErr }}</p>
        </section>
        <section class="sec">
          <div class="sec-title">{{ T.check }}</div>
          <template v-if="proto.problems?.length">
            <p v-for="(p, i) in proto.problems" :key="i" class="bad">✗ {{ p }}</p>
          </template>
          <p v-else class="good">✓ {{ T.ready }}：{{ proto.n_trials }} {{ T.trials }} · {{ T.estimate }} {{ fmtSec(proto.estimate_s || 0) }}</p>
          <p v-for="(w, i) in proto.warnings || []" :key="'w' + i" class="warn">⚠ {{ w }}</p>
        </section>
      </template>

      <!-- ═════════ ⑤ 运行实验 ═════════ -->
      <template v-if="tab === 'run'">
        <!-- 头显状态 + 开始前检查（/preflight 每 2 秒一次） -->
        <section class="sec">
          <div class="row">
            <div class="sec-title">{{ T.checklist }}</div>
            <span v-if="pre.legacy" class="muted small">{{ T.pfLegacy }}</span>
            <span v-else-if="pre.err" class="bad small">{{ pre.err }}</span>
            <button class="icon-btn" :disabled="pb.mode === 'sequence'" @click="loadPreflight">↻</button>
          </div>
          <div class="kv-row">
            <span><b>{{ T.hsApp }}</b> {{ hs.app_version || '–' }}<span v-if="hs.instance_id" class="mono"> #{{ hs.instance_id }}</span></span>
            <span><b>{{ T.hsUrl }}</b> <span class="mono">{{ hs.backend_url || '–' }}</span></span>
            <span><b>{{ T.hsTransport }}</b> {{ transportText }}</span>
            <span><b>{{ T.hsBattery }}</b> <span :class="batteryLow ? 'bad' : ''">{{ batteryText }}</span></span>
            <span><b>{{ T.hsWorn }}</b> <span :class="wornClass">{{ wornText }}</span></span>
            <span><b>{{ T.hsFtSrc }}</b> <span :class="hs.ft_src && hs.ft_src !== 'visual' ? 'bad' : ''">{{ hs.ft_src ? (T.ftSrc[hs.ft_src] || hs.ft_src) : '–' }}</span></span>
            <span><b>{{ T.hsPerm }}</b> {{ T.permFace }} {{ boolMark(hs.ft_perm) }} · {{ T.permEye }} {{ boolMark(hs.et_perm) }}</span>
            <span><b>{{ T.hsDisplay }}</b> {{ hs.display_hz ? `${hs.display_hz} Hz` : '–' }}</span>
            <span><b>FEA</b> <span :class="feaOk ? 'good' : 'bad'">{{ feaText }}</span><span v-if="feaDetail" class="muted small">（{{ feaDetail }}）</span></span>
            <span><b>{{ T.hsState }}</b> {{ hs.state || '–' }}<span v-if="hs.stimulus_id" class="mono"> · {{ hs.stimulus_id }}</span></span>
            <span><b>{{ T.hsAge }}</b> <span :class="hsOnline ? '' : 'bad'">{{ hs.age_s != null ? `${hs.age_s} s` : '–' }}</span></span>
          </div>
          <p v-if="hs.error" class="bad small">headset: {{ hs.error }}</p>
          <p v-if="pb.mode === 'sequence'" class="muted small">{{ T.pfDuringRun }}</p>
          <ul v-else class="pf-list">
            <li v-for="c in pfChecks" :key="c.key" :class="pfClass(c)">
              <span class="pf-mark">{{ pfMark(c) }}</span>
              <span class="pf-label">{{ pfLabel(c) }}</span>
              <span v-if="c.msg" class="muted small">{{ c.msg }}</span>
              <span v-if="c.scoped" class="muted small">（{{ T.pfScopedNote }}）</span>
            </li>
          </ul>
          <p v-if="pb.mode !== 'sequence' && startMode === 'protocol' && (pre.planned_trials != null || pre.est_minutes != null)" class="muted small">
            <template v-if="pre.planned_trials != null">{{ T.pfPlanned.replace('{n}', pre.planned_trials).replace('{min}', pre.min_trials ?? '–') }}</template>
            <template v-if="pre.est_minutes != null"> · {{ T.pfEst.replace('{m}', fmt(pre.est_minutes, 1)) }}</template>
          </p>
          <div class="row">
            <button class="mini" :disabled="busy || pb.mode === 'sequence'" @click="prefetchForStart">
              {{ startMode === 'resume' ? T.prefetchResume : T.prefetch }}</button>
            <span class="muted small">{{ T.ckCache }} {{ hs.cached_count || 0 }}/{{ hs.prefetch_count || 0 }}</span>
            <label class="check"><input v-model="hsViewOn" type="checkbox" /> {{ T.hsViewToggle }}</label>
          </div>
          <div v-if="hsViewOn" class="hs-view">
            <video ref="hsVideo" autoplay muted playsinline class="video"></video>
            <span v-if="hsViewState !== 'live'" class="muted small">{{ T.hsViewStates[hsViewState] || hsViewState }}</span>
          </div>
        </section>

        <!-- 受试者 + 开始 -->
        <section class="sec">
          <div v-if="resumeTarget" class="banner info">
            <span>{{ T.resumeBanner }} <b class="mono">{{ resumeTarget.subject_id }} / {{ resumeTarget.session_id }}</b></span>
            <button class="mini" :disabled="busy" @click="resumeTarget = null">{{ T.cancel }}</button>
          </div>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.subject }}</span>
              <input v-model="subjectId" class="ctrl-num wide" placeholder="p01" :disabled="!!resumeTarget" /></label>
            <div v-if="suggestedId && !resumeTarget" class="field"><span class="field-label">{{ T.suggestId }}</span>
              <button class="mini" @click="subjectId = suggestedId">{{ suggestedId }}</button></div>
            <label class="field"><span class="field-label">{{ T.seed }}</span>
              <input v-model.number="runSeed" type="number" min="-1" class="ctrl-num" :disabled="!!resumeTarget" /></label>
          </div>
          <p v-if="!resumeTarget && subjectId.trim() && !startSubject" class="bad small">{{ T.idInvalid }}</p>
          <p v-else-if="!resumeTarget && startSubject && startSubject !== subjectId.trim()" class="muted small">
            {{ T.idNormalized.replace('{id}', startSubject) }}</p>
          <details class="fold" open>
            <summary>{{ T.subjInfo }}</summary>
            <div class="grid4">
              <label class="field"><span class="field-label">{{ T.siAge }}</span>
                <input v-model.number="subjInfo.age" type="number" min="0" max="120" class="ctrl-num" /></label>
              <label class="field"><span class="field-label">{{ T.siGender }}</span>
                <select v-model="subjInfo.gender" class="ctrl-select">
                  <option value="">–</option>
                  <option v-for="(label, k) in T.genderOpts" :key="k" :value="k">{{ label }}</option>
                </select></label>
              <label class="field"><span class="field-label">{{ T.siHand }}</span>
                <select v-model="subjInfo.handedness" class="ctrl-select">
                  <option value="">–</option>
                  <option v-for="(label, k) in T.handOpts" :key="k" :value="k">{{ label }}</option>
                </select></label>
              <label class="field"><span class="field-label">{{ T.siGlasses }}</span>
                <select v-model="subjInfo.glasses" class="ctrl-select">
                  <option value="">–</option>
                  <option v-for="(label, k) in T.glassesOpts" :key="k" :value="k">{{ label }}</option>
                </select></label>
              <label class="field"><span class="field-label">{{ T.siFit }}</span>
                <select v-model.number="subjInfo.headset_fit" class="ctrl-select" :title="T.siFitHint">
                  <option :value="null">–</option>
                  <option v-for="n in 5" :key="n" :value="n">{{ n }}</option>
                </select></label>
              <label class="field"><span class="field-label">{{ T.siOperator }}</span>
                <input v-model="subjInfo.operator" class="ctrl-num wide" /></label>
            </div>
            <p class="muted small">{{ T.siFitHint }}</p>
            <label class="field"><span class="field-label">{{ T.siNotes }}</span>
              <textarea v-model="subjInfo.notes" rows="2" class="ctrl-area"></textarea></label>
          </details>
          <label class="check"><input v-model="subjInfo.consent_general" type="checkbox" /> {{ T.consentGeneral }}</label>
          <label class="check"><input v-model="consentTier2" type="checkbox" /> {{ T.consentTier2 }}</label>
          <label class="check"><input v-model="pilot" type="checkbox" /> {{ T.pilot }}</label>
          <p v-if="startMode === 'protocol' && protoChange && pb.mode !== 'sequence'" class="warn small">
            ⚠ {{ T.protoChanged.replace('{s}', protoChange.ref) }}：{{ protoChange.items.join('；') }}</p>
          <div v-if="srvBlock && pb.mode !== 'sequence'" class="banner warnb">
            <span><b>{{ T.srvPfTitle }}</b> {{ srvBlock.msg }}</span>
            <span class="small">{{ T.srvPfHint }}</span>
          </div>
          <label v-if="(pfErrors.length || srvBlock) && pb.mode !== 'sequence'" class="check force">
            <input v-model="forceStart" type="checkbox" /> {{ T.forceStart }}</label>
          <div class="row">
            <button class="btn-primary big" :disabled="startDisabled" @click="startRun">
              {{ resumeTarget ? T.resumeStart : T.startRun }}</button>
            <button class="btn-ghost" :disabled="busy || pb.mode !== 'sequence'" @click="cmd(pb.paused ? 'resume' : 'pause')">
              {{ pb.paused ? T.resume : T.pause }}</button>
            <button class="btn-ghost" :disabled="busy || pb.mode !== 'sequence'" @click="run(api.seqSkip)">{{ T.skip }}</button>
            <button class="btn-ghost danger" :disabled="busy || pb.mode === 'idle'" @click="stopRun">{{ T.stopRun }}</button>
          </div>
          <p v-if="pb.mode === 'sequence' && pb.phase === 'stimulus' && !pb.paused" class="muted small">{{ T.pauseStimHint }}</p>
          <p v-if="pfErrors.length && !forceStart && pb.mode !== 'sequence'" class="bad small">
            {{ T.pfBlocked }}{{ pfErrors.map(pfLabel).join('、') }}</p>
          <p v-if="runErr" class="status-msg msg-error">{{ runErr }}</p>
        </section>

        <!-- 运行监控 -->
        <section v-if="pb.run" class="sec">
          <div v-if="pb.auto_pause_reason && pb.mode === 'sequence'" class="banner alert">
            <span><b>⚠ {{ T.autoPauseTitle }}</b>：{{ T.autoPauseReasons[pb.auto_pause_reason] || pb.auto_pause_reason }}</span>
            <span class="small">{{ T.autoPauseHint }}</span>
            <button class="btn-primary" :disabled="busy" @click="cmd('resume')">{{ T.resume }}</button>
          </div>
          <div v-if="pb.write_warning" class="banner warnb">⚠ {{ T.writeWarning }}：{{ pb.write_warning }}</div>
          <div v-if="lastRunRow && pb.mode !== 'sequence'" class="banner info">
            <span>{{ T.lastRunDone }} <b class="mono">{{ lastRunRow.subject_id }} / {{ lastRunRow.session_id }}</b></span>
            <span v-if="lastRunRow.qc">{{ T.usable }} <b>{{ lastRunRow.qc.usable_trials }}</b>/{{ lastRunRow.qc.n_trials }}
              · {{ qualityDist(lastRunRow) }}<template v-if="lastRunRow.qc.n_auto_pause"> · ⏸×{{ lastRunRow.qc.n_auto_pause }}</template></span>
            <button class="mini" @click="openSession(lastRunRow, true)">{{ T.lastRunReview }}</button>
          </div>
          <div class="row">
            <span class="tag big-tag">{{ T.phases[pb.phase] || pb.phase }}</span>
            <span v-if="pb.stimulus">{{ curScene }}</span>
            <span class="muted">{{ pb.run.subject_id }} · {{ T.trial }} {{ pb.run.index }}/{{ pb.run.total }}</span>
            <span v-if="pb.run.pilot" class="tag warn">pilot</span>
            <span v-if="pb.paused" class="tag warn">{{ T.paused }}</span>
            <span v-if="pb.recording" class="tag rec">● REC</span>
          </div>
          <div class="kv-row">
            <span><b>{{ T.elapsed }}</b> {{ fmtClock(runElapsed) }} / {{ fmtClock(runEst) }}</span>
            <span><b>FEA</b> <span :class="feaOk ? 'good' : 'bad'">{{ feaText }}</span><span v-if="feaDetail" class="muted small">（{{ feaDetail }}）</span></span>
            <span><b>{{ T.hsWorn }}</b> <span :class="wornClass">{{ wornText }}</span></span>
            <span><b>{{ T.hsTransport }}</b> {{ transportText }}</span>
            <span><b>{{ T.hsBattery }}</b> <span :class="batteryLow ? 'bad' : ''">{{ batteryText }}</span></span>
            <span><b>{{ T.backlog }}</b> <span :class="hs.backlog > 300 ? 'warn' : ''">{{ hs.backlog ?? '–' }}</span></span>
            <span><b>{{ T.dropped }}</b> <span :class="hs.dropped ? 'bad' : ''">{{ hs.dropped ?? '–' }}</span></span>
          </div>
          <div v-if="pb.phase_duration_s" class="progress-bar">
            <div class="progress-fill" :style="{ width: phasePct + '%' }"></div>
          </div>
          <p v-if="pb.waiting_headset" class="muted">{{ T.waitingHeadset }}</p>
          <template v-if="pb.phase === 'rating'">
            <p class="muted">{{ T.waitingRating }}
              <span :class="ratingSlow ? 'warn' : ''">{{ T.ratingElapsed }} {{ fmtClock(pb.phase_elapsed_s) }}</span></p>
            <p v-if="ratingSlow" class="warn small">{{ T.ratingSlow }}</p>
            <details v-if="pb.mode === 'sequence'" class="fold op-rate" :open="ratingSlow">
              <summary>{{ T.opRateTitle }}</summary>
              <p class="hint">{{ T.opRateHint }}</p>
              <div class="row">
                <label class="field"><span class="field-label">{{ T.valence }}</span>
                  <select v-model.number="opRate.valence" class="ctrl-select">
                    <option v-for="n in 9" :key="n" :value="n">{{ n }}</option></select></label>
                <label class="field"><span class="field-label">{{ T.arousal }}</span>
                  <select v-model.number="opRate.arousal" class="ctrl-select">
                    <option v-for="n in 9" :key="n" :value="n">{{ n }}</option></select></label>
                <label class="field"><span class="field-label">{{ T.emotion }}</span>
                  <select v-model="opRate.label7" class="ctrl-select">
                    <option value="">–</option>
                    <option v-for="k in EMO7" :key="k" :value="k">{{ T.emo7[k] }}</option></select></label>
                <button class="btn-primary" :disabled="busy || !pb.stimulus || (pb.rating_opts?.require_label7 && !opRate.label7)"
                        @click="submitOpRating">{{ T.opRateSubmit }}</button>
              </div>
            </details>
          </template>
          <p v-if="pb.cue" class="muted">{{ T.phases.posed }}：{{ T.emo7[pb.cue.emotion] || pb.cue.emotion }}（{{ pb.cue.i }}/{{ pb.cue.n }}）</p>
          <p v-if="pb.phase === 'break'" class="muted">{{ T.breakHint }}</p>
          <table v-if="seqList.length" class="tbl">
            <thead><tr><th>{{ T.trial }}</th><th>{{ T.scene }}</th><th>{{ T.condition }}</th><th>{{ T.status }}</th>
              <th>{{ T.valence }}</th><th>{{ T.arousal }}</th><th>{{ T.emotion }}</th><th>FEA</th></tr></thead>
            <tbody>
              <tr v-for="it in seqList" :key="it.trial" :class="{ cur: it.trial === pb.run.index && pb.mode === 'sequence' }">
                <td>{{ it.trial }}</td><td>{{ it.scene_no ? `${T.scenePrefix}${it.scene_no} ` : '' }}{{ it.scene_name || it.stimulus_id }}</td>
                <td>{{ it.condition }}</td><td>{{ T.itemStatus[it.status] || it.status }}</td>
                <td>{{ it.rating?.valence ?? '' }}</td><td>{{ it.rating?.arousal ?? '' }}</td>
                <td>{{ it.rating?.label7 ? (T.emo7[it.rating.label7] || it.rating.label7) : '' }}{{ it.rating?.intensity ? ` ·${it.rating.intensity}` : '' }}</td>
                <td :class="qualityClass(it.quality)">{{ it.fea_cov != null ? Math.round(it.fea_cov * 100) + '%' : '' }}
                  {{ it.attempt > 1 ? T.retry : '' }}<template v-if="it.quality && it.quality !== 'ok'"> {{ T.quality[it.quality] || it.quality }}</template></td>
              </tr>
            </tbody>
          </table>
        </section>

        <details class="sec fold">
          <summary>{{ T.manual }}</summary>
          <p class="hint">{{ T.manualHint }}</p>
          <div class="row">
            <button class="btn-ghost" :disabled="busy || pb.mode === 'sequence'" @click="cmd('blank')">{{ T.blank }}</button>
            <button class="btn-ghost" :disabled="busy || pb.mode !== 'manual' || !pb.stimulus" @click="cmd('rate')">{{ T.rate }}</button>
            <button class="btn-ghost" :disabled="busy || pb.mode !== 'manual'" @click="cmd(pb.paused ? 'resume' : 'pause')">{{ pb.paused ? T.resume : T.pause }}</button>
            <button class="btn-ghost danger" :disabled="busy || pb.mode !== 'manual'" @click="cmd('stop')">{{ T.stopRun }}</button>
          </div>
        </details>
      </template>

      <!-- ═════════ ⑥ 数据 ═════════ -->
      <template v-if="tab === 'data'">
        <section class="sec">
          <div class="row"><div class="sec-title">{{ T.sessions }}</div><button class="icon-btn" @click="loadData">↻</button></div>
          <p v-if="!sessions.length" class="muted">{{ T.noSessions }}</p>
          <table v-else class="tbl">
            <thead><tr><th>{{ T.subject }}</th><th>{{ T.session }}</th><th>{{ T.status }}</th><th>{{ T.usable }}</th>
              <th>{{ T.qualityDist }}</th><th>FEA</th><th :title="T.protoFpHint">{{ T.protoFp }}</th><th>{{ T.time }}</th><th></th></tr></thead>
            <tbody>
              <tr v-for="s in sessions" :key="s.subject_id + '/' + s.session_id"
                  :class="{ cur: sessKey(sessRow) === sessKey(s), excluded: excludedFromTraining(s) }">
                <td>{{ s.subject_id }}</td>
                <td><span class="mono">{{ s.session_id }}</span>
                  <div class="row tight">
                    <span v-if="s.kind === 'compare'" class="tag">{{ T.kindCompare }}</span>
                    <span v-if="isPilot(s)" class="tag warn">pilot</span>
                    <span v-if="s.review?.exclude" class="tag bad-tag" :title="s.review.exclude_reason || ''">{{ T.excludedTag }}</span>
                    <span v-if="s.resumed_from" class="tag" :title="s.resumed_from">{{ T.resumedTag }}</span>
                    <span v-if="forcedList(s).length" class="tag warn" :title="forcedList(s).join(', ')">{{ T.forcedTag }}</span>
                  </div></td>
                <td :class="sessStatusClass(s)">{{ T.sessStatus[sessStatusKey(s)] || sessStatusKey(s) }}</td>
                <td class="nowrap"><template v-if="s.qc"><b>{{ s.qc.usable_trials ?? '–' }}</b>/{{ s.qc.n_trials ?? s.n_trials }}
                  <div class="muted small">{{ T.rated }} {{ s.qc.n_rated ?? s.n_rated }}</div></template>
                  <template v-else>–<div class="muted small">{{ T.rated }} {{ s.n_rated }}/{{ s.n_trials }}</div></template></td>
                <td class="small">{{ qualityDist(s) || '–' }}<span v-if="s.qc?.n_auto_pause" class="warn small"> · ⏸×{{ s.qc.n_auto_pause }}</span></td>
                <td class="small nowrap">{{ sessRate(s) != null ? `${fmt(sessRate(s), 1)} Hz` : '–' }}
                  <div class="muted small">{{ s.fea_rows ?? 0 }} {{ T.rows }}</div></td>
                <td class="mono" :class="protoFp(s) && protoFp(s) !== latestFp ? 'warn' : ''">{{ protoFp(s) || '–' }}</td>
                <td>{{ fmtTime(s.created_ms) }}</td>
                <td class="nowrap"><button class="mini" @click="openSession(s)">{{ T.detail }}</button>
                  <button class="mini" :class="s.review?.exclude ? '' : 'danger'" @click="toggleExclude(s)">
                    {{ s.review?.exclude ? T.unexclude : T.exclude }}</button>
                  <button v-if="s.status !== 'done' && (s.kind || 'protocol') === 'protocol'" class="mini"
                          :disabled="busy || pb.mode === 'sequence'" @click="prepareResume(s)">{{ T.resumeRun }}</button></td>
              </tr>
            </tbody>
          </table>

          <!-- 会话详情：元数据 + 复核（/review）+ 逐试次表 -->
          <div v-if="sessDetail" class="detail">
            <div class="row"><b>{{ sessDetail.meta.subject_id }} / {{ sessDetail.meta.session_id }}</b>
              <span class="muted small mono">{{ sessDetail.meta.dir || sessRow?.dir || '' }}</span>
              <button class="icon-btn" @click="closeSession">✕</button></div>
            <div v-if="detailInfo.length" class="kv-row">
              <span v-for="(d, i) in detailInfo" :key="i" :class="d.cls || ''"><b>{{ d.k }}</b> {{ d.v }}</span>
            </div>

            <div class="review">
              <div class="sec-title small-title">{{ T.reviewTitle }}</div>
              <div class="row">
                <label class="check"><input v-model="rv.exclude" type="checkbox" /> {{ T.excludeLabel }}</label>
                <input v-if="rv.exclude" v-model="rv.exclude_reason" class="ctrl-num reason" :placeholder="T.excludeReason" />
                <label class="check"><input v-model="rv.pilot" type="checkbox" /> {{ T.pilotShort }}</label>
              </div>
              <div class="grid4">
                <label v-for="k in QN_KEYS" :key="k" class="field"><span class="field-label">{{ T.qn[k] }}</span>
                  <input v-model.number="rv.q[k]" type="number" step="any" class="ctrl-num" /></label>
              </div>
              <label class="field"><span class="field-label">{{ T.reviewNotes }}</span>
                <textarea v-model="rv.notes" rows="2" class="ctrl-area"></textarea></label>
              <div class="row">
                <button class="btn-primary" :disabled="rvBusy" @click="saveReviewForm">{{ T.save }}</button>
                <span v-if="rvSaved" class="good">✓ {{ T.saved }}</span>
                <span v-if="rvErr" class="bad">{{ rvErr }}</span>
              </div>
            </div>

            <table v-if="detailTrials.length" class="tbl">
              <thead><tr><th>{{ T.trial }}</th><th>{{ T.stimulusCol }}</th><th>{{ T.qualityCol }}</th><th>attempt</th>
                <th>{{ T.exposed }}</th><th>{{ T.coverage }}</th><th>onset_src</th><th>{{ T.ratingCol }}</th><th>{{ T.usableCol }}</th></tr></thead>
              <tbody>
                <tr v-for="it in detailTrials" :key="it.trial">
                  <td>{{ it.trial }}</td>
                  <td>{{ trialName(it) }}<div class="muted small">{{ it.condition }}</div></td>
                  <td :class="qualityClass(it.quality)">{{ it.quality ? (T.quality[it.quality] || it.quality) : '–' }}</td>
                  <td>{{ it.attempt ?? '–' }}</td>
                  <td :class="it.exposed == null ? 'muted' : ''">{{ exposedMark(it) }}</td>
                  <td>{{ pct(it.fea_cov) }}</td>
                  <td class="mono">{{ it.onset_src || '–' }}</td>
                  <td>{{ ratingText(ratingFor(it)) }}</td>
                  <td class="good">{{ trialUsable(it) ? '✓' : '' }}</td>
                </tr>
              </tbody>
            </table>
            <table v-else-if="sessDetail.ratings?.length" class="tbl">
              <thead><tr><th>{{ T.trial }}</th><th>{{ T.scene }}</th><th>{{ T.valence }}</th><th>{{ T.arousal }}</th><th>{{ T.emotion }}</th><th>{{ T.ratingTime }}</th></tr></thead>
              <tbody>
                <tr v-for="(r, i) in sessDetail.ratings" :key="i">
                  <td>{{ r.trial }}</td><td>{{ sceneName(r.scene_id, r.image_id) }}</td><td>{{ r.valence }}</td><td>{{ r.arousal }}</td>
                  <td>{{ T.emo7[r.label7] || r.label7 }}</td><td>{{ r.rating_ms ? (r.rating_ms / 1000).toFixed(1) + 's' : '' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section v-if="subjectSummary.length" class="sec">
          <div class="sec-title">{{ T.bySubject }}</div>
          <p class="hint">{{ T.bySubjectHint.replace('{n}', minTrials) }}</p>
          <table class="tbl">
            <thead><tr><th>{{ T.subject }}</th><th>{{ T.nSessions }}</th><th>{{ T.usable }}</th><th>{{ T.excludedSess }}</th></tr></thead>
            <tbody>
              <tr v-for="x in subjectSummary" :key="x.key">
                <td>{{ x.subject_id }}</td><td>{{ x.n_sessions }}</td>
                <td :class="x.hasQc ? (x.usable >= minTrials ? 'good' : 'bad') : ''">{{ x.hasQc ? x.usable : '–' }}</td>
                <td>{{ x.excluded || '' }}</td>
              </tr>
            </tbody>
          </table>
        </section>

        <section class="sec">
          <div class="sec-title">{{ T.byScene }}</div>
          <p class="hint">{{ T.bySceneHint }}</p>
          <table class="tbl">
            <thead><tr><th>{{ T.scene }}</th><th>{{ T.condition }}</th><th>n</th><th>{{ T.valence }}</th><th>{{ T.arousal }}</th>
              <th>{{ T.hit }}</th><th>{{ T.feaExpr }}</th></tr></thead>
            <tbody>
              <tr v-for="s in scenes" :key="s.id">
                <td>{{ T.scenePrefix }}{{ s.no }} {{ s.name }}</td><td>{{ s.condition }}</td>
                <td>{{ cmp?.by_scene?.[s.id]?.n || 0 }}</td>
                <td>{{ fmt(cmp?.by_scene?.[s.id]?.valence, 1) }}</td><td>{{ fmt(cmp?.by_scene?.[s.id]?.arousal, 1) }}</td>
                <td :class="hitClass(cmp?.by_scene?.[s.id]?.hit)">{{ pct(cmp?.by_scene?.[s.id]?.hit) }}</td>
                <td>{{ fmt(cmp?.by_scene?.[s.id]?.fea_expr, 3) }}</td>
              </tr>
            </tbody>
          </table>
        </section>

        <section class="sec">
          <div class="sec-title">{{ T.toTrain }}</div>
          <p class="hint">{{ T.toTrainHint }}</p>
          <ol class="steps">
            <li v-for="(c, i) in TRAIN_CMDS" :key="i">
              <span class="muted small">{{ T.trainSteps[i] }}</span>
              <pre class="code">{{ c }}</pre>
            </li>
          </ol>
          <p class="hint">{{ T.trainExclHint }}</p>
          <p class="muted small">{{ T.legacyTimeline }}</p>
        </section>
      </template>

      <!-- ═════════ ⑦ 进阶：图片线 vs 视频线 ═════════ -->
      <template v-if="tab === 'cmp'">
        <p class="hint">{{ T.cmpIntro }}</p>
        <section class="sec">
          <div class="sec-title">{{ T.cmpRun }}</div>
          <div class="grid4">
            <label class="field"><span class="field-label">{{ T.subject }}</span>
              <input v-model="subjectId" class="ctrl-num wide" /></label>
            <label class="field"><span class="field-label">{{ T.group }}</span>
              <select v-model="cmpGroup" class="ctrl-select">
                <option v-for="(label, k) in T.groupOpts" :key="k" :value="k">{{ label }}</option>
              </select></label>
          </div>
          <p class="hint">{{ T.groupHint }}</p>
          <p v-if="subjectId.trim() && !startSubject" class="bad small">{{ T.idInvalid }}</p>
          <p v-else-if="startSubject && startSubject !== subjectId.trim()" class="muted small">
            {{ T.idNormalized.replace('{id}', startSubject) }}</p>
          <div class="row">
            <button class="mini" :disabled="busy || pb.mode === 'sequence' || !cmpIds.length" @click="prefetchForStart">
              {{ T.prefetchCmp.replace('{n}', cmpIds.length) }}</button>
            <span class="muted small">{{ T.ckCache }} {{ cmpCachedN }}/{{ cmpIds.length }}</span>
          </div>
          <template v-if="pb.mode !== 'sequence'">
            <p v-for="c in pfChecks.filter((x) => !x.ok)" :key="c.key" :class="pfClass(c)" class="small">
              {{ pfMark(c) }} {{ pfLabel(c) }}<span v-if="c.msg" class="muted small"> {{ c.msg }}</span></p>
            <div v-if="srvBlock" class="banner warnb">
              <span><b>{{ T.srvPfTitle }}</b> {{ srvBlock.msg }}</span>
              <span class="small">{{ T.srvPfHint }}</span>
            </div>
            <label v-if="pfErrors.length || srvBlock" class="check force"><input v-model="forceStart" type="checkbox" /> {{ T.forceStart }}</label>
          </template>
          <div class="row">
            <button class="btn-primary" :disabled="busy || pb.mode === 'sequence' || !startSubject || (pfErrors.length > 0 && !forceStart)"
                    @click="startCompare">{{ T.startRun }}</button>
            <span class="muted small">{{ T.cmpUsesProto }}</span>
          </div>
          <p v-if="runErr" class="status-msg msg-error">{{ runErr }}</p>
        </section>
        <section v-if="cmp" class="sec">
          <div class="row"><div class="sec-title">{{ T.verdict }}</div>
            <button class="icon-btn" @click="loadCompare">↻</button></div>
          <p v-for="(v, i) in cmp.verdict" :key="i" class="verdict">{{ v }}</p>
          <table class="tbl">
            <thead><tr><th>{{ T.metric }}</th><th>{{ T.image }}</th><th>{{ T.video }}</th><th>{{ T.diff }}</th><th>{{ T.pairs }}</th><th>p</th></tr></thead>
            <tbody>
              <tr v-for="m in ['hit', 'arousal', 'extremity', 'fea_expr']" :key="m">
                <td>{{ T.metrics[m] }}</td><td>{{ fmt(cmp.lines.image[m]) }}</td><td>{{ fmt(cmp.lines.video[m]) }}</td>
                <td>{{ fmtSigned(cmp.paired[m].mean_diff) }}</td><td>{{ cmp.paired[m].n_pairs }}</td>
                <td :class="{ good: cmp.paired[m].p != null && cmp.paired[m].p < 0.05 }">{{ fmt(cmp.paired[m].p) }}</td>
              </tr>
            </tbody>
          </table>
          <div class="sec-title">{{ T.lowlevel }}</div>
          <table class="tbl">
            <thead><tr><th></th><th>{{ T.lum }}</th><th>{{ T.contrast }}</th><th>colorfulness</th><th>{{ T.motion }}</th></tr></thead>
            <tbody>
              <tr v-for="line in ['image', 'video']" :key="line">
                <td>{{ line === 'image' ? T.image : T.video }}</td>
                <td v-for="k in ['luminance', 'contrast', 'colorfulness', 'motion']" :key="k">{{ fmt(cmp.lines[line].lowlevel?.[k], k === 'motion' ? 4 : 3) }}</td>
              </tr>
            </tbody>
          </table>
        </section>
      </template>
    </div>

    <div v-if="videoSrc" class="overlay" @click.self="videoSrc = null">
      <div class="video-box">
        <video :src="videoSrc" controls autoplay loop muted class="video"></video>
        <button class="icon-btn close" @click="videoSrc = null">✕</button>
      </div>
    </div>
    <PanoramaViewer v-if="panoSrc" :src="panoSrc" caption="" :enter-vr-label="'VR'" :download-label="'↓'" @close="panoSrc = null" />
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import * as api from '../api/stimlib.js'
import { createHeadsetViewLink } from '../api/headsetRtc.js'

const PanoramaViewer = defineAsyncComponent(() => import('./PanoramaViewer.vue'))

// 7 类固定顺序，与 config.TRAIN_CLASSES / fea_emotion._EN_ORDER / Unity EmotionKeys 一致
const EMO7 = ['angry', 'disgust', 'fear', 'happy', 'neutral', 'sad', 'surprise']
// 问卷分数字段（/review 的 questionnaires）
const QN_KEYS = ['ssq_total', 'panas_pre_pos', 'panas_pre_neg', 'panas_post_pos', 'panas_post_neg', 'ipq']
// 正式链路：试次级（接口约定第 4.1 节）
const TRAIN_CMDS = [
  'python DataSet/MyDataSet/qc_sessions.py --root DataSet/MyDataSet/Capture',
  'python DataSet/MyDataSet/analyze_yield.py --root DataSet/MyDataSet/Capture --out CoreCode/backend/Eval/yield.json',
  'python DataSet/MyDataSet/prepare_trial_dataset.py --root DataSet/MyDataSet/Capture --out DataSet/MyDataSet/trial_dataset',
  'python CoreCode/backend/train_trial.py DataSet/MyDataSet/trial_dataset --task label7 --loso',
]
const FEA_MIN_HZ = 25          // 与后端 preflight fea_hz 检查同一门槛
// 依赖「要播放的列表」的检查。/preflight 只按 ④ 当前流程计算；续跑 / 对比评定实际播放的列表不同，
// 这几项在页面上不拦开始，开始时由后端按实际列表再查（未通过返回 400「开始前检查未通过：…」）
const PLAYLIST_KEYS = ['cache', 'protocol', 'trials']
const SRV_PF_PREFIX = '开始前检查未通过'
const RATING_SLOW_S = 60       // 自评超过这么久提示可以代评
const MIN_TRIALS_DEFAULT = 14  // 后端 protocol.MIN_TRIALS；/preflight 返回 min_trials 时以后端为准

const props = defineProps({ locale: { type: Object, required: true } })
const T = computed(() => props.locale.stimlib)
const lang = computed(() => (props.locale.langSwitchPath === '/cn' ? 'ja' : 'zh'))

const TAB_KEY = 'stimlib.tab'
const tab = ref((() => { try { return localStorage.getItem(TAB_KEY) || 'scenes' } catch { return 'scenes' } })())
watch(tab, (t) => {
  try { localStorage.setItem(TAB_KEY, t) } catch { /* 隐私模式 */ }
  if (t === 'data' || t === 'cmp') loadData()
  if (t === 'proto' || t === 'run') loadProto()
  if (t === 'pick' || t === 'scenes') refreshAll()
  if (t === 'run') { loadSessions(); loadScenes() }   // 选图可能在 ③ 改过：开始前要和最近一场比较
  if (t === 'cmp') loadItems()                         // 对比列表由图片库各对算出（预缓存 / 缓存检查用）
  if (t === 'run' || t === 'cmp') loadPreflight()
  if (t !== 'run') hsViewOn.value = false        // 离开 ⑤ 就停掉头显视角（否则头显一直在编码）
  if (t === 'cmp') resumeTarget.value = null      // 对比评定不是续跑
})

const options = reactive({ conditions: [] })
const condLabel = (key) => options.conditions.find((c) => c.key === key)?.[lang.value] ?? key

const fmt = (v, d = 3) => (v == null ? '–' : Number(v).toFixed(d))
const fmtSigned = (v, d = 3) => (v == null ? '–' : (v >= 0 ? '+' : '') + Number(v).toFixed(d))
const pct = (v) => (v == null ? '–' : `${Math.round(v * 100)}%`)
const fmtSec = (s) => (s >= 3600 ? `${(s / 3600).toFixed(1)}h` : s >= 60 ? `${Math.round(s / 60)}min` : `${Math.round(s)}s`)
const fmtTime = (ms) => (ms ? new Date(ms).toLocaleString() : '')
const fmtClock = (s) => {
  if (s == null || !Number.isFinite(Number(s))) return '–'
  const t = Math.max(0, Math.round(Number(s)))
  const h = Math.floor(t / 3600)
  const mm = String(Math.floor((t % 3600) / 60)).padStart(h ? 2 : 1, '0')
  const ss = String(t % 60).padStart(2, '0')
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}
const boolMark = (v) => (v === true ? '✓' : v === false ? '✗' : '–')
const hitClass = (v) => (v == null ? '' : v >= 0.6 ? 'good' : v < 0.4 ? 'bad' : '')
function toggle(arr, v) { const i = arr.indexOf(v); if (i >= 0) arr.splice(i, 1); else arr.push(v) }

// ── ① 场景 ──
const scenes = ref([])
const templates = ref([])
const editId = ref(null)
const form = reactive({ name: '', condition: 'NEU', prompt: '', motion: '' })
const sceneErr = ref('')
const tplPick = ref('')
// 统一清单里的刺激没有 scene_id，退回到刺激 ID（fallback）
const sceneName = (id, fallback = '') => {
  if (!id) return fallback || ''
  const s = scenes.value.find((x) => x.id === id)
  return s ? `${T.value.scenePrefix}${s.no} ${s.name}` : id
}

async function loadScenes() {
  try { const r = await api.listScenes(); scenes.value = r.scenes; templates.value = r.templates } catch { /* 后端未启动 */ }
}
function startEdit(s) { Object.assign(form, { name: s.name, condition: s.condition, prompt: s.prompt, motion: s.motion }); sceneErr.value = ''; editId.value = s.id }
function startNew() { Object.assign(form, { name: '', condition: 'NEU', prompt: '', motion: '' }); sceneErr.value = ''; editId.value = '__new__' }
async function saveEdit() {
  sceneErr.value = ''
  try {
    const r = editId.value === '__new__' ? await api.createScene({ ...form }) : await api.updateScene(editId.value, { ...form })
    scenes.value = r.scenes
    editId.value = null
  } catch (e) { sceneErr.value = e.message }
}
async function removeScene(s) {
  if (!window.confirm(T.value.deleteSceneConfirm)) return
  scenes.value = (await api.deleteScene(s.id)).scenes
}
async function move(i, d) {
  const ids = scenes.value.map((s) => s.id)
  ;[ids[i], ids[i + d]] = [ids[i + d], ids[i]]
  scenes.value = (await api.reorderScenes(ids)).scenes
}
async function addTemplate() {
  scenes.value = (await api.createScene({ template: tplPick.value })).scenes
  tplPick.value = ''
}

// ── ② 生成 ──
const gp = reactive({ scene_ids: [], per_scene: 3, seed: -1, pano: { steps: 20 },
  video: { enabled: false, steps: 20, frames: 121 }, output: { width: 2048, duration_s: 30 } })
const gen = reactive({ running: false, total: 0, done: 0, failed: 0, current: null, log: [], avg_pair_s: null, eta_s: null })
const genErr = ref('')
const genPct = computed(() => (gen.total ? Math.round(((gen.done + gen.failed) / gen.total) * 100) : 0))
async function loadGen() {
  try {
    const s = await api.genStatus()
    const changed = s.done !== gen.done || (gen.running && !s.running)
    Object.assign(gen, s)
    if (changed) refreshAll()
  } catch { /* 忽略 */ }
}
async function startGen() {
  genErr.value = ''
  try { Object.assign(gen, await api.genStart(JSON.parse(JSON.stringify(gp)))) } catch (e) { genErr.value = e.message }
}
async function stopGen() { try { Object.assign(gen, await api.genStop()) } catch (e) { genErr.value = e.message } }

// ── ③ 选图 ──
const items = ref([])
const pickOnlyOpen = ref(false)
const itemsByScene = computed(() => {
  const m = {}
  for (const it of items.value) (m[it.scene_id || ''] ||= []).push(it)
  return m
})
const pickScenes = computed(() => scenes.value.filter((s) => !pickOnlyOpen.value || !s.selected))
async function loadItems() { try { items.value = (await api.listItems()).items } catch { /* 忽略 */ } }
async function refreshAll() { await Promise.all([loadScenes(), loadItems()]) }
async function choose(s, m) {
  try { scenes.value = (await api.selectPair(s.id, s.selected_pair === m.pair_id ? '' : m.pair_id)).scenes } catch (e) { alert(e.message) }
}
async function qc(m, q) {
  try {
    const upd = await api.setQc(m.pair_id, q)
    items.value = items.value.map((x) => (x.pair_id === upd.pair_id ? upd : x))
  } catch (e) { alert(e.message) }
}
async function removePair(m) {
  if (!window.confirm(T.value.deleteConfirm)) return
  await api.deletePair(m.pair_id)
  await refreshAll()
}
const panoSrc = ref(null)
const videoSrc = ref(null)

// ── ④ 实验流程 ──
const pf = reactive({ scene_ids: [], order: 'random', line: 'image', rest_s: 60, fixation_s: 5, stimulus_s: 30,
  rating_timeout_s: 0, recovery_s: 10, posed_reps: 2, posed_hold_s: 4, posed_relax_s: 3, break_every: 0, break_s: 120,
  long_recovery_arousal: 7, recovery_long_s: 30, require_label7: true, ask_intensity: true, min_fea_coverage: 0.8,
  requeue_bad: true, max_attempts: 2, extra_ids: [], templates: {} })
const catalog = ref([])
async function loadCatalog() {
  try { catalog.value = (await api.listCatalog()).items || [] } catch { /* 忽略 */ }
}
async function patchCat(c, body) {
  try {
    await api.patchCatalog(c.id, body)
    await loadCatalog()
    await loadProto()
  } catch (e) { protoErr.value = e.message }
}
const proto = reactive({ problems: [], warnings: [], n_trials: 0, estimate_s: 0 })
const protoRaw = ref(null)          // 后端当前保存的流程（protocol.get()，与 meta.protocol 同源；pf 里可能有未保存的改动）
const protoErr = ref('')
const protoSaved = ref(false)
// warnings：protocol.resolve() 的非阻断提示（如计划试次数 < MIN_TRIALS）；旧后端没有该字段
const protoInfo = (r) => ({ problems: r.problems || [], warnings: r.warnings || [], n_trials: r.n_trials, estimate_s: r.estimate_s })
async function loadProto() {
  try {
    const r = await api.getProtocol()
    if (r.protocol && typeof r.protocol === 'object') protoRaw.value = r.protocol
    Object.assign(pf, r.protocol)
    if (!pf.scene_ids.length) pf.scene_ids = scenes.value.map((s) => s.id)
    Object.assign(proto, protoInfo(r))
  } catch { /* 忽略 */ }
}
async function saveProto() {
  protoErr.value = ''
  try {
    const r = await api.saveProtocol(JSON.parse(JSON.stringify(pf)))
    if (r.protocol && typeof r.protocol === 'object') protoRaw.value = r.protocol
    Object.assign(proto, protoInfo(r))
    protoSaved.value = true
    setTimeout(() => { protoSaved.value = false }, 2000)
  } catch (e) { protoErr.value = e.message }
}


// ── ⑤ 运行 ──
const pb = reactive({ mode: 'idle', phase: 'idle', stimulus: null, paused: false, run: null,
  phase_duration_s: null, phase_elapsed_s: 0, waiting_headset: false, recording: false,
  auto_pause_reason: '', write_warning: '' })
const hs = reactive({ presence: null, fea_hz: 0, clock_offset_ms: null, cached_count: 0, prefetch_count: 0, error: '', age_s: null })
const busy = ref(false)
const runErr = ref('')
const subjectId = ref('')
const runSeed = ref(-1)
const consentTier2 = ref(false)
const pilot = ref(false)
const forceStart = ref(false)
const resumeTarget = ref(null)      // 续跑：⑥ 里点「续跑」的那一场 {subject_id, session_id, seed}
const blankInfo = () => ({ age: null, gender: '', handedness: '', glasses: '', headset_fit: null,
  consent_general: false, operator: '', notes: '' })
const subjInfo = reactive(blankInfo())
const seqList = ref([])
const phasePct = computed(() => (pb.phase_duration_s ? Math.min(100, Math.round((pb.phase_elapsed_s / pb.phase_duration_s) * 100)) : 0))
const curScene = computed(() => {
  const it = seqList.value.find((x) => x.trial === pb.run?.index)
  return it ? `${it.scene_no ? T.value.scenePrefix + it.scene_no + ' ' : ''}${it.scene_name || it.stimulus_id}` : ''
})

// 当前要开始的类型：protocol（按 ④ 流程）/ resume（续跑原会话）/ compare（⑦ 对比评定）
const startMode = computed(() => (tab.value === 'cmp' ? 'compare' : resumeTarget.value ? 'resume' : 'protocol'))

// 受试者 ID：与后端 safe_path.is_safe_id 一致，只留 ASCII 字母 / 数字 / _ / -（先做 NFKC，全角「ｐ０１」变成「p01」），
// 并统一小写（Windows 目录不分大小写，p01 与 P01 会落进同一文件夹）
const startSubject = computed(() => subjectId.value.normalize('NFKC').replace(/[^A-Za-z0-9_-]/g, '').toLowerCase())
const numOrNull = (v) => (v === '' || v == null || !Number.isFinite(Number(v)) ? null : Number(v))
function subjectInfoBody() {
  return {
    age: numOrNull(subjInfo.age), gender: subjInfo.gender, handedness: subjInfo.handedness, glasses: subjInfo.glasses,
    headset_fit: numOrNull(subjInfo.headset_fit), consent_general: !!subjInfo.consent_general,
    operator: String(subjInfo.operator || '').trim(), notes: String(subjInfo.notes || '').trim(),
  }
}
// 一场结束后清空受试者 ID / tier-2 同意 / 表单（O9）；操作员不是受试者信息，保留
function resetSubjectForm() {
  const op = subjInfo.operator
  subjectId.value = ''
  consentTier2.value = false
  pilot.value = false
  forceStart.value = false
  resumeTarget.value = null
  srvPf.value = null
  Object.assign(subjInfo, blankInfo(), { operator: op })
}

// ── 头显状态（/playback/headset；新字段在旧后端上缺失时显示「–」）──
// 在线 = StimulusPlayer 自己的回报 < 3 s（不用通用 presence：旧版控制面板的心跳也会刷新它）
const hsOnline = computed(() => (typeof hs.headset_online === 'boolean' ? hs.headset_online : hs.age_s != null && hs.age_s < 3))
// FEA 速率：新后端的 fea_hz 是头显端采样率（头显停报后仍保留最后一次的值），fea_hz_recv 是后端最近 5 秒实收。
// 与 preflight 的 fea_hz 检查同一规则取两者较小值，这样时钟未知不上传 / 上传失败 / 掉线时都会显示为不正常；
// 旧后端没有 fea_hz_recv 时 fea_hz 本身就是实收速率。头显离线时一律不算正常。
const numOrNaN = (v) => (v === '' || v == null ? NaN : Number(v))
const feaHz = computed(() => {
  const head = numOrNaN(hs.fea_hz)
  const recv = numOrNaN(hs.fea_hz_recv)
  if (Number.isFinite(head) && Number.isFinite(recv)) return Math.min(head, recv)
  return Number.isFinite(recv) ? recv : Number.isFinite(head) ? head : 0
})
const feaOk = computed(() => hsOnline.value && feaHz.value >= FEA_MIN_HZ)
const hz1 = (v) => Math.round(Number(v) * 10) / 10
const feaText = computed(() => `${hz1(feaHz.value)} Hz`)
const feaDetail = computed(() => {            // 头显采样 / 后端实收 分开显示，便于判断是采不到还是传不上来
  const head = numOrNaN(hs.fea_hz)
  const recv = numOrNaN(hs.fea_hz_recv)
  if (!Number.isFinite(head) || !Number.isFinite(recv)) return ''
  return `${T.value.feaHead} ${hz1(head)} · ${T.value.feaRecv} ${hz1(recv)} Hz`
})
const transportText = computed(() => (hs.transport ? (T.value.transports[hs.transport] || hs.transport) : '–'))
const batteryCharging = computed(() => ['Charging', 'Full'].includes(hs.battery_state))
const batteryText = computed(() => {
  const b = Number(hs.battery)
  if (hs.battery == null || !Number.isFinite(b) || b < 0) return '–'
  return `${Math.round(b * 100)}%${batteryCharging.value ? ' ⚡' : ''}`
})
const batteryLow = computed(() => {
  const b = Number(hs.battery)
  return hs.battery != null && Number.isFinite(b) && b >= 0 && b < 0.3 && !batteryCharging.value
})
const wornText = computed(() => (hs.user_present === true ? T.value.worn : hs.user_present === false ? T.value.notWorn : '–'))
const wornClass = computed(() => (hs.user_present === true ? 'good' : hs.user_present === false ? 'bad' : ''))

// 已用时 / 预计总时长：新后端给 run.elapsed_s（不含暂停）/ run.est_total_s；旧后端退回到开始时刻和 ④ 的估计
const runElapsed = computed(() => {
  const r = pb.run
  if (!r) return null
  if (r.elapsed_s != null) return r.elapsed_s
  return pb.mode === 'sequence' && r.started_ms && pb.server_ms ? (pb.server_ms - r.started_ms) / 1000 : null
})
const runEst = computed(() => pb.run?.est_total_s ?? (pb.run?.kind === 'protocol' ? proto.estimate_s || null : null))
const ratingSlow = computed(() => pb.phase === 'rating' && (Number(pb.phase_elapsed_s) || 0) > RATING_SLOW_S)

// ── 开始前检查（GET /api/stimlib/preflight，每 2 秒）──
const pre = reactive({ loaded: false, legacy: false, err: '', ok: null, checks: [], subject_sessions: [],
  planned_trials: null, min_trials: null, est_minutes: null })
const pfSubject = computed(() => (tab.value === 'run' && resumeTarget.value ? resumeTarget.value.subject_id : startSubject.value))
let pfPromise = null
let pfLegacyAt = 0
async function fetchPreflight() {
  try {
    const r = await api.preflight(pfSubject.value)
    Object.assign(pre, { loaded: true, legacy: false, err: '', ok: r.ok ?? null,
      checks: Array.isArray(r.checks) ? r.checks : [], subject_sessions: r.subject_sessions || [],
      planned_trials: r.planned_trials ?? null, min_trials: r.min_trials ?? null, est_minutes: r.est_minutes ?? null })
  } catch (e) {
    if (e.status === 404 || e.status === 405) {           // 旧后端没有 /preflight：退回到页面本地检查
      pfLegacyAt = Date.now()
      Object.assign(pre, { loaded: true, legacy: true, err: '', ok: null, checks: [], subject_sessions: [],
        planned_trials: null, min_trials: null, est_minutes: null })
    } else {
      pre.err = e.message
    }
  }
}
function loadPreflight() {
  if (!pfPromise) pfPromise = fetchPreflight().finally(() => { pfPromise = null })
  return pfPromise
}
async function freshPreflight() {           // 点开始时要最新结果：等在途请求结束后再取一次
  if (pfPromise) await pfPromise
  return loadPreflight()
}
function pollPreflight() {
  if (!(tab.value === 'run' || tab.value === 'cmp') || pb.mode === 'sequence' || document.hidden) return
  if (pre.legacy && Date.now() - pfLegacyAt < 15000) return     // 旧后端：少打几次 404
  loadPreflight()
}
function legacyChecks() {
  const sid = (pfSubject.value || '').toLowerCase()
  const existing = sid ? sessions.value.filter((s) => String(s.subject_id || '').toLowerCase() === sid).map((s) => s.session_id) : []
  return [
    { key: 'online', ok: hsOnline.value, level: 'error', msg: hs.age_s != null ? `${hs.age_s} s` : '' },
    { key: 'fea_hz', ok: feaOk.value, level: 'error', msg: feaText.value },
    { key: 'clock', ok: hs.clock_offset_ms != null, level: 'error', msg: hs.clock_offset_ms != null ? `${hs.clock_offset_ms} ms` : '' },
    { key: 'cache', ok: !!hs.prefetch_count && hs.cached_count >= hs.prefetch_count, level: 'error',
      msg: `${hs.cached_count || 0}/${hs.prefetch_count || 0}` },
    { key: 'protocol', ok: !proto.problems?.length, level: 'error', msg: (proto.problems || []).join('；') },
    { key: 'subject_reuse', ok: !existing.length, level: 'warn', msg: existing.join(', ') },
  ]
}
// ⑦ 对比评定的播放列表成员：与后端 build_compare_playlist 同样的筛选和 A/B 分配（洗牌只改顺序，不改成员）
const strCmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
function compareIds(group) {
  const pairs = items.value.filter((m) => ['ok', 'image_only'].includes(m.status) && m.qc !== 'reject')
  const out = []
  for (const cond of options.conditions.map((c) => c.key)) {
    const cp = pairs.filter((m) => m.condition === cond).sort((a, b) => strCmp(String(a.pair_id), String(b.pair_id)))
    cp.forEach((m, j) => {
      const byLine = Object.fromEntries((m.stimuli || []).map((s) => [s.line, s]))
      if (group === 'A' || group === 'B') {
        const s = byLine[(j % 2 === 0) === (group === 'A') ? 'image' : 'video'] || byLine.image
        if (s) out.push(s.id)
      } else if (group === 'both') {
        out.push(...Object.values(byLine).map((s) => s.id))
      } else if (byLine[group]) {
        out.push(byLine[group].id)
      }
    })
  }
  return [...new Set(out)]
}
const cmpIds = computed(() => compareIds(cmpGroup.value))
const cmpCachedN = computed(() => {
  const cached = new Set(hs.cached_ids || [])
  return cmpIds.value.filter((i) => cached.has(i)).length
})
// 对比列表的缓存检查（与后端 cache 检查同一规则：从未请求过预缓存算失败；图片库刺激都带媒体）
function compareCacheCheck() {
  const t = T.value
  const ids = cmpIds.value
  const cached = new Set(hs.cached_ids || [])
  const missing = ids.filter((i) => !cached.has(i))
  const requested = typeof hs.prefetch_requested === 'boolean' ? hs.prefetch_requested : Number(hs.prefetch_count) > 0
  let msg
  if (!ids.length) msg = t.cmpEmpty
  else if (!requested) msg = t.cacheNotRequested
  else msg = `${ids.length - missing.length}/${ids.length}` + (missing.length ? ` · ${t.cacheMissing}${missing.slice(0, 5).join('、')}${missing.length > 5 ? '…' : ''}` : '')
  return { key: 'cache', label: t.cmpCacheLabel, level: 'error', ok: !!ids.length && requested && !missing.length, msg }
}
const pfChecks = computed(() => {
  const base = pre.legacy ? legacyChecks() : pre.checks
  const mode = startMode.value
  if (mode === 'protocol') return base
  if (mode === 'resume') return base.map((c) => (PLAYLIST_KEYS.includes(c.key) ? { ...c, scoped: true } : c))
  // compare：后端对比模式没有流程 problems；缓存和试次数按对比列表在页面上算
  const t = T.value
  const n = cmpIds.value.length
  return base.filter((c) => c.key !== 'protocol').map((c) => {
    if (c.key === 'cache') return compareCacheCheck()
    if (c.key === 'trials') {
      return { key: 'trials', label: t.cmpTrialsLabel, level: 'warn', ok: n >= minTrials.value,
        msg: t.pfPlanned.replace('{n}', n).replace('{min}', minTrials.value) }
    }
    return c
  })
})
const pfErrors = computed(() => pfChecks.value.filter((c) => !c.ok && c.level === 'error' && !c.scoped))
const pfClass = (c) => (c.ok ? 'good' : c.level === 'error' && !c.scoped ? 'bad' : 'warn')
const pfMark = (c) => (c.ok ? '✓' : c.level === 'error' && !c.scoped ? '✗' : '⚠')
const pfLabel = (c) => c.label || T.value.pfKeys[c.key] || c.key

// 后端按实际播放列表检查后拒绝开始（400「开始前检查未通过：…」）：记下当时的开始条件，条件一变就作废。
// 有它时显示「强制开始」；不勾强制也能再点开始（处理后由后端重查），勾了就二次确认后带 force:true
const srvPf = ref(null)            // {ctx, msg}
const startCtx = computed(() => {
  const m = startMode.value
  const rt = resumeTarget.value
  return [m, m === 'resume' ? `${rt.subject_id}/${rt.session_id}` : startSubject.value, m === 'compare' ? cmpGroup.value : ''].join('|')
})
const srvBlock = computed(() => (srvPf.value && srvPf.value.ctx === startCtx.value ? srvPf.value : null))
function noteStartError(e) {
  if (e?.status === 400 && String(e.message || '').startsWith(SRV_PF_PREFIX)) {
    srvPf.value = { ctx: startCtx.value, msg: String(e.message).slice(SRV_PF_PREFIX.length).replace(/^[：:]\s*/, '') }
    runErr.value = ''
  } else {
    runErr.value = e?.message || String(e)
  }
}
const startDisabled = computed(() => busy.value || pb.mode === 'sequence'
  || !(resumeTarget.value || startSubject.value) || (pfErrors.value.length > 0 && !forceStart.value))

/** 开始前按最新检查结果确认：error 未过 → 需勾选强制并二次确认；后端上次按实际列表拒绝过且勾了强制 → 二次确认；
 *  受试者 ID 已有会话 → 确认。返回 {force} 或 null（取消）。 */
async function confirmPreflight({ resume = false } = {}) {
  await freshPreflight()
  const t = T.value
  const errs = pfErrors.value
  const srv = srvBlock.value
  if (errs.length && !forceStart.value) {
    runErr.value = t.pfBlocked + errs.map(pfLabel).join('、')
    return null
  }
  const forcing = errs.length > 0 || (!!srv && forceStart.value)
  if (forcing) {
    const lines = errs.map((c) => `✗ ${pfLabel(c)}${c.msg ? '：' + c.msg : ''}`)
    if (srv) lines.push(`✗ ${t.srvPfTitle} ${srv.msg}`)
    if (!window.confirm(t.forceConfirm.replace('{list}', lines.join('\n')))) return null
  }
  if (!resume) {
    const reuse = pfChecks.value.find((c) => c.key === 'subject_reuse' && !c.ok)
    if (reuse) {
      const list = (pre.subject_sessions || []).join(', ') || reuse.msg || ''
      if (!window.confirm(t.reuseConfirm.replace('{s}', pfSubject.value).replace('{list}', list))) return null
    }
  }
  return { force: forcing }
}

async function pollPlayback() {
  try {
    Object.assign(pb, await api.playbackState())
    Object.assign(hs, await api.headsetStatus())
    if (pb.mode === 'sequence' || (pb.run && !seqList.value.length)) seqList.value = (await api.seqItems()).items
  } catch { /* 忽略 */ }
}
async function run(fn) {
  busy.value = true
  runErr.value = ''
  try {
    const s = await fn()
    if (s && 'phase' in s) Object.assign(pb, s)
  } catch (e) { runErr.value = e.message } finally { busy.value = false }
}
const cmd = (c, extra = {}) => run(() => api.playbackCmd(c, extra))
async function startRun() {
  if (busy.value) return
  runErr.value = ''
  const rt = resumeTarget.value
  const sid = rt ? rt.subject_id : startSubject.value
  if (!sid) return
  const t = T.value
  if (rt && !window.confirm(t.resumeConfirm.replace('{s}', `${rt.subject_id}/${rt.session_id}`))) return
  busy.value = true
  try {
    const ok = await confirmPreflight({ resume: !!rt })
    if (!ok) return
    if (!rt && !subjInfo.consent_general && !pilot.value && !window.confirm(t.noConsentConfirm)) return
    const pc = rt ? null : protoChange.value          // 研究中途改了流程 / 换了图：开始前再确认一次（O18）
    if (pc && !window.confirm(t.protoChangedConfirm.replace('{s}', pc.ref).replace('{list}', pc.items.join('\n')))) return
    const seed = rt ? (rt.seed ?? -1) : (numOrNull(runSeed.value) ?? -1)
    const body = { kind: 'protocol', subject_id: sid, seed, consent_tier2: consentTier2.value,
      force: ok.force, pilot: pilot.value, subject_info: subjectInfoBody() }
    if (rt) body.resume_session = rt.session_id
    const s = await api.seqStart(body)
    srvPf.value = null
    if (s && 'phase' in s) Object.assign(pb, s)
    lastRun.value = null
    try { seqList.value = (await api.seqItems()).items } catch { /* 下一次轮询补上 */ }
  } catch (e) { noteStartError(e) } finally { busy.value = false }
}
/** 让头显预缓存「这次要开始的那份列表」：⑦ 对比评定 = 对比列表；续跑 = 原会话没完成的刺激；否则 = ④ 流程（'all'）。 */
async function prefetchForStart() {
  const mode = startMode.value
  const ids = mode === 'compare' ? cmpIds.value : mode === 'resume' ? (resumeTarget.value?.stim_ids || []) : []
  await run(() => api.prefetch(ids.length ? ids : 'all'))
}
/** ⑥ 点「续跑」：切到 ⑤，带着这场的受试者信息，经过开始前检查后再续跑。 */
async function prepareResume(s) {
  resumeTarget.value = { subject_id: s.subject_id, session_id: s.session_id, seed: s.seed, stim_ids: [] }
  subjectId.value = s.subject_id
  const si = s.subject_info || {}
  const op = subjInfo.operator
  Object.assign(subjInfo, blankInfo(), { operator: op })
  for (const k of Object.keys(blankInfo())) if (si[k] != null && si[k] !== '') subjInfo[k] = si[k]
  pilot.value = isPilot(s)
  consentTier2.value = false           // tier-2 同意每次开始都要重新确认
  forceStart.value = false
  runErr.value = ''
  tab.value = 'run'
  // 续跑要播的是原会话没完成的刺激（不是 ④ 当前流程）：从 meta.playlist 取出来，供「预缓存」用。
  // 后端还会去掉续跑链上更早会话里已完成的，所以这里是它的超集，预缓存多几个无妨
  try {
    const d = await api.sessionDetail(s.subject_id, s.session_id)
    const pl = Array.isArray(d?.meta?.playlist) ? d.meta.playlist : []
    const ids = [...new Set(pl.filter((it) => !(it.status === 'rated' && it.quality === 'ok'))
      .map((it) => String(it.stimulus_id || '')).filter(Boolean))]
    const rt = resumeTarget.value
    if (rt && sessKey(rt) === sessKey(s)) resumeTarget.value = { ...rt, stim_ids: ids }
  } catch { /* 拿不到详情时「预缓存」退回到按 ④ 流程 */ }
}
async function stopRun() {
  if (pb.mode === 'sequence' && !window.confirm(T.value.stopConfirm)) return
  await cmd('stop')
}
async function show(stimId) {
  try { Object.assign(pb, await api.playbackCmd('show', { stimulus_id: stimId })) } catch (e) { alert(e.message) }
}

// 操作员代评（手柄失灵时）：POST /api/stimlib/rating，src=operator
const opRate = reactive({ valence: 5, arousal: 5, label7: '' })
watch(() => pb.stimulus?.id, () => Object.assign(opRate, { valence: 5, arousal: 5, label7: '' }))
async function submitOpRating() {
  const stim = pb.stimulus
  if (!stim?.id) return
  const t = T.value
  const lab = opRate.label7 ? (t.emo7[opRate.label7] || opRate.label7) : '–'
  if (!window.confirm(t.opRateConfirm.replace('{v}', opRate.valence).replace('{a}', opRate.arousal).replace('{e}', lab))) return
  await run(() => api.submitRating({ stimulus_id: stim.id, valence: opRate.valence, arousal: opRate.arousal,
    label7: opRate.label7, mode: 'full', src: 'operator', rating_ms: Math.round((Number(pb.phase_elapsed_s) || 0) * 1000) }))
  pollPlayback()
}

// 头显视角（可选；打开后头显才开始编码视频，离开 ⑤ 自动关闭）
const hsViewOn = ref(false)
const hsViewState = ref('idle')
const hsVideo = ref(null)
let hsStream = null
const hsLink = createHeadsetViewLink({
  onStream(s) { hsStream = s; if (hsVideo.value) hsVideo.value.srcObject = s },
  onState(s) { hsViewState.value = s },
})
watch(hsViewOn, (on) => (on ? hsLink.start() : hsLink.stop()))
watch(hsVideo, (el) => { if (el) el.srcObject = hsStream })

// 一场结束：记下这场用于显示 QC 摘要，清空受试者表单，刷新会话列表
const lastRun = ref(null)
let curRun = null
watch(() => pb.run?.session_id, (id) => { if (id) curRun = { subject_id: pb.run.subject_id, session_id: id } })
watch(() => pb.mode, (m, old) => {
  if (old === 'sequence' && m !== 'sequence') {
    lastRun.value = curRun
    resetSubjectForm()
    loadSessions()
  }
})

// ── ⑥ 数据 / ⑦ 对比 ──
const sessions = ref([])
const sessDetail = ref(null)
const sessRow = ref(null)           // 正在查看详情的那一行（带 review / qc / dir）
const cmp = ref(null)
const cmpGroup = ref('A')
const sessKey = (s) => (s ? `${s.subject_id}/${s.session_id}` : '')
const lastRunRow = computed(() => (lastRun.value ? sessions.value.find((s) => sessKey(s) === sessKey(lastRun.value)) || null : null))
async function loadCompare() { try { cmp.value = await api.compareLines() } catch { /* 忽略 */ } }
async function loadSessions() {
  try {
    sessions.value = (await api.listSessions()).sessions || []
    if (sessRow.value) sessRow.value = sessions.value.find((x) => sessKey(x) === sessKey(sessRow.value)) || sessRow.value
  } catch { /* 忽略 */ }
}
async function loadData() {
  await loadSessions()
  loadCompare()
}
async function openSession(s, gotoData = false) {
  try {
    const d = await api.sessionDetail(s.subject_id, s.session_id)
    sessRow.value = s
    sessDetail.value = d
    fillReview(s, d.meta || {})
    if (gotoData) tab.value = 'data'
  } catch (e) { alert(e.message) }
}
function closeSession() { sessDetail.value = null; sessRow.value = null }
async function startCompare() {
  if (busy.value) return
  runErr.value = ''
  const sid = startSubject.value
  if (!sid) return
  busy.value = true
  try {
    const ok = await confirmPreflight()
    if (!ok) return
    const p = pf
    const s = await api.seqStart({ kind: 'compare', subject_id: sid, cb_group: cmpGroup.value,
      fixation_s: p.fixation_s, stimulus_s: p.stimulus_s, rating_timeout_s: p.rating_timeout_s,
      recovery_s: p.recovery_s, rest_s: p.rest_s, force: ok.force, pilot: pilot.value, subject_info: subjectInfoBody() })
    srvPf.value = null
    if (s && 'phase' in s) Object.assign(pb, s)
    lastRun.value = null
    tab.value = 'run'
  } catch (e) { noteStartError(e) } finally { busy.value = false }
}

// 会话标记：训练脚本默认跳过 review.exclude / kind=compare / pilot（接口约定 4.2）
const isPilot = (s) => !!(s?.review?.pilot ?? s?.pilot)
const excludedFromTraining = (s) => !!s?.review?.exclude || s?.kind === 'compare' || isPilot(s)
const forcedList = (s) => (Array.isArray(s?.forced_checks) ? s.forced_checks : [])
  .map((c) => (typeof c === 'string' ? c : c?.key || JSON.stringify(c)))
// meta 里还是 running、但不是正在跑的这场 → 进程中断留下的（O19）
function sessStatusKey(s) {
  const live = pb.mode === 'sequence' && pb.run?.session_id === s.session_id && pb.run?.subject_id === s.subject_id
  return s.status === 'running' && !live ? 'interrupted' : s.status
}
function sessStatusClass(s) {
  const k = sessStatusKey(s)
  return k === 'done' ? 'good' : k === 'running' ? '' : 'bad'
}
const Q_KEYS = ['ok', 'bad', 'not_shown', 'skipped', 'interrupted']
function qualityDist(s) {
  const q = s?.qc
  if (!q) return s?.n_bad ? `${T.value.quality.bad} ${s.n_bad}` : ''
  return Q_KEYS.filter((k) => q[`n_${k}`]).map((k) => `${T.value.quality[k]} ${q[`n_${k}`]}`).join(' · ')
}
const qualityClass = (q) => (!q ? '' : q === 'ok' ? 'good' : q === 'skipped' || q === 'not_shown' ? 'warn' : 'bad')
// 只显示实测帧率；旧 meta 的 fea_rate_hz 是头显声明的名义值（O1），不当作实测
const sessRate = (s) => s?.qc?.fea_rate_measured ?? s?.fea_rate_measured ?? null

// 流程指纹：meta.protocol 的短哈希；和最新一场不同就标黄（研究中途改过流程，O18）
const fpCache = new WeakMap()
function canon(v) {
  if (Array.isArray(v)) return `[${v.map(canon).join(',')}]`
  if (v && typeof v === 'object') return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canon(v[k])}`).join(',')}}`
  return JSON.stringify(v ?? null)
}
function protoFp(s) {
  const p = s?.protocol
  if (!p || typeof p !== 'object') return ''
  if (fpCache.has(p)) return fpCache.get(p)
  let h = 0x811c9dc5
  const str = canon(p)
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193) }
  const out = (h >>> 0).toString(16).padStart(8, '0').slice(0, 6)
  fpCache.set(p, out)
  return out
}
// 参照会话：最近一场正式实验（不含对比评定；优先取没被排除、不是 pilot 的）
const refSession = computed(() => {
  const cands = sessions.value.filter((s) => s.kind !== 'compare' && s.protocol && typeof s.protocol === 'object')
  return cands.find((s) => !excludedFromTraining(s)) || cands[0] || null
})
const latestFp = computed(() => protoFp(refSession.value))

// ── 流程是否和最近一场正式会话一致（O18）──
// 比较两部分：meta.protocol 的各项设置（只比两边都有的键，避免后端新增默认键造成误报），
// 以及各场景选的图（当前 ③ 的 selected_pair vs 参照会话 meta.playlist 里的 pair_id）
const refPairs = ref({ key: '', map: null })
watch(() => [tab.value, sessKey(refSession.value)], async ([t, key]) => {
  const s = refSession.value
  if (t !== 'run' || !s || refPairs.value.key === key) return
  refPairs.value = { key, map: null }
  try {
    const d = await api.sessionDetail(s.subject_id, s.session_id)
    const map = {}
    for (const it of d?.meta?.playlist || []) {
      const sid = String(it.stimulus_id || '')
      if (it.scene_id && sid.includes(':')) map[it.scene_id] = sid.split(':')[0]
    }
    if (refPairs.value.key === key) refPairs.value = { key, map }
  } catch { /* 拿不到详情就只比较流程设置 */ }
})
const protoChange = computed(() => {
  const ref0 = refSession.value
  const cur = protoRaw.value
  if (!ref0 || !cur || typeof cur !== 'object') return null
  const t = T.value
  const old = ref0.protocol
  const keys = Object.keys(cur).filter((k) => k in old && canon(cur[k]) !== canon(old[k])).sort()
  const items = []
  if (keys.length) items.push(t.protoChangedKeys.replace('{list}', keys.join('、')))
  const map = refPairs.value.key === sessKey(ref0) ? refPairs.value.map : null
  if (map) {
    const wanted = Array.isArray(cur.scene_ids) && cur.scene_ids.length ? cur.scene_ids : scenes.value.map((s) => s.id)
    const changed = []
    for (const sid of wanted) {
      const sc = scenes.value.find((x) => x.id === sid)
      const pair = sc ? (sc.selected_pair || sc.selected?.pair_id || '') : ''
      if (sc && pair && map[sid] && map[sid] !== pair) changed.push(`${t.scenePrefix}${sc.no}`)
    }
    if (changed.length) items.push(t.protoChangedScenes.replace('{list}', changed.join('、')))
  }
  return items.length ? { ref: sessKey(ref0), items } : null
})

// 每名受试者汇总 + 下一个可用 ID（O9）
const minTrials = computed(() => pre.min_trials || MIN_TRIALS_DEFAULT)
const subjectSummary = computed(() => {
  const m = {}
  for (const s of sessions.value) {
    const key = String(s.subject_id || '').toLowerCase()
    const e = (m[key] ||= { key, subject_id: s.subject_id, n_sessions: 0, usable: 0, excluded: 0, hasQc: false })
    e.n_sessions += 1
    if (excludedFromTraining(s)) { e.excluded += 1; continue }
    if (s.qc?.usable_trials != null) { e.usable += Number(s.qc.usable_trials) || 0; e.hasQc = true }
  }
  return Object.values(m).sort((a, b) => a.key.localeCompare(b.key, undefined, { numeric: true }))
})
const suggestedId = computed(() => {
  const ids = new Set(sessions.value.map((s) => String(s.subject_id || '').toLowerCase()))
  if (!ids.size) return 'p01'
  const byPrefix = {}
  for (const id of ids) {
    const mm = /^([a-z_-]*)(\d+)$/.exec(id)
    if (!mm) continue
    const e = (byPrefix[mm[1]] ||= { n: 0, max: 0, width: 0 })
    e.n += 1
    e.max = Math.max(e.max, Number(mm[2]))
    e.width = Math.max(e.width, mm[2].length)
  }
  const best = Object.entries(byPrefix).sort((a, b) => b[1].n - a[1].n)[0]
  if (!best) return ''
  const [prefix, e] = best
  let n = e.max + 1
  let id = ''
  do { id = prefix + String(n).padStart(e.width, '0'); n += 1 } while (ids.has(id))
  return id
})

// 会话详情：逐试次表（meta.playlist）+ 评分（selfreport.csv，按 trial 对上）
const detailTrials = computed(() => (Array.isArray(sessDetail.value?.meta?.playlist) ? sessDetail.value.meta.playlist : []))
const ratingsByTrial = computed(() => {
  const m = {}
  for (const r of sessDetail.value?.ratings || []) if (r.trial !== '' && r.trial != null) m[String(r.trial)] = r
  return m
})
const ratingFor = (it) => ratingsByTrial.value[String(it.trial)] || null
function ratingText(r) {
  if (!r) return ''
  const lab = r.label7 ? ` ${T.value.emo7[r.label7] || r.label7}` : ''
  const op = r.rating_src === 'operator' ? ` (${T.value.byOperator})` : ''
  return `V${r.valence} A${r.arousal}${lab}${op}`
}
function trialName(it) {
  const sc = it.scene_id ? scenes.value.find((x) => x.id === it.scene_id) : null
  return sc ? `${T.value.scenePrefix}${sc.no} ${sc.name}` : (it.scene_name || it.stimulus_id || '')
}
function exposedMark(it) {
  if (it.exposed != null && it.exposed !== '') return Number(it.exposed) ? '✓' : '✗'
  if (!it.onset_src) return '–'
  return it.onset_src === 'timeout' ? '(✗)' : '(✓)'     // 旧数据没有 exposed：按 onset_src 不为 timeout 推断
}
// 可用试次统一规则（接口约定 2.5）：quality == ok 且 attempt == 1 且已评分
const trialUsable = (it) => it.quality === 'ok' && Number(it.attempt) === 1 && (it.status === 'rated' || !!ratingFor(it))
const detailInfo = computed(() => {
  const m = sessDetail.value?.meta
  if (!m) return []
  const t = T.value
  const si = m.subject_info || {}
  const hd = m.headset || {}
  const opt = (map, v) => (v ? map?.[v] || v : '')
  const rate = m.fea_rate_measured ?? sessRow.value?.qc?.fea_rate_measured
  const forced = forcedList(m)
  return [
    { k: t.kindLabel, v: m.kind === 'compare' ? t.kindCompare : m.kind },
    { k: t.status, v: m.status ? (t.sessStatus[sessRow.value ? sessStatusKey(sessRow.value) : m.status] || m.status) : '' },
    { k: 'pilot', v: m.pilot ? '✓' : '', cls: 'warn' },
    { k: t.siAge, v: si.age },
    { k: t.siGender, v: opt(t.genderOpts, si.gender) },
    { k: t.siHand, v: opt(t.handOpts, si.handedness) },
    { k: t.siGlasses, v: opt(t.glassesOpts, si.glasses) },
    { k: t.siFit, v: si.headset_fit },
    { k: t.siConsent, v: si.consent_general == null ? '' : boolMark(!!si.consent_general), cls: si.consent_general === false ? 'bad' : '' },
    { k: t.siOperator, v: si.operator },
    { k: t.siNotes, v: si.notes },
    { k: t.hsApp, v: hd.app_version },
    { k: t.hsTransport, v: hd.transport ? (t.transports[hd.transport] || hd.transport) : '' },
    { k: t.hsDisplay, v: hd.display_hz ? `${hd.display_hz} Hz` : '' },
    { k: t.hsFtSrc, v: hd.ft_src ? (t.ftSrc[hd.ft_src] || hd.ft_src) : '' },
    { k: t.feaRate, v: rate != null ? `${fmt(rate, 1)} Hz` : '' },
    { k: 'backend', v: m.backend_rev },
    { k: t.resumedTag, v: m.resumed_from },
    { k: t.forcedChecks, v: forced.join(', '), cls: 'bad' },
  ].filter((d) => d.v !== '' && d.v != null)
})

// 复核（POST /sessions/{s}/{sid}/review，合并写 review.json）
const rv = reactive({ exclude: false, exclude_reason: '', pilot: false, notes: '',
  q: Object.fromEntries(QN_KEYS.map((k) => [k, null])) })
const rvBusy = ref(false)
const rvErr = ref('')
const rvSaved = ref(false)
function fillReview(row, meta) {
  const r = row?.review || {}
  const q = r.questionnaires || {}
  Object.assign(rv, { exclude: !!r.exclude, exclude_reason: r.exclude_reason || '',
    pilot: !!(r.pilot ?? meta?.pilot ?? row?.pilot), notes: r.notes || '' })
  for (const k of QN_KEYS) rv.q[k] = q[k] ?? null
  rvErr.value = ''
  rvSaved.value = false
}
async function postReview(s, body) {
  const res = await api.saveReview(s.subject_id, s.session_id, body)
  const merged = { ...(res?.review ?? res ?? {}) }
  delete merged.ok
  const out = Object.keys(merged).length ? merged : { ...(s.review || {}), ...body }   // 后端没回内容时用本地合并
  for (const x of sessions.value) if (sessKey(x) === sessKey(s)) x.review = out
  if (sessRow.value && sessKey(sessRow.value) === sessKey(s)) sessRow.value.review = out
  return out
}
async function saveReviewForm() {
  if (!sessRow.value) return
  rvBusy.value = true
  rvErr.value = ''
  try {
    const questionnaires = Object.fromEntries(QN_KEYS.map((k) => [k, numOrNull(rv.q[k])]))
    const merged = await postReview(sessRow.value, { exclude: rv.exclude,
      exclude_reason: rv.exclude ? String(rv.exclude_reason || '').trim() : '', pilot: rv.pilot,
      notes: String(rv.notes || '').trim(), questionnaires })
    fillReview({ review: merged }, sessDetail.value?.meta)
    rvSaved.value = true
    setTimeout(() => { rvSaved.value = false }, 2000)
  } catch (e) { rvErr.value = e.message } finally { rvBusy.value = false }
}
async function toggleExclude(s) {
  const t = T.value
  try {
    let merged
    if (s.review?.exclude) {
      if (!window.confirm(t.unexcludeConfirm)) return
      merged = await postReview(s, { exclude: false, exclude_reason: '' })
    } else {
      const reason = window.prompt(t.excludePrompt, '')
      if (reason === null) return
      merged = await postReview(s, { exclude: true, exclude_reason: reason.trim() })
    }
    if (sessRow.value && sessKey(sessRow.value) === sessKey(s)) {
      rv.exclude = !!merged.exclude
      rv.exclude_reason = merged.exclude_reason || ''
    }
  } catch (e) { alert(e.message) }
}

// ── 生命周期 ──
let genTimer = null
let pbTimer = null
let pfTimer = null
onMounted(async () => {
  try { options.conditions = (await api.getOptions()).conditions } catch { /* 忽略 */ }
  await refreshAll()
  gp.scene_ids = scenes.value.map((s) => s.id)
  await loadProto()
  loadCatalog()
  loadGen()
  pollPlayback()
  if (tab.value === 'data' || tab.value === 'cmp') loadData()
  if (tab.value === 'run') loadSessions()
  if (tab.value === 'run' || tab.value === 'cmp') loadPreflight()
  genTimer = setInterval(loadGen, 3000)
  pbTimer = setInterval(pollPlayback, 1000)
  pfTimer = setInterval(pollPreflight, 2000)
})
onUnmounted(() => {
  clearInterval(genTimer)
  clearInterval(pbTimer)
  clearInterval(pfTimer)
  hsLink.stop()
})
</script>

<style scoped>
.comfy-panel {
  flex: 1; display: flex; flex-direction: column; min-height: 0;
  background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius); overflow: hidden;
}
.comfy-header {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 12px 16px; border-bottom: 1px solid var(--color-border); background: var(--color-surface-2);
}
.header-left { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.header-right { display: flex; gap: 12px; }
.panel-title { font-weight: 700; font-size: 0.95rem; }
.tabs { display: flex; gap: 4px; flex-wrap: wrap; }
.tab-btn {
  padding: 5px 12px; border-radius: 6px; border: 1px solid var(--color-border);
  background: transparent; color: var(--color-text-muted); font-size: 0.78rem; cursor: pointer;
}
.tab-btn.active { border-color: #2563eb; color: #fff; background: #2563eb; }
.tab-btn.adv { border-style: dashed; }
.conn-badge { display: inline-flex; align-items: center; gap: 6px; font-size: 0.75rem; color: var(--color-text-muted); }
.conn-dot { width: 8px; height: 8px; border-radius: 50%; background: #666; }
.conn-ok .conn-dot { background: #2ecc71; }
.conn-off .conn-dot { background: #ff6b6b; }

.body { flex: 1; min-height: 0; overflow-y: auto; padding: 14px 16px 24px; display: flex; flex-direction: column; gap: 10px; }
.sec {
  border: 1px solid var(--color-border); border-radius: var(--radius); background: var(--color-surface-2);
  padding: 10px 12px; display: flex; flex-direction: column; gap: 8px;
}
.sec-title { font-size: 0.8rem; font-weight: 700; letter-spacing: 0.04em; }
.hint { font-size: 0.76rem; color: var(--color-text-muted); line-height: 1.6; }
.muted { color: var(--color-text-muted); font-size: 0.78rem; }
.small { font-size: 0.7rem; }
.bad { color: #ff6b6b; font-size: 0.8rem; }
.good { color: #2ecc71; font-size: 0.8rem; }
.warn { color: #f0b43c; font-size: 0.8rem; }
.mono { font-family: Consolas, monospace; font-size: 0.72rem; }
.nowrap { white-space: nowrap; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.row.tight { gap: 4px; }
.grid4 { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 8px; align-items: end; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field-label { font-size: 0.72rem; font-weight: 600; color: var(--color-text-muted); }
.check { display: inline-flex; align-items: center; gap: 6px; font-size: 0.78rem; color: var(--color-text-muted); }
.fold > summary { cursor: pointer; font-size: 0.78rem; color: var(--color-text-muted); }
.checks { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; }

.ctrl-num, .ctrl-select, .ctrl-area {
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: 8px;
  color: var(--color-text); font-size: 0.82rem; padding: 6px 9px; outline: none; width: 100%; font-family: inherit;
}
.ctrl-area { resize: vertical; line-height: 1.5; }
.tpl-select { width: auto; min-width: 220px; }
.preset-btns { display: flex; gap: 5px; flex-wrap: wrap; }
.preset-btn {
  padding: 4px 10px; border-radius: 6px; border: 1px solid var(--color-border); background: transparent;
  color: var(--color-text-muted); font-size: 0.74rem; cursor: pointer;
}
.preset-btn.active { border-color: #2563eb; color: #8fb0ff; background: rgba(37, 99, 235, 0.12); }
.btn-primary {
  padding: 8px 18px; border: none; border-radius: 8px; background: #2563eb; color: #fff;
  font-size: 0.85rem; font-weight: 700; cursor: pointer;
}
.btn-primary.big { padding: 10px 28px; font-size: 0.95rem; }
.btn-ghost {
  padding: 7px 14px; border: 1px solid var(--color-border); border-radius: 8px; background: transparent;
  color: var(--color-text); font-size: 0.8rem; cursor: pointer;
}
.btn-primary:disabled, .btn-ghost:disabled, .mini:disabled { opacity: 0.4; cursor: not-allowed; }
.btn-ghost.danger, .mini.danger { color: #ff6b6b; border-color: rgba(255, 107, 107, 0.4); }
.icon-btn { background: transparent; border: 1px solid var(--color-border); border-radius: 6px; color: var(--color-text); cursor: pointer; padding: 2px 8px; }

.progress-bar { height: 6px; border-radius: 3px; background: var(--color-border); overflow: hidden; }
.progress-fill { height: 100%; background: #2563eb; transition: width 0.3s ease; }
.status-msg { font-size: 0.78rem; border-radius: 6px; padding: 7px 10px; }
.msg-error { background: rgba(255, 107, 107, 0.12); color: #ff6b6b; }
.log {
  max-height: 180px; overflow-y: auto; font-family: Consolas, monospace; font-size: 0.7rem;
  color: var(--color-text-muted); background: var(--color-surface); border-radius: 6px; padding: 6px 8px;
}
.code {
  font-family: Consolas, monospace; font-size: 0.74rem; background: var(--color-surface); border-radius: 6px;
  padding: 8px 10px; white-space: pre-wrap; color: var(--color-text);
}

.tbl { width: 100%; border-collapse: collapse; font-size: 0.78rem; }
.tbl th, .tbl td { padding: 6px 8px; border-bottom: 1px solid var(--color-border); text-align: left; vertical-align: top; }
.tbl th { color: var(--color-text-muted); font-weight: 600; }
.tbl tr.cur td { background: rgba(37, 99, 235, 0.15); }
.tbl tr.editing td { background: rgba(37, 99, 235, 0.06); }
.prompt-cell { max-width: 420px; color: var(--color-text-muted); font-size: 0.74rem; }
.mini-thumb { width: 120px; aspect-ratio: 2 / 1; object-fit: cover; border-radius: 4px; cursor: zoom-in; }
.edit-form { display: flex; flex-direction: column; gap: 8px; }
.flow-line { font-size: 0.78rem; color: var(--color-text-muted); line-height: 1.8; }
.flow-line .step { color: var(--color-text); }
.flow-line .loop { color: #8fb0ff; }

.lib-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 10px; }
.card { border: 2px solid var(--color-border); border-radius: var(--radius); background: var(--color-surface); overflow: hidden; }
.card.chosen { border-color: #2ecc71; }
.card.rejected { opacity: 0.45; }
.thumb { width: 100%; aspect-ratio: 2 / 1; object-fit: cover; display: block; cursor: zoom-in; }
.card-body { padding: 7px; display: flex; flex-direction: column; gap: 5px; }
.tag { font-size: 0.7rem; padding: 1px 7px; border-radius: 4px; background: rgba(37, 99, 235, 0.18); color: #8fb0ff; }
.tag.warn { background: rgba(240, 180, 60, 0.18); color: #f0b43c; }
.tag.rec { background: rgba(255, 70, 70, 0.2); color: #ff6b6b; }
.big-tag { font-size: 0.85rem; padding: 3px 10px; }
.mini {
  padding: 3px 8px; border-radius: 5px; border: 1px solid var(--color-border); background: transparent;
  color: var(--color-text-muted); font-size: 0.72rem; cursor: pointer;
}
.mini.accent { border-color: #2563eb; color: #8fb0ff; }
.mini.on.q-reject { background: rgba(255, 107, 107, 0.18); color: #ff6b6b; border-color: #ff6b6b; }
.verdict { font-size: 0.82rem; line-height: 1.6; }

/* ⑤ 开始前检查 / 运行监控 */
.kv-row { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 0.76rem; color: var(--color-text); }
.kv-row b { color: var(--color-text-muted); font-weight: 600; margin-right: 2px; }
.pf-list { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 4px 14px; }
.pf-list li { display: flex; align-items: baseline; gap: 6px; font-size: 0.8rem; }
.pf-list li .pf-label { color: var(--color-text); }
.pf-mark { width: 1.1em; text-align: center; font-weight: 700; }
.check.force { color: #ff6b6b; font-weight: 600; }
.banner { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; border-radius: 8px; padding: 8px 12px; font-size: 0.82rem; }
.banner.alert { background: rgba(255, 70, 70, 0.16); border: 1px solid #ff6b6b; color: #ff8f8f; }
.banner.warnb { background: rgba(240, 180, 60, 0.14); border: 1px solid #f0b43c; color: #f0b43c; }
.banner.info { background: rgba(37, 99, 235, 0.1); border: 1px solid rgba(37, 99, 235, 0.45); color: var(--color-text); }
.op-rate { border: 1px dashed var(--color-border); border-radius: 8px; padding: 6px 10px; }
.op-rate .ctrl-select { width: auto; min-width: 72px; }
.hs-view { display: flex; flex-direction: column; gap: 4px; max-width: 640px; }

/* ⑥ 数据 */
.tbl tr.excluded td { opacity: 0.55; }
.tag.bad-tag { background: rgba(255, 107, 107, 0.18); color: #ff6b6b; }
.detail { display: flex; flex-direction: column; gap: 8px; border-top: 1px solid var(--color-border); padding-top: 8px; }
.review { display: flex; flex-direction: column; gap: 6px; border: 1px solid var(--color-border); border-radius: 8px; padding: 8px 10px; }
.ctrl-num.reason { width: auto; min-width: 260px; flex: 1; }
.small-title { font-size: 0.76rem; }
.steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 6px; font-size: 0.78rem; }
.steps .code { margin: 2px 0 0; }

.overlay { position: fixed; inset: 0; background: rgba(0, 0, 0, 0.8); display: flex; align-items: center; justify-content: center; z-index: 50; }
.video-box { position: relative; width: min(1400px, 94vw); }
.video { width: 100%; border-radius: 8px; background: #000; }
.close { position: absolute; top: 8px; right: 8px; }
</style>
