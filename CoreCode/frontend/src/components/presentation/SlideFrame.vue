<template>
  <div ref="box" class="frame">
    <div class="stage" :style="stageStyle">
      <Transition :name="animate ? 'slide-fade' : ''" mode="out-in">
        <component
          :is="deck === 'demo2' ? Demo2Slide : PresentationSlide"
          :key="index"
          :slide="slide"
          :lang="lang"
          :index="index"
          :total="total"
          v-bind="deck === 'demo2' ? { data } : { fea }"
          :preview="preview"
          :active="active"
          @pano="$emit('pano', $event)"
        />
      </Transition>
    </div>
  </div>
</template>

<script setup>
// 把 1600×900 的逻辑幻灯片等比缩放进容器（类似 PPT 的固定画布），并把缩放比 provide 给 360° 画布换算像素密度。
// deck：'intro'（研究紹介，PresentationSlide）| 'demo2'（第 2 回デモ発表，Demo2Slide）。
import { computed, onBeforeUnmount, onMounted, provide, ref } from 'vue'
import PresentationSlide from './PresentationSlide.vue'
import Demo2Slide from './Demo2Slide.vue'

defineProps({
  slide: { type: Object, required: true },
  lang: { type: String, default: 'zh' },
  index: { type: Number, default: 0 },
  total: { type: Number, default: 1 },
  fea: { type: Object, default: null },
  data: { type: Object, default: null },
  deck: { type: String, default: 'intro' },
  preview: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
  animate: { type: Boolean, default: false },
})
defineEmits(['pano'])

const W = 1600
const H = 900
const box = ref(null)
const scale = ref(1)
const offset = ref({ x: 0, y: 0 })
provide('stageScale', scale)

let ro
function fit() {
  const el = box.value
  if (!el) return
  const w = el.clientWidth
  const h = el.clientHeight
  const s = Math.min(w / W, h / H) || 1
  scale.value = s
  offset.value = { x: (w - W * s) / 2, y: (h - H * s) / 2 }
}
onMounted(() => {
  fit()
  ro = new ResizeObserver(fit)
  ro.observe(box.value)
})
onBeforeUnmount(() => ro?.disconnect())

const stageStyle = computed(() => ({
  width: `${W}px`,
  height: `${H}px`,
  transform: `translate(${offset.value.x}px, ${offset.value.y}px) scale(${scale.value})`,
}))
</script>

<style scoped>
.frame { position: relative; width: 100%; height: 100%; overflow: hidden; }
.stage { position: absolute; left: 0; top: 0; transform-origin: 0 0; overflow: hidden; }
.slide-fade-enter-active, .slide-fade-leave-active { transition: opacity 0.22s ease, transform 0.22s ease; }
.slide-fade-enter-from { opacity: 0; transform: translateX(18px); }
.slide-fade-leave-to { opacity: 0; transform: translateX(-18px); }
</style>
