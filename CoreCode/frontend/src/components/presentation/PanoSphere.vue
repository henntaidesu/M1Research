<template>
  <div
    ref="wrap"
    class="pano-sphere"
    :class="{ interactive, dragging }"
    @pointerdown="onDown"
    @wheel="onWheel"
  >
    <!-- 预览（演讲者视图的下一页、总览）不建 WebGL，直接放平面全景 -->
    <img v-if="preview" :src="poster || src" class="flat" alt="" />
    <canvas v-else ref="canvas" />
  </div>
</template>

<script setup>
// 幻灯片内嵌的 360° 球面：等距柱状图片或循环视频贴到球内壁，自动缓慢旋转，可拖动环视、滚轮缩放。
// 与 PanoramaViewer.vue（全屏查看 + WebXR）不同，这里是页面内的一块画布，跟随幻灯片缩放。
import { inject, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import * as THREE from 'three'

const props = defineProps({
  src: { type: String, default: '' }, // 全景图（也作视频加载前的占位）
  video: { type: String, default: '' }, // 循环视频（可选）
  poster: { type: String, default: '' },
  autoRotate: { type: Number, default: 3 }, // 度/秒
  fov: { type: Number, default: 80 },
  lon: { type: Number, default: 0 },
  lat: { type: Number, default: 0 },
  interactive: { type: Boolean, default: true },
  preview: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
})

const stageScale = inject('stageScale', ref(1))
const wrap = ref(null)
const canvas = ref(null)
const dragging = ref(false)

let renderer, scene, camera, mesh, imgTex, vidTex, videoEl, raf, ro
let lon = props.lon, lat = props.lat, fov = props.fov
let down = null
let idleUntil = 0
let last = 0

function prepTexture(tex) {
  tex.colorSpace = THREE.SRGBColorSpace
  tex.wrapS = THREE.RepeatWrapping
  tex.wrapT = THREE.ClampToEdgeWrapping
  tex.minFilter = THREE.LinearFilter
  tex.generateMipmaps = false
  return tex
}

function size() {
  if (!renderer || !wrap.value) return
  const w = wrap.value.clientWidth || 1
  const h = wrap.value.clientHeight || 1
  const dpr = Math.min((window.devicePixelRatio || 1) * (stageScale.value || 1), 2.5)
  renderer.setPixelRatio(dpr)
  renderer.setSize(w, h, false)
  camera.aspect = w / h
  camera.updateProjectionMatrix()
}

function loadImage() {
  if (!props.src) return
  new THREE.TextureLoader().load(props.src, (tex) => {
    if (!mesh) { tex.dispose(); return }
    imgTex?.dispose()
    imgTex = prepTexture(tex)
    if (!vidTex) { mesh.material.map = imgTex; mesh.material.needsUpdate = true }
  })
}

function loadVideo() {
  dropVideo()
  if (!props.video) return
  videoEl = document.createElement('video')
  Object.assign(videoEl, { muted: true, loop: true, playsInline: true, autoplay: true, preload: 'auto' })
  videoEl.crossOrigin = 'anonymous'
  videoEl.src = props.video
  videoEl.addEventListener('playing', () => {
    if (!mesh || vidTex) return
    vidTex = prepTexture(new THREE.VideoTexture(videoEl))
    mesh.material.map = vidTex
    mesh.material.needsUpdate = true
  }, { once: true })
  if (props.active) videoEl.play().catch(() => {})
}

function dropVideo() {
  if (vidTex) { vidTex.dispose(); vidTex = null }
  if (videoEl) { videoEl.pause(); videoEl.removeAttribute('src'); videoEl.load(); videoEl = null }
  if (mesh && imgTex) { mesh.material.map = imgTex; mesh.material.needsUpdate = true }
}

function frame(now) {
  raf = requestAnimationFrame(frame)
  const dt = last ? Math.min((now - last) / 1000, 0.1) : 0
  last = now
  if (!props.active) return
  if (!dragging.value && now > idleUntil) lon += props.autoRotate * dt
  const phi = THREE.MathUtils.degToRad(90 - lat)
  const theta = THREE.MathUtils.degToRad(lon)
  camera.lookAt(
    500 * Math.sin(phi) * Math.cos(theta),
    500 * Math.cos(phi),
    500 * Math.sin(phi) * Math.sin(theta),
  )
  renderer.render(scene, camera)
}

function onDown(e) {
  if (!props.interactive || props.preview) return
  e.preventDefault()
  dragging.value = true
  down = { x: e.clientX, y: e.clientY, lon, lat }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp, { once: true })
}
function onMove(e) {
  if (!down) return
  // 屏幕位移换算回幻灯片坐标，缩放后手感一致
  const k = 0.12 / (stageScale.value || 1)
  lon = down.lon - (e.clientX - down.x) * k
  lat = Math.max(-80, Math.min(80, down.lat + (e.clientY - down.y) * k))
}
function onUp() {
  dragging.value = false
  down = null
  idleUntil = performance.now() + 4000
  window.removeEventListener('pointermove', onMove)
}
function onWheel(e) {
  if (!props.interactive || props.preview || !camera) return
  e.preventDefault()
  fov = Math.max(35, Math.min(100, fov + e.deltaY * 0.04))
  camera.fov = fov
  camera.updateProjectionMatrix()
  idleUntil = performance.now() + 4000
}

onMounted(() => {
  if (props.preview) return
  renderer = new THREE.WebGLRenderer({ canvas: canvas.value, antialias: true })
  scene = new THREE.Scene()
  camera = new THREE.PerspectiveCamera(fov, 16 / 9, 1, 1100)
  const geo = new THREE.SphereGeometry(500, 64, 40)
  geo.scale(-1, 1, 1)
  mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: 0xffffff }))
  scene.add(mesh)
  size()
  ro = new ResizeObserver(size)
  ro.observe(wrap.value)
  loadImage()
  loadVideo()
  raf = requestAnimationFrame(frame)
})

onBeforeUnmount(() => {
  cancelAnimationFrame(raf)
  ro?.disconnect()
  window.removeEventListener('pointermove', onMove)
  dropVideo()
  imgTex?.dispose()
  if (mesh) { mesh.geometry.dispose(); mesh.material.dispose(); mesh = null }
  renderer?.dispose()
  renderer?.forceContextLoss?.()
})

watch(() => props.src, () => { if (!props.preview) loadImage() })
watch(() => props.video, () => { if (!props.preview) loadVideo() })
watch(() => props.active, (a) => {
  if (!videoEl) return
  if (a) videoEl.play().catch(() => {})
  else videoEl.pause()
})
watch(stageScale, size)
</script>

<style scoped>
.pano-sphere {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: #050506;
  touch-action: none;
}
.pano-sphere.interactive { cursor: grab; }
.pano-sphere.dragging { cursor: grabbing; }
canvas, .flat {
  display: block;
  width: 100%;
  height: 100%;
}
.flat { object-fit: cover; }
</style>
