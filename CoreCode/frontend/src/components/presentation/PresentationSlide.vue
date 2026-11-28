<template>
  <section class="slide" :class="['s-' + slide.id, { preview }]">
    <!-- ───────── 封面 ───────── -->
    <template v-if="slide.id === 'title'">
      <div class="bleed">
        <PanoSphere :src="A('pano/S07.jpg')" :preview="preview" :active="active" :auto-rotate="2.2" :lon="-20" :lat="4" :fov="78" />
      </div>
      <div class="bleed shade-left"></div>
      <div class="cover">
        <div class="cover-kicker">{{ t(meta.kicker) }} · {{ meta.date }}</div>
        <h1>{{ t(meta.title) }}</h1>
        <p class="cover-sub">{{ t(meta.subtitle) }}</p>
        <div class="cover-by">
          <div class="who">{{ t(meta.presenter) }}</div>
          <div class="aff">{{ t(meta.affiliation) }}</div>
        </div>
      </div>
      <div class="cover-credit">{{ t(sceneById.S07) }} —{{ lang === 'ja' ? '実験で使用する AI 生成 360° 刺激' : '实验所用的 AI 生成 360° 刺激' }}</div>
    </template>

    <!-- ───────── 目录 ───────── -->
    <template v-else-if="slide.id === 'outline'">
      <header class="hd"><h2>{{ t(slide.title) }}</h2></header>
      <div class="outline">
        <div v-for="(s, k) in SECTIONS" :key="k" class="ol-item">
          <span class="ol-no">{{ s.no }}</span>
          <span class="ol-name">{{ t(s) }}</span>
        </div>
      </div>
      <div class="outline-strip">
        <img v-for="id in ['S02', 'S06', 'S05', 'S11', 'S04', 'S12']" :key="id" :src="A(`thumbs/${id}.jpg`)" alt="" />
      </div>
    </template>

    <!-- ───────── 其余页：统一页眉 ───────── -->
    <template v-else>
      <template v-if="slide.id === 'summary'">
        <div class="bleed">
          <PanoSphere :src="A('pano/S22.jpg')" :preview="preview" :active="active" :auto-rotate="1.6" :interactive="false" :lat="6" />
        </div>
        <div class="bleed shade-all"></div>
      </template>
      <header class="hd">
        <div v-if="sec" class="kicker">{{ sec.no }} · {{ t(sec) }}</div>
        <h2>{{ t(slide.title) }}</h2>
      </header>

      <!-- 背景①：VR 与遮挡 -->
      <div v-if="slide.id === 'bg-vr'" class="body two-col">
        <div class="col-main stack">
          <div v-for="(p, i) in slide.points" :key="i" class="card point">
            <div class="point-no">{{ i + 1 }}</div>
            <div>
              <h3>{{ t(p.head) }}</h3>
              <p>{{ t(p.body) }}</p>
            </div>
          </div>
        </div>
        <div class="col-side stack">
          <div class="card occl">
            <svg viewBox="0 0 280 210" class="occl-svg">
              <defs>
                <clipPath id="faceA"><ellipse cx="92" cy="110" rx="62" ry="84" /></clipPath>
              </defs>
              <ellipse cx="92" cy="110" rx="62" ry="84" class="face" />
              <rect x="22" y="104" width="140" height="100" clip-path="url(#faceA)" class="seen" />
              <path d="M70 158 Q92 172 114 158" class="mouth" />
              <rect x="24" y="56" width="136" height="50" rx="14" class="visor" />
              <line x1="24" y1="72" x2="6" y2="66" class="strap" /><line x1="160" y1="72" x2="178" y2="66" class="strap" />
              <path d="M236 118 L150 118 M236 128 L148 182" class="ray-dim" />
              <rect x="232" y="108" width="40" height="30" rx="6" class="cam" />
              <circle cx="244" cy="123" r="7" class="lens" />
            </svg>
            <div>
              <h4>{{ t(slide.figure.cam) }}</h4>
              <p>{{ t(slide.figure.camNote) }}</p>
            </div>
          </div>
          <div class="card occl">
            <svg viewBox="0 0 280 210" class="occl-svg">
              <ellipse cx="92" cy="110" rx="62" ry="84" class="face" />
              <path d="M70 158 Q92 172 114 158" class="mouth hot" />
              <path d="M58 70 L80 66 M104 66 L126 70" class="brow hot" />
              <circle cx="70" cy="84" r="7" class="eye hot" /><circle cx="114" cy="84" r="7" class="eye hot" />
              <rect x="24" y="56" width="136" height="50" rx="14" class="visor glass" />
              <circle cx="80" cy="102" r="4" class="incam" /><circle cx="104" cy="102" r="4" class="incam" />
              <path d="M80 102 L70 90 M104 102 L114 90 M80 102 L84 150 M104 102 L100 150" class="ray" />
              <line x1="24" y1="72" x2="6" y2="66" class="strap" /><line x1="160" y1="72" x2="178" y2="66" class="strap" />
              <text x="196" y="88" class="svg-note">{{ lang === 'ja' ? '70 次元' : '70 维' }}</text>
              <text x="196" y="112" class="svg-note dim">≈ 30 Hz</text>
            </svg>
            <div>
              <h4>{{ t(slide.figure.hmd) }}</h4>
              <p>{{ t(slide.figure.hmdNote) }}</p>
            </div>
          </div>
        </div>
      </div>

      <!-- 背景②：Quest Pro blendshape -->
      <div v-else-if="slide.id === 'bg-quest'" class="body">
        <div class="flow">
          <template v-for="(f, i) in slide.flow" :key="i">
            <div class="flow-box">
              <div class="flow-head">{{ t(f) }}</div>
              <div class="flow-sub">{{ t(f.sub) }}</div>
            </div>
            <div v-if="i < slide.flow.length - 1" class="flow-arrow">→</div>
          </template>
        </div>
        <div class="two-col mt">
          <div class="col-main card">
            <h3 class="card-title">{{ t(slide.regionsTitle) }}</h3>
            <div class="bars">
              <div v-for="r in slide.regions" :key="r.ex" class="bar-row">
                <span class="bar-name">{{ t(r) }}</span>
                <span class="bar-track"><i :style="{ width: (r.n / 31) * 100 + '%' }"></i></span>
                <span class="bar-val">{{ r.n }}</span>
                <code class="bar-ex">{{ r.ex }}</code>
              </div>
            </div>
          </div>
          <div class="col-side callout">
            <p>{{ t(slide.takeaway) }}</p>
          </div>
        </div>
      </div>

      <!-- 背景③：相关研究 -->
      <div v-else-if="slide.id === 'related'" class="body">
        <table class="rw">
          <thead>
            <tr><th v-for="c in t(slide.cols)" :key="c">{{ c }}</th></tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in slide.rows" :key="i" :class="{ ours: r.ours }">
              <td class="rw-name"><b>{{ t(r.name) }}</b><small v-if="r.cite">{{ r.cite }}</small></td>
              <td v-for="(c, j) in t(r.cells)" :key="j">{{ c }}</td>
            </tr>
          </tbody>
        </table>
        <div class="callout gap mt">{{ t(slide.gap) }}</div>
      </div>

      <!-- 目的 -->
      <div v-else-if="slide.id === 'aim'" class="body">
        <p class="statement">{{ t(slide.statement) }}</p>
        <div class="grid3 mt">
          <div v-for="q in slide.rqs" :key="q.tag" class="card rq">
            <div class="rq-tag">{{ q.tag }}</div>
            <h3>{{ t(q.head) }}</h3>
            <p>{{ t(q.body) }}</p>
          </div>
        </div>
      </div>

      <!-- 评测原则与假设 -->
      <div v-else-if="slide.id === 'design'" class="body two-col">
        <div class="col-main">
          <h3 class="col-title">{{ t(slide.principleTitle) }}</h3>
          <ul class="checks">
            <li v-for="(p, i) in slide.principles" :key="i">
              <svg viewBox="0 0 24 24" class="ic-check"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              <span>{{ t(p) }}</span>
            </li>
          </ul>
        </div>
        <div class="col-side">
          <h3 class="col-title">{{ t(slide.hypTitle) }}</h3>
          <div class="hyps">
            <div v-for="h in slide.hyps" :key="h.tag" class="hyp" :class="{ key: h.tag === 'H5' }">
              <span class="hyp-tag">{{ h.tag }}</span><span>{{ t(h) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- 应用场景 -->
      <div v-else-if="slide.id === 'apps'" class="body">
        <div class="grid3 apps">
          <div v-for="c in slide.cards" :key="c.icon" class="card app">
            <svg viewBox="0 0 24 24" class="ic"><path :d="ICONS[c.icon]" /></svg>
            <h3>{{ t(c.head) }}</h3>
            <p>{{ t(c.body) }}</p>
          </div>
        </div>
        <div class="premise">{{ t(slide.premise) }}</div>
      </div>

      <!-- 系统架构 -->
      <div v-else-if="slide.id === 'system'" class="body">
        <div class="arch">
          <svg class="arch-links" viewBox="0 0 1440 470">
            <defs>
              <marker id="ah" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M0 0 L10 5 L0 10 z" fill="#6b6e78" />
              </marker>
            </defs>
            <line x1="244" y1="88" x2="296" y2="88" class="lk" marker-end="url(#ah)" />
            <line x1="540" y1="88" x2="592" y2="88" class="lk" marker-end="url(#ah)" />
            <line x1="836" y1="88" x2="888" y2="88" class="lk" marker-start="url(#ah)" marker-end="url(#ah)" />
            <line x1="1132" y1="88" x2="1184" y2="88" class="lk" marker-start="url(#ah)" marker-end="url(#ah)" />
            <line x1="716" y1="176" x2="716" y2="290" class="lk" marker-end="url(#ah)" />
            <text x="1158" y="212" class="lk-label" text-anchor="middle">{{ t(slide.links.conn) }}</text>
            <text x="1158" y="240" class="lk-label dim" text-anchor="middle">{{ t(slide.links.ack) }}</text>
          </svg>
          <div class="node" style="left: 0">
            <div class="node-head">{{ t(slide.nodes.gen.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.gen.body) }}</div>
          </div>
          <div class="node" style="left: 296px">
            <div class="node-head">{{ t(slide.nodes.lib.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.lib.body) }}</div>
          </div>
          <div class="node core" style="left: 592px">
            <div class="node-head">{{ t(slide.nodes.backend.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.backend.body) }}</div>
          </div>
          <div class="node" style="left: 888px">
            <div class="node-head">{{ t(slide.nodes.web.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.web.body) }}</div>
          </div>
          <div class="node hmd" style="left: 1184px">
            <div class="node-head">{{ t(slide.nodes.hmd.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.hmd.body) }}</div>
          </div>
          <div class="node data" style="left: 380px; top: 290px">
            <div class="node-head">{{ t(slide.nodes.data.head) }}</div>
            <div class="node-body">{{ t(slide.nodes.data.body) }}</div>
          </div>
        </div>
        <ul class="dots">
          <li v-for="(b, i) in slide.bullets" :key="i">{{ t(b) }}</li>
        </ul>
      </div>

      <!-- 刺激生成管线 -->
      <div v-else-if="slide.id === 'pipeline'" class="body">
        <div class="steps">
          <template v-for="(s, i) in slide.steps" :key="i">
            <div class="step">
              <div class="step-no">{{ i + 1 }}</div>
              <div class="step-head">{{ t(s) }}</div>
              <div class="step-sub">{{ t(s.sub) }}</div>
            </div>
            <div v-if="i < slide.steps.length - 1" class="step-arrow">›</div>
          </template>
        </div>
        <div class="pipe-media mt">
          <figure class="cands">
            <figcaption>{{ t(slide.candTitle) }}</figcaption>
            <div class="cand-grid">
              <div v-for="n in 4" :key="n" class="cand" :class="{ sel: n - 1 === 2 }">
                <img :src="A(`cand/S01_${n - 1}.jpg`)" alt="" />
                <span v-if="n - 1 === 2" class="sel-badge">✓</span>
              </div>
            </div>
          </figure>
          <figure class="vid">
            <figcaption>{{ t(slide.videoTitle) }}</figcaption>
            <img v-if="preview" :src="A('thumbs/S01.jpg')" alt="" />
            <video v-else :src="A('video/S01.mp4')" :poster="A('thumbs/S01.jpg')" autoplay muted loop playsinline />
          </figure>
        </div>
        <p class="why">{{ t(slide.why) }}</p>
      </div>

      <!-- 刺激库：V-A 平面 -->
      <div v-else-if="slide.id === 'library'" class="body lib">
        <div class="va">
          <div class="va-cross-h"></div>
          <div class="va-cross-v"></div>
          <div v-for="q in QUADS" :key="q.cond" class="quad" :class="q.pos">
            <div class="quad-label"><i :style="{ background: CONDITIONS[q.cond].color }"></i>{{ t(CONDITIONS[q.cond]) }}</div>
            <div class="quad-grid">
              <button v-for="s in byCond(q.cond)" :key="s.id" class="thumb" :style="{ '--c': CONDITIONS[s.cond].color }" @click="openScene(s)">
                <img :src="A(`thumbs/${s.id}.jpg`)" alt="" />
                <span>{{ t(s) }}</span>
              </button>
            </div>
          </div>
          <div class="quad mid">
            <div class="quad-label"><i :style="{ background: CONDITIONS.NEU.color }"></i>{{ t(CONDITIONS.NEU) }}</div>
            <div class="quad-row">
              <button v-for="s in byCond('NEU')" :key="s.id" class="thumb" :style="{ '--c': CONDITIONS.NEU.color }" @click="openScene(s)">
                <img :src="A(`thumbs/${s.id}.jpg`)" alt="" />
                <span>{{ t(s) }}</span>
              </button>
            </div>
          </div>
          <div class="va-axis-x">{{ t(slide.axes.v) }} →</div>
          <div class="va-axis-y">{{ t(slide.axes.a) }} →</div>
        </div>
        <div class="lib-side">
          <div class="hint">{{ ui.clickPano }}</div>
          <div class="extra">
            <button v-for="id in ['S21', 'S22']" :key="id" class="thumb small" @click="openScene(sceneById[id])">
              <img :src="A(`thumbs/${id}.jpg`)" alt="" />
              <span>{{ t(sceneById[id]) }}</span>
            </button>
          </div>
          <p class="muted">{{ t(slide.extra) }}</p>
          <p class="note">{{ t(slide.footnote) }}</p>
        </div>
      </div>

      <!-- DEMO：360° -->
      <div v-else-if="slide.id === 'demo'" class="body demo">
        <div class="demo-view">
          <PanoSphere
            :src="A(`pano/${demoId}.jpg`)"
            :video="A(`video/${demoId}.mp4`)"
            :preview="preview"
            :active="active"
            :auto-rotate="4"
            :fov="82"
          />
          <div class="demo-tag">
            <i :style="{ background: CONDITIONS[sceneById[demoId].cond].color }"></i>
            {{ t(sceneById[demoId]) }} · {{ t(CONDITIONS[sceneById[demoId].cond]) }}
          </div>
          <div class="demo-hint">{{ ui.dragHint }}</div>
        </div>
        <div class="demo-side">
          <button
            v-for="id in DEMO_SCENES"
            :key="id"
            class="chip"
            :class="{ on: id === demoId }"
            @click="demoId = id"
          >
            <img :src="A(`thumbs/${id}.jpg`)" alt="" />
            <span class="chip-text">
              <b>{{ t(sceneById[id]) }}</b>
              <small><i :style="{ background: CONDITIONS[sceneById[id].cond].color }"></i>{{ t(CONDITIONS[sceneById[id].cond]) }}</small>
            </span>
          </button>
          <div class="demo-actions">
            <button class="btn" @click="openScene(sceneById[demoId])">{{ ui.open360 }}</button>
            <a class="btn ghost" :href="consoleHref" target="_blank" rel="noopener">{{ ui.openConsole }} ↗</a>
          </div>
          <p class="demo-note">{{ t(slide.note) }}</p>
        </div>
      </div>

      <!-- 单试次流程 -->
      <div v-else-if="slide.id === 'trial'" class="body">
        <div class="tl">
          <div v-for="p in slide.phases" :key="p.key" class="tl-seg" :class="p.key">
            <img v-if="p.key === 'stim'" :src="A('thumbs/S05.jpg')" alt="" class="tl-bg" />
            <div class="tl-inner">
              <div class="tl-head">{{ t(p) }} <span class="tl-s">{{ p.key === 'rate' ? '~' : '' }}{{ p.s }} s</span></div>
              <div class="tl-sub">{{ t(p.sub) }}</div>
              <div v-if="p.key === 'fix'" class="tl-plus">＋</div>
              <div v-if="p.key === 'rate'" class="sam">
                <i v-for="n in 9" :key="n" :class="{ on: n === 7 }"></i>
              </div>
            </div>
          </div>
        </div>
        <div class="two-col mt">
          <div class="col-main card">
            <h3 class="card-title">{{ t(slide.ratingTitle) }}</h3>
            <ul class="plain">
              <li v-for="r in slide.ratings" :key="r.n"><span class="num">{{ r.n }}</span>{{ t(r) }}</li>
            </ul>
          </div>
          <div class="col-side stack">
            <div v-for="(r, i) in slide.rules" :key="i" class="card rule">{{ t(r) }}</div>
          </div>
        </div>
      </div>

      <!-- 整场流程 -->
      <div v-else-if="slide.id === 'session'" class="body">
        <div class="sflow">
          <template v-for="(f, i) in slide.flow" :key="i">
            <div class="sf" :class="{ main: f.main }">{{ t(f) }}</div>
            <div v-if="i < slide.flow.length - 1" class="sf-arrow">›</div>
          </template>
        </div>
        <div class="grid3 mt">
          <div v-for="(c, i) in slide.cols" :key="i" class="card">
            <h3 class="card-title">{{ t(c.head) }}</h3>
            <ul class="dots small">
              <li v-for="(it, j) in c.items" :key="j">{{ t(it) }}</li>
            </ul>
          </div>
        </div>
      </div>

      <!-- 实测数据 -->
      <div v-else-if="slide.id === 'pilot'" class="body">
        <div v-if="fea" class="pilot">
          <div class="pilot-series">
            <h3 class="card-title">{{ t(slide.seriesTitle) }}</h3>
            <FeaSeries :data="fea" :channels="slide.channels" :emotions="slide.emotions" :lang="lang" />
          </div>
          <div class="pilot-heat">
            <h3 class="card-title">{{ t(slide.heatTitle) }}</h3>
            <FeaHeatmap :data="fea" :channels="slide.channels" :emotions="slide.emotions" :lang="lang" />
            <p class="flag-note">{{ t(slide.pausedNote) }}</p>
          </div>
        </div>
        <div v-else class="loading">…</div>
        <div v-if="fea" class="pilot-foot">
          <div class="stat"><b>{{ fea.frames.toLocaleString() }}</b><span>{{ t(slide.stats.frames) }}</span></div>
          <div class="stat"><b>{{ Math.round(fea.duration_s) }}</b><span>{{ t(slide.stats.seconds) }}</span></div>
          <div class="stat"><b>{{ fea.hz }} Hz</b><span>{{ t(slide.stats.hz) }}（{{ fea.median_dt_ms }} ms）</span></div>
          <div class="stat wide"><b>70</b><span>{{ t(slide.stats.dims) }}</span></div>
          <p class="caveat">{{ t(slide.caveat) }}</p>
        </div>
      </div>

      <!-- 模型与评测 -->
      <div v-else-if="slide.id === 'model'" class="body model">
        <div class="model-left">
          <h3 class="col-title">{{ t(slide.tcn.head) }}</h3>
          <svg viewBox="0 0 620 250" class="tcn">
            <text x="0" y="44" class="tcn-l">d=4</text>
            <text x="0" y="104" class="tcn-l">d=2</text>
            <text x="0" y="164" class="tcn-l">d=1</text>
            <text x="0" y="224" class="tcn-l">x</text>
            <path v-for="(e, i) in TCN.edges" :key="'e' + i" :d="e" class="tcn-edge" />
            <template v-for="(row, r) in TCN.nodes" :key="'r' + r">
              <circle v-for="n in row" :key="r + '-' + n.i" :cx="n.x" :cy="n.y" :r="r === 3 && n.i === 15 ? 9 : 6" :class="['tcn-node', { on: n.on, out: r === 3 && n.i === 15 }]" />
            </template>
            <text x="582" y="18" class="tcn-l acc" text-anchor="middle">ŷ(t)</text>
            <text x="62" y="248" class="tcn-l dim">{{ t(slide.tcn.input) }}</text>
            <text x="590" y="248" class="tcn-l dim" text-anchor="end">{{ t(slide.tcn.time) }}</text>
          </svg>
          <ul class="dots small">
            <li v-for="(it, i) in slide.tcn.items" :key="i">{{ t(it) }}</li>
          </ul>
          <h3 class="col-title mt-s">{{ t(slide.baselines.head) }}</h3>
          <div class="bl">
            <div v-for="(b, i) in slide.baselines.rows" :key="i" class="bl-row"><i class="bl-dot"></i>{{ t(b) }}</div>
          </div>
        </div>
        <div class="model-right">
          <h3 class="col-title">{{ t(slide.early.head) }}</h3>
          <svg viewBox="0 0 780 170" class="early">
            <rect x="20" y="78" width="560" height="40" rx="6" class="ep-stim" />
            <rect x="20" y="78" width="150" height="40" rx="6" class="ep-win" />
            <text x="300" y="104" class="ep-t" text-anchor="middle">{{ t(slide.early.stim) }}</text>
            <path d="M20 66 V58 H170 V66" class="ep-brace" />
            <text x="95" y="48" class="ep-t acc" text-anchor="middle">{{ t(slide.early.window) }}</text>
            <rect x="612" y="72" width="156" height="52" rx="8" class="ep-rate" />
            <text x="690" y="104" class="ep-t" text-anchor="middle">{{ t(slide.early.target) }}</text>
            <path d="M170 98 C 300 10, 560 10, 676 66" class="ep-arrow" marker-end="url(#ah2)" />
            <defs>
              <marker id="ah2" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto">
                <path d="M0 0 L10 5 L0 10 z" fill="#7fb2ff" />
              </marker>
            </defs>
            <text x="20" y="140" class="ep-tick">0</text>
            <text x="170" y="140" class="ep-tick" text-anchor="middle">k</text>
            <text x="580" y="140" class="ep-tick" text-anchor="end">30 s</text>
            <text x="390" y="164" class="ep-cap" text-anchor="middle">{{ t(slide.early.caption) }}</text>
          </svg>
          <h3 class="col-title mt-s">{{ t(slide.tasks.head) }}</h3>
          <table class="tasks">
            <tr v-for="(r, i) in slide.tasks.rows" :key="i">
              <td class="tag-cell"><span class="tag">{{ t(r.t) }}</span></td>
              <td>{{ t(r) }}</td>
              <td class="metric">{{ t(r.m) }}</td>
            </tr>
          </table>
          <div class="callout small mt-s">{{ t(slide.protocol) }}</div>
        </div>
      </div>

      <!-- 进度 -->
      <div v-else-if="slide.id === 'status'" class="body two-col">
        <div class="col-main">
          <h3 class="col-title">{{ t(slide.done.head) }}</h3>
          <ul class="checks">
            <li v-for="(it, i) in slide.done.items" :key="i">
              <svg viewBox="0 0 24 24" class="ic-check"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
              <span>{{ t(it) }}</span>
            </li>
          </ul>
        </div>
        <div class="col-side">
          <h3 class="col-title">{{ t(slide.next.head) }}</h3>
          <ol class="road">
            <li v-for="(s, i) in slide.next.steps" :key="i">
              <span class="road-dot">{{ i + 1 }}</span>
              <div><b>{{ t(s) }}</b><small>{{ t(s.sub) }}</small></div>
            </li>
          </ol>
        </div>
      </div>

      <!-- 总结 -->
      <div v-else-if="slide.id === 'summary'" class="body">
        <div class="grid3 rel">
          <div v-for="(k, i) in slide.takeaways" :key="i" class="card glass">
            <div class="rq-tag">{{ i + 1 }} · {{ t(k.head) }}</div>
            <p>{{ t(k.body) }}</p>
          </div>
        </div>
        <div class="thanks rel">{{ t(slide.thanks) }}</div>
      </div>
    </template>

    <footer v-if="slide.id !== 'title'" class="ft">
      <span>{{ t(meta.title) }}</span>
      <span class="pg">{{ index + 1 }} / {{ total }}</span>
    </footer>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import PanoSphere from './PanoSphere.vue'
import FeaSeries from './FeaSeries.vue'
import FeaHeatmap from './FeaHeatmap.vue'
import {
  ASSET, CONDITIONS, DECK_META, DEMO_SCENES, SCENES, SECTIONS, UI, sceneById, tr,
} from '../../presentation/deck.js'

const props = defineProps({
  slide: { type: Object, required: true },
  lang: { type: String, default: 'zh' },
  index: { type: Number, default: 0 },
  total: { type: Number, default: 1 },
  fea: { type: Object, default: null },
  preview: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
})
const emit = defineEmits(['pano'])

const meta = DECK_META
const A = ASSET
const t = (v) => tr(v, props.lang)
const ui = computed(() => UI[props.lang] || UI.zh)
const sec = computed(() => SECTIONS[props.slide.section])
const consoleHref = computed(() => (props.lang === 'ja' ? '/jp' : '/cn') + '/experiment')

const demoId = ref('S02')

const QUADS = [
  { cond: 'LVHA', pos: 'q-tl' },
  { cond: 'HVHA', pos: 'q-tr' },
  { cond: 'LVLA', pos: 'q-bl' },
  { cond: 'HVLA', pos: 'q-br' },
]
function byCond(c) {
  return SCENES.filter((s) => s.cond === c && !s.role)
}
function openScene(s) {
  if (props.preview || !s) return
  emit('pano', { src: A(`pano/${s.id}.jpg`), caption: `${t(s)} · ${t(CONDITIONS[s.cond])}` })
}

const ICONS = {
  game: 'M6 8h12a4 4 0 0 1 4 4v1.5a3 3 0 0 1-5.3 1.9L15 13.5H9l-1.7 1.9A3 3 0 0 1 2 13.5V12a4 4 0 0 1 4-4z M7.5 10v3 M6 11.5h3 M15.5 11h.01 M17.5 12.5h.01',
  heart: 'M12 20s-7.5-4.6-7.5-10.2A4.2 4.2 0 0 1 12 7.3a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20z M6.5 12h3l1.5-2.5 2 4.5 1.5-2h3',
  school: 'M2 9.5L12 5l10 4.5L12 14z M6 11.5v4.5c0 1.6 2.7 3 6 3s6-1.4 6-3v-4.5 M22 9.5v5.5',
  chart: 'M4 4v16h16 M8 16v-4 M12 16V8 M16 16v-6.5 M19 16v-2',
  avatar: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M2.5 20a6.5 6.5 0 0 1 13 0 M16 4.3a3.5 3.5 0 0 1 0 6.4 M18 14a6.5 6.5 0 0 1 3.5 6',
  shield: 'M12 3l8 3v6c0 4.6-3.4 8.3-8 9-4.6-.7-8-4.4-8-9V6z M8.5 12l2.5 2.5 4.5-5',
}

// 因果 TCN 示意：kernel 3、膨胀 1/2/4，标出最后一个输出依赖的全部节点与连线（感受野 15 步）
const TCN = (() => {
  const N = 16, X0 = 62, STEP = 520 / 15, Y = [224, 164, 104, 44], D = [1, 2, 4]
  const on = Y.map(() => new Set())
  on[3].add(N - 1)
  const edges = []
  for (let l = 3; l >= 1; l--) {
    const d = D[l - 1]
    for (const i of on[l]) {
      for (const j of [i, i - d, i - 2 * d]) {
        if (j < 0) continue
        on[l - 1].add(j)
        edges.push(`M${X0 + i * STEP},${Y[l]} L${X0 + j * STEP},${Y[l - 1]}`)
      }
    }
  }
  const nodes = Y.map((y, l) => Array.from({ length: N }, (_, i) => ({ i, x: X0 + i * STEP, y, on: on[l].has(i) })))
  return { nodes, edges }
})()
</script>

<style scoped>
.slide {
  position: absolute;
  inset: 0;
  padding: 52px 80px 64px;
  display: flex;
  flex-direction: column;
  color: var(--p-text);
  background:
    radial-gradient(1200px 600px at 85% -10%, rgba(57, 135, 229, 0.08), transparent 60%),
    var(--p-bg);
  overflow: hidden;
}
.bleed { position: absolute; inset: 0; }
.rel { position: relative; z-index: 1; }
.shade-left { background: linear-gradient(90deg, rgba(8, 9, 12, 0.92) 0%, rgba(8, 9, 12, 0.7) 45%, rgba(8, 9, 12, 0.05) 80%); pointer-events: none; }
.shade-all { background: linear-gradient(180deg, rgba(10, 11, 14, 0.88), rgba(10, 11, 14, 0.55) 55%, rgba(10, 11, 14, 0.8)); pointer-events: none; }

/* 页眉 */
.hd { margin-bottom: 30px; position: relative; z-index: 1; }
.kicker { color: var(--p-accent); font-size: 20px; font-weight: 600; letter-spacing: 0.06em; margin-bottom: 10px; }
h2 { font-size: 46px; font-weight: 700; line-height: 1.25; letter-spacing: 0.01em; }
h3 { font-size: 27px; font-weight: 650; margin-bottom: 10px; }
h4 { font-size: 21px; font-weight: 650; margin-bottom: 6px; }
p { font-size: 22px; line-height: 1.6; color: var(--p-text-2); }
.body { flex: 1; min-height: 0; position: relative; }
.mt { margin-top: 26px; }
.mt-s { margin-top: 18px; }
.muted { color: var(--p-muted); font-size: 17px; }

.card {
  background: var(--p-surface);
  border: 1px solid var(--p-border);
  border-radius: 14px;
  padding: 26px 30px;
}
.card-title { font-size: 23px; color: var(--p-text); margin-bottom: 16px; }
.col-title { font-size: 23px; color: var(--p-accent); margin-bottom: 16px; font-weight: 650; }
.callout {
  border-left: 4px solid var(--p-accent);
  background: rgba(127, 178, 255, 0.07);
  border-radius: 0 12px 12px 0;
  padding: 24px 30px;
  font-size: 23px;
  line-height: 1.6;
}
.callout p { color: var(--p-text); font-size: 26px; line-height: 1.6; }
.callout.small { font-size: 17px; padding: 14px 20px; }
.two-col { display: grid; grid-template-columns: 1.25fr 1fr; gap: 36px; }
.stack { display: flex; flex-direction: column; gap: 18px; }
.grid3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 22px; }
.tag {
  display: inline-block;
  min-width: 48px;
  padding: 2px 8px;
  margin-right: 12px;
  border-radius: 6px;
  background: rgba(127, 178, 255, 0.12);
  color: var(--p-accent);
  font-weight: 700;
  font-size: 15px;
  text-align: center;
  white-space: nowrap;
}

/* 页脚 */
.ft {
  position: absolute;
  left: 80px; right: 80px; bottom: 22px;
  display: flex; justify-content: space-between;
  font-size: 14px; color: var(--p-faint);
  z-index: 2;
}
.pg { font-variant-numeric: tabular-nums; }

/* 封面 */
.cover { position: relative; z-index: 1; margin-top: auto; margin-bottom: auto; max-width: 900px; }
.cover-kicker { color: var(--p-accent); font-size: 20px; font-weight: 600; letter-spacing: 0.08em; margin-bottom: 22px; }
.cover h1 { font-size: 56px; line-height: 1.28; font-weight: 750; letter-spacing: 0.01em; }
.cover-sub { margin-top: 22px; font-size: 25px; color: #d4d6dc; }
.cover-by { margin-top: 54px; padding-left: 18px; border-left: 3px solid var(--p-accent); }
.who { font-size: 26px; font-weight: 650; }
.aff { font-size: 19px; color: #b8bac2; margin-top: 4px; }
.cover-credit { position: absolute; right: 36px; bottom: 26px; z-index: 1; font-size: 14px; color: rgba(255, 255, 255, 0.6); }

/* 目录 */
.outline { display: grid; grid-template-columns: 1fr 1fr; gap: 18px 60px; margin-top: 10px; max-width: 1200px; }
.ol-item { display: flex; align-items: baseline; gap: 22px; padding: 18px 0; border-bottom: 1px solid var(--p-border); }
.ol-no { color: var(--p-accent); font-size: 30px; font-weight: 700; font-variant-numeric: tabular-nums; width: 48px; }
.ol-name { font-size: 30px; font-weight: 600; }
.outline-strip { display: flex; gap: 12px; margin-top: auto; margin-bottom: 18px; opacity: 0.85; }
.outline-strip img { width: calc((100% - 60px) / 6); aspect-ratio: 2 / 1; object-fit: cover; border-radius: 8px; }

/* 背景① */
.s-bg-vr .two-col { height: 100%; }
.s-bg-vr .stack > .card { flex: 1; }
.point { display: flex; gap: 24px; align-items: center; }
.point h3 { font-size: 28px; }
.point p { font-size: 23px; }
.point-no {
  flex: 0 0 44px; height: 44px; border-radius: 50%;
  display: grid; place-items: center;
  background: rgba(127, 178, 255, 0.12); color: var(--p-accent);
  font-size: 22px; font-weight: 700;
}
.occl { display: flex; align-items: center; gap: 18px; padding: 16px 22px; }
.occl-svg { width: 300px; flex: 0 0 300px; }
.occl h4 { font-size: 24px; }
.occl p { font-size: 20px; }
.face { fill: #1d2027; stroke: #5d606b; stroke-width: 2; }
.seen { fill: rgba(25, 158, 112, 0.28); }
.mouth { fill: none; stroke: #8b8d94; stroke-width: 3; stroke-linecap: round; }
.visor { fill: #2f323c; stroke: #565a66; stroke-width: 2; }
.visor.glass { fill: rgba(47, 50, 60, 0.55); }
.strap { stroke: #565a66; stroke-width: 6; stroke-linecap: round; }
.cam { fill: #2f323c; stroke: #8b8d94; stroke-width: 2; }
.lens { fill: #121317; stroke: #8b8d94; stroke-width: 2; }
.ray-dim { stroke: #6b6e78; stroke-width: 1.5; stroke-dasharray: 4 4; fill: none; }
.ray { stroke: var(--p-accent); stroke-width: 1.5; stroke-dasharray: 3 3; fill: none; }
.hot { stroke: var(--p-accent) !important; }
.brow { stroke-width: 3; stroke-linecap: round; fill: none; }
.eye { fill: none; stroke-width: 2.5; }
.incam { fill: var(--p-accent); }
.svg-note { fill: var(--p-text); font-size: 18px; font-weight: 600; }
.svg-note.dim { fill: var(--p-muted); font-size: 16px; font-weight: 500; }

/* 背景② */
.flow { display: flex; align-items: stretch; gap: 10px; }
.flow-box { flex: 1; background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 14px; padding: 26px 26px; }
.flow-head { font-size: 26px; font-weight: 650; }
.flow-sub { font-size: 19px; color: var(--p-muted); margin-top: 6px; }
.flow-arrow { align-self: center; color: var(--p-accent); font-size: 28px; }
.bars { display: flex; flex-direction: column; gap: 16px; }
.bar-row { display: grid; grid-template-columns: 120px 1fr 48px 210px; align-items: center; gap: 14px; font-size: 21px; }
.bar-name { text-align: right; color: var(--p-text-2); }
.bar-track { height: 20px; }
.bar-track i { display: block; height: 100%; background: #3987e5; border-radius: 0 4px 4px 0; }
.bar-val { font-weight: 700; font-variant-numeric: tabular-nums; }
.bar-ex { font-size: 16px; color: var(--p-muted); font-family: Consolas, monospace; }
.col-side.callout { align-self: stretch; display: flex; align-items: center; }

/* 相关研究 */
.rw { width: 100%; border-collapse: collapse; font-size: 21px; }
.rw th { text-align: left; color: var(--p-muted); font-weight: 600; font-size: 18px; padding: 12px 16px; border-bottom: 1px solid var(--p-border); }
.rw td { padding: 18px 16px; border-bottom: 1px solid #1f2128; vertical-align: top; line-height: 1.45; color: var(--p-text-2); }
.rw-name b { display: block; color: var(--p-text); }
.rw-name small { color: var(--p-muted); font-size: 15px; }
.rw tr.ours td { background: rgba(127, 178, 255, 0.08); color: var(--p-text); }
.rw tr.ours td:first-child { box-shadow: inset 4px 0 0 var(--p-accent); }
.callout.gap { font-weight: 600; }

/* 目的 */
.statement {
  font-size: 30px; line-height: 1.7; color: var(--p-text);
  border-left: 4px solid var(--p-accent); padding: 8px 0 8px 30px; max-width: 1420px;
}
.rq-tag { color: var(--p-accent); font-weight: 700; font-size: 20px; margin-bottom: 8px; letter-spacing: 0.04em; }
.s-aim .grid3 { margin-top: 40px; }
.rq { min-height: 300px; }
.rq h3 { font-size: 30px; }
.rq p { font-size: 22px; line-height: 1.65; }

/* 原则与假设 */
.checks { list-style: none; display: flex; flex-direction: column; gap: 26px; }
.checks li { display: flex; gap: 16px; font-size: 24px; line-height: 1.55; color: var(--p-text-2); }
.ic-check { flex: 0 0 28px; width: 28px; height: 28px; margin-top: 2px; fill: none; stroke: #199e70; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
.hyps { display: flex; flex-direction: column; gap: 14px; }
.hyp { display: flex; align-items: center; background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 12px; padding: 20px 22px; font-size: 22px; }
.hyp.key { border-color: rgba(127, 178, 255, 0.55); }
.hyp-tag { color: var(--p-accent); font-weight: 750; width: 56px; flex: 0 0 56px; }

/* 应用 */
.apps .app { padding: 28px 30px; min-height: 268px; }
.ic { width: 48px; height: 48px; fill: none; stroke: var(--p-accent); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; margin-bottom: 10px; }
.app h3 { font-size: 26px; }
.app p { font-size: 20px; line-height: 1.6; }
.premise { margin-top: 26px; font-size: 23px; color: var(--p-text); text-align: center; padding: 14px; border: 1px dashed #3a3d47; border-radius: 12px; }

/* 系统 */
.arch { position: relative; width: 1440px; height: 470px; }
.arch-links { position: absolute; inset: 0; width: 100%; height: 100%; }
.lk { stroke: #6b6e78; stroke-width: 2; }
.lk-label { fill: var(--p-text-2); font-size: 18px; }
.lk-label.dim { fill: var(--p-muted); font-size: 17px; }
.node {
  position: absolute; top: 0; width: 244px; height: 176px;
  background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 14px;
  padding: 18px 18px; display: flex; flex-direction: column; gap: 8px;
}
.node.core { border-color: rgba(127, 178, 255, 0.6); box-shadow: 0 0 0 1px rgba(127, 178, 255, 0.15) inset; }
.node.hmd { border-color: rgba(25, 158, 112, 0.55); }
.node.data { width: 680px; height: auto; background: #12141a; border-style: dashed; }
.node-head { font-size: 23px; font-weight: 700; }
.node-body { font-size: 18px; color: var(--p-text-2); line-height: 1.55; white-space: pre-line; }
.mono { font-family: Consolas, 'Cascadia Mono', monospace; }
.node.data .node-head { font-size: 20px; color: var(--p-accent); }
.node.data .node-body { font-size: 18px; }
.dots { padding-left: 24px; display: flex; flex-direction: column; gap: 10px; }
.dots li { font-size: 22px; line-height: 1.55; color: var(--p-text-2); }
.dots li::marker { color: var(--p-accent); }
.dots.small li { font-size: 20px; }

/* 管线 */
.steps { display: flex; align-items: stretch; gap: 4px; }
.step { flex: 1; background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 12px; padding: 14px 14px; }
.step-no { color: var(--p-accent); font-weight: 700; font-size: 15px; }
.step-head { font-size: 18px; font-weight: 650; margin: 4px 0; line-height: 1.35; }
.step-sub { font-size: 14px; color: var(--p-muted); line-height: 1.4; }
.step-arrow { align-self: center; color: var(--p-faint); font-size: 26px; }
.pipe-media { display: grid; grid-template-columns: 600px 1fr; gap: 30px; }
figure { margin: 0; }
figcaption { font-size: 16px; color: var(--p-muted); margin-bottom: 10px; }
.cand-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.cand { position: relative; border-radius: 8px; overflow: hidden; outline: 2px solid transparent; opacity: 0.55; }
.cand.sel { outline: 3px solid var(--p-accent); opacity: 1; }
.cand img { display: block; width: 100%; aspect-ratio: 2 / 1; object-fit: cover; }
.sel-badge { position: absolute; top: 6px; right: 8px; background: var(--p-accent); color: #0b0c0f; font-weight: 800; border-radius: 50%; width: 26px; height: 26px; display: grid; place-items: center; font-size: 16px; }
.vid video, .vid img { display: block; width: 100%; aspect-ratio: 2 / 1; object-fit: cover; border-radius: 10px; background: #000; }
.why { margin-top: 18px; font-size: 18px; }

/* 刺激库 */
.lib { display: grid; grid-template-columns: 960px 1fr; gap: 40px; margin-left: 30px; }
.va { position: relative; height: 670px; }
.va-cross-h { position: absolute; left: 0; right: 0; top: 318px; border-top: 1px dashed #30333c; }
.va-cross-v { position: absolute; top: 0; bottom: 34px; left: 480px; border-left: 1px dashed #30333c; }
.quad { position: absolute; width: 456px; }
.quad.q-tl { left: 0; top: 0; } .quad.q-tr { right: 0; top: 0; }
.quad.q-bl { left: 0; top: 384px; } .quad.q-br { right: 0; top: 384px; }
.quad.mid { left: 50%; top: 262px; transform: translateX(-50%); width: auto; background: var(--p-bg); padding: 0 14px; z-index: 1; }
.quad-label { display: flex; align-items: center; gap: 8px; font-size: 16px; font-weight: 650; margin-bottom: 8px; color: var(--p-text); }
.quad-label i, .chip-text i, .demo-tag i { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
.quad-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.quad-row { display: flex; gap: 8px; }
.quad-row .thumb { width: 168px; }
.thumb {
  position: relative; padding: 0; border: none; background: none; cursor: pointer;
  border-radius: 8px; overflow: hidden; display: block; text-align: left;
  box-shadow: inset 0 -3px 0 var(--c, #555);
  font-family: inherit;
}
.thumb img { display: block; width: 100%; aspect-ratio: 2 / 1; object-fit: cover; transition: transform 0.25s; }
.thumb:hover img { transform: scale(1.05); }
.thumb span {
  position: absolute; left: 0; right: 0; bottom: 0; padding: 14px 8px 6px;
  font-size: 15px; color: #fff; background: linear-gradient(transparent, rgba(0, 0, 0, 0.75));
  border-bottom: 3px solid var(--c, #555);
}
.va-axis-x { position: absolute; left: 0; right: 0; bottom: -4px; text-align: center; font-size: 17px; color: var(--p-muted); }
.va-axis-y { position: absolute; left: -22px; top: 318px; transform: translate(-50%, -50%) rotate(-90deg); font-size: 17px; color: var(--p-muted); white-space: nowrap; }
.lib-side { display: flex; flex-direction: column; gap: 16px; }
.lib-side .muted { font-size: 18px; line-height: 1.55; }
.lib-side .hint { color: var(--p-accent); font-size: 19px; }
.extra { display: flex; flex-direction: column; gap: 10px; }
.thumb.small span { font-size: 14px; }
.note { font-size: 19px; color: var(--p-text-2); border-left: 3px solid #3a3d47; padding-left: 14px; }

/* DEMO */
.demo { display: grid; grid-template-columns: 1040px 1fr; gap: 26px; }
.demo-view { position: relative; height: 585px; border-radius: 14px; overflow: hidden; border: 1px solid var(--p-border); }
.demo-tag { position: absolute; left: 16px; top: 14px; display: flex; align-items: center; gap: 8px; padding: 6px 12px; border-radius: 8px; background: rgba(0, 0, 0, 0.6); font-size: 16px; pointer-events: none; }
.demo-hint { position: absolute; right: 16px; bottom: 12px; padding: 4px 10px; border-radius: 6px; background: rgba(0, 0, 0, 0.55); font-size: 14px; color: #ccc; pointer-events: none; }
.demo-side { display: flex; flex-direction: column; gap: 9px; }
.chip {
  display: flex; align-items: center; gap: 12px; padding: 6px; border-radius: 10px;
  background: var(--p-surface); border: 1px solid var(--p-border); color: var(--p-text);
  cursor: pointer; font-family: inherit; text-align: left;
}
.chip.on { border-color: var(--p-accent); background: rgba(127, 178, 255, 0.1); }
.chip img { width: 116px; aspect-ratio: 2 / 1; object-fit: cover; border-radius: 6px; }
.chip-text { display: flex; flex-direction: column; gap: 4px; }
.chip-text b { font-size: 17px; font-weight: 600; }
.chip-text small { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--p-muted); }
.demo-actions { display: flex; gap: 10px; margin-top: 6px; }
.btn {
  flex: 1; padding: 11px 12px; border-radius: 10px; border: 1px solid var(--p-accent);
  background: rgba(127, 178, 255, 0.14); color: var(--p-text); font-size: 15px; font-family: inherit;
  cursor: pointer; text-align: center; text-decoration: none;
}
.btn.ghost { background: transparent; border-color: #3a3d47; }
.demo-note { font-size: 15px; line-height: 1.55; margin-top: 4px; color: var(--p-muted); }

/* 单试次 */
.tl { display: grid; grid-template-columns: 220px 640px 340px 1fr; gap: 6px; height: 270px; }
.tl-seg { position: relative; border-radius: 12px; overflow: hidden; background: var(--p-surface); border: 1px solid var(--p-border); }
.tl-seg.fix { background: #3a3c42; }
.tl-seg.stim { border-color: rgba(127, 178, 255, 0.6); }
.tl-seg.rate { background: #1a2130; }
.tl-bg { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; opacity: 0.55; }
.tl-inner { position: relative; padding: 18px 20px; height: 100%; display: flex; flex-direction: column; }
.tl-head { font-size: 28px; font-weight: 700; }
.tl-s { font-size: 18px; font-weight: 600; color: var(--p-accent); margin-left: 6px; }
.tl-sub { font-size: 18px; color: #d0d2d8; margin-top: 6px; line-height: 1.45; text-shadow: 0 1px 3px rgba(0, 0, 0, 0.6); }
.tl-plus { margin-top: auto; align-self: center; font-size: 54px; color: #e8e8ea; line-height: 1; margin-bottom: 14px; }
.sam { margin-top: auto; display: flex; gap: 8px; margin-bottom: 18px; }
.sam i { width: 22px; height: 22px; border-radius: 50%; border: 2px solid #5d606b; }
.sam i.on { background: var(--p-accent); border-color: var(--p-accent); }
.plain { list-style: none; display: flex; flex-direction: column; gap: 16px; }
.plain li { font-size: 23px; color: var(--p-text-2); }
.num { color: var(--p-accent); font-weight: 700; margin-right: 10px; }
.rule { font-size: 22px; line-height: 1.6; color: var(--p-text-2); flex: 1; display: flex; align-items: center; }

/* 整场 */
.sflow { display: flex; align-items: stretch; gap: 4px; }
.sf {
  flex: 1; display: grid; place-items: center; text-align: center; padding: 16px 8px; min-height: 110px;
  background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 12px;
  font-size: 19px; font-weight: 600; line-height: 1.35;
}
.sf.main { background: rgba(127, 178, 255, 0.13); border-color: rgba(127, 178, 255, 0.6); flex: 1.3; }
.sf-arrow { align-self: center; color: var(--p-faint); font-size: 24px; }
.s-session .grid3 { margin-top: 36px; }
.s-session .card { min-height: 330px; }
.s-session .dots { gap: 16px; }

/* 实测数据 */
.pilot { display: grid; grid-template-columns: 880px 1fr; gap: 40px; }
.pilot-heat .flag-note { font-size: 14px; color: #e8b04a; margin-top: 8px; line-height: 1.5; }
.pilot-foot { display: grid; grid-template-columns: repeat(3, 170px) 270px 1fr; gap: 16px; margin-top: 8px; align-items: center; }
.stat { display: flex; flex-direction: column; border-left: 3px solid var(--p-border); padding-left: 14px; }
.stat b { font-size: 28px; font-weight: 700; font-variant-numeric: tabular-nums; }
.stat span { font-size: 14px; color: var(--p-muted); }
.caveat { font-size: 15px; line-height: 1.55; color: var(--p-text-2); }
.loading { color: var(--p-muted); font-size: 30px; }

/* 模型 */
.model { display: grid; grid-template-columns: 640px 1fr; gap: 50px; }
.tcn { width: 100%; }
.tcn-l { fill: var(--p-muted); font-size: 15px; }
.tcn-l.acc { fill: var(--p-accent); font-weight: 700; font-size: 17px; }
.tcn-l.dim { font-size: 14px; }
.tcn-edge { stroke: rgba(127, 178, 255, 0.55); stroke-width: 1.4; fill: none; }
.tcn-node { fill: #2a2d36; stroke: var(--p-bg); stroke-width: 2; }
.tcn-node.on { fill: #3987e5; }
.tcn-node.out { fill: var(--p-accent); }
.bl { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 16px; }
.bl-row { font-size: 17px; line-height: 1.35; color: var(--p-text-2); display: flex; align-items: center; }
.bl-dot { flex: none; width: 7px; height: 7px; margin-right: 12px; border-radius: 50%; background: var(--p-accent); }
.early { width: 100%; }
.ep-stim { fill: #222631; stroke: #3a3d47; }
.ep-win { fill: rgba(127, 178, 255, 0.35); }
.ep-t { fill: var(--p-text); font-size: 17px; font-weight: 600; }
.ep-t.acc { fill: var(--p-accent); }
.ep-brace { stroke: var(--p-accent); stroke-width: 2; fill: none; }
.ep-rate { fill: #1d2a22; stroke: #199e70; stroke-width: 1.5; }
.ep-arrow { stroke: var(--p-accent); stroke-width: 2; fill: none; stroke-dasharray: 6 5; }
.ep-tick { fill: var(--p-muted); font-size: 14px; }
.ep-cap { fill: var(--p-text-2); font-size: 16px; }
.tasks { width: 100%; border-collapse: collapse; font-size: 17px; }
.tasks td { padding: 9px 8px; border-bottom: 1px solid #1f2128; color: var(--p-text-2); }
.tag-cell { width: 96px; white-space: nowrap; }
.metric { color: var(--p-muted); font-size: 15px; text-align: right; white-space: nowrap; }

/* 进度 */
.road { list-style: none; display: flex; flex-direction: column; gap: 4px; position: relative; }
.road li { display: flex; gap: 18px; align-items: flex-start; padding: 12px 0; position: relative; }
.road li:not(:last-child)::after { content: ''; position: absolute; left: 19px; top: 54px; bottom: -10px; border-left: 2px solid #30333c; }
.road-dot { flex: 0 0 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; border: 2px solid var(--p-accent); color: var(--p-accent); font-weight: 700; font-size: 16px; }
.road b { display: block; font-size: 24px; }
.road small { font-size: 17px; color: var(--p-muted); }

/* 总结 */
.s-summary .hd { z-index: 1; }
.card.glass { background: rgba(18, 19, 24, 0.72); backdrop-filter: blur(6px); }
.card.glass p { color: var(--p-text); font-size: 21px; }
.thanks { margin-top: 70px; text-align: center; font-size: 46px; font-weight: 700; letter-spacing: 0.04em; }

/* 预览（总览 / 下一页）里去掉悬停效果 */
.preview .thumb, .preview .chip, .preview .btn { pointer-events: none; }
</style>
