<template>
  <Teleport to="body">
    <div
      v-if="active"
      class="live-float"
      :class="{ 'is-minimized': minimized, 'is-picking': picking }"
      :style="boxStyle"
      @pointerdown.stop
    >
      <div v-if="minimized" class="lf-bar" @click="restore">
        <span class="lf-bar-title">实时画面<span v-if="picking">（拾取中）</span></span>
        <span class="lf-bar-expand">展开</span>
      </div>
      <template v-else>
        <div class="lf-head" @pointerdown="startDrag">
          <span class="lf-title">实时画面<span v-if="picking">（拾取中，点击画面选元素）</span></span>
          <span class="lf-actions">
            <button type="button" class="lf-min" title="最小化" :disabled="picking" @click.stop="minimize">—</button>
            <button
              type="button"
              class="lf-close"
              title="关闭悬浮窗（回到面板内嵌小图）"
              :disabled="picking"
              @click.stop="emit('close')"
            >×</button>
          </span>
        </div>
        <div class="lf-body">
          <img
            v-if="shot"
            :src="shot"
            class="lf-img"
            :class="{ 'is-picking': picking }"
            alt="debug 实时画面"
            @click="handlePick"
          />
          <div v-else class="lf-empty">实时画面加载中…</div>
        </div>
        <div v-if="!picking" class="lf-resize" title="拖拽调整大小" @pointerdown.stop="startResize" />
      </template>
    </div>
  </Teleport>
</template>

<script setup>
// #125：debug 实时画面悬浮浮窗——可拖拽/缩放大窗，拾取态窗内点选。
// 纯展示容器：截图与 pick-at 坐标换算沿用会话页既有数据流（headless 截图回传）。
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

const props = defineProps({
  active: { type: Boolean, default: false },
  shot: { type: String, default: '' },
  picking: { type: Boolean, default: false },
})
const emit = defineEmits(['pick-at', 'close'])

const STORAGE_KEY = 'ui-auto.liveFloat'
const MIN_W = 320
const MIN_H = 200
const BAR_W = 220
const BAR_H = 36

const state = reactive({ x: 16, y: 0, w: 480, h: 320 })
const minimized = ref(false)
let restoreBox = null

const maxW = () => Math.max(MIN_W, Math.round((window.innerWidth || 1280) * 0.6))
const maxH = () => Math.max(MIN_H, Math.round((window.innerHeight || 720) * 0.7))

const clampBox = () => {
  if (typeof window === 'undefined') return
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 720
  const w = Math.min(Math.max(state.w, MIN_W), maxW())
  const h = Math.min(Math.max(state.h, MIN_H), maxH())
  state.w = w
  state.h = h
  state.x = Math.min(Math.max(state.x, 0), Math.max(0, vw - (minimized.value ? BAR_W : w)))
  state.y = Math.min(Math.max(state.y, 0), Math.max(0, vh - (minimized.value ? BAR_H : h)))
}

const boxStyle = computed(() => (minimized.value
  ? { left: `${state.x}px`, top: `${state.y}px`, width: `${BAR_W}px`, height: `${BAR_H}px` }
  : {
      left: `${state.x}px`,
      top: `${state.y}px`,
      width: `${state.w}px`,
      height: `${state.h}px`,
    }))

const persist = () => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      x: state.x, y: state.y, w: state.w, h: state.h, minimized: minimized.value,
    }))
  } catch (e) {
    // localStorage 不可用（隐私模式）时仅内存生效
  }
}

const load = () => {
  if (typeof window === 'undefined') return
  let saved = null
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null')
  } catch (e) {
    saved = null
  }
  if (saved && Number.isFinite(saved.w) && Number.isFinite(saved.h)) {
    state.x = Number(saved.x) || 0
    state.y = Number(saved.y) || 0
    state.w = Number(saved.w)
    state.h = Number(saved.h)
    minimized.value = Boolean(saved.minimized)
  } else {
    state.x = 16
    state.w = 480
    state.h = 320
    state.y = Math.max(16, (window.innerHeight || 720) - state.h - 16)
  }
  clampBox()
}

const minimize = () => {
  if (minimized.value) return
  restoreBox = { x: state.x, y: state.y, w: state.w, h: state.h }
  minimized.value = true
  clampBox()
  persist()
}

const restore = () => {
  if (!minimized.value) return
  minimized.value = false
  if (restoreBox) {
    state.x = restoreBox.x
    state.y = restoreBox.y
    state.w = restoreBox.w
    state.h = restoreBox.h
  }
  clampBox()
  persist()
}

let drag = null
const startDrag = (e) => {
  if (e.button !== undefined && e.button !== 0) return
  drag = { mode: 'move', sx: e.clientX, sy: e.clientY, ox: state.x, oy: state.y }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', endDrag)
  e.preventDefault?.()
}

let resize = null
const startResize = (e) => {
  if (e.button !== undefined && e.button !== 0) return
  resize = { sx: e.clientX, sy: e.clientY, ow: state.w, oh: state.h }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', endDrag)
  e.preventDefault?.()
}

const onMove = (e) => {
  if (drag) {
    state.x = drag.ox + (e.clientX - drag.sx)
    state.y = drag.oy + (e.clientY - drag.sy)
    clampBox()
  } else if (resize) {
    state.w = resize.ow + (e.clientX - resize.sx)
    state.h = resize.oh + (e.clientY - resize.sy)
    clampBox()
  }
}

const endDrag = () => {
  if (drag || resize) persist()
  drag = null
  resize = null
  window.removeEventListener('pointermove', onMove)
  window.removeEventListener('pointerup', endDrag)
}

const handlePick = (e) => {
  if (!props.picking) return
  const img = e.currentTarget
  const rect = img.getBoundingClientRect()
  if (!rect.width || !rect.height || !img.naturalWidth || !img.naturalHeight) return
  // object-fit: contain 下元素框撑满画面区、内容按比例居中并留黑边，
  // 直接按 rect 换算会让留白侧整体偏移（竖长窗口可偏出数百像素），故先还原内容区
  const scale = Math.min(rect.width / img.naturalWidth, rect.height / img.naturalHeight)
  const offsetX = rect.left + (rect.width - img.naturalWidth * scale) / 2
  const offsetY = rect.top + (rect.height - img.naturalHeight * scale) / 2
  const x = Math.round((e.clientX - offsetX) / scale)
  const y = Math.round((e.clientY - offsetY) / scale)
  // 点在黑边上不算命中画面，回落给普通点击（不产生越界坐标）
  if (x < 0 || y < 0 || x >= img.naturalWidth || y >= img.naturalHeight) return
  emit('pick-at', { x, y })
}

const onWindowResize = () => {
  clampBox()
  persist()
}

// 拾取中强制展开并置前：小条态点不到画面，关闭按钮同时禁用
watch(() => props.picking, (val) => {
  if (val) restore()
})

onMounted(() => {
  load()
  window.addEventListener('resize', onWindowResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onWindowResize)
  window.removeEventListener('pointermove', onMove)
  window.removeEventListener('pointerup', endDrag)
})
</script>

<style scoped>
.live-float {
  position: fixed;
  z-index: 3000;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-radius: 12px;
  background: var(--ui-surface);
  box-shadow: var(--ui-overlay-shadow);
  border: 1px solid color-mix(in srgb, var(--ui-primary) 35%, transparent);
  resize: none;
  user-select: none;
}

.live-float.is-picking {
  border-color: var(--ui-warning);
  box-shadow: 0 12px 40px color-mix(in srgb, var(--ui-warning) 40%, transparent);
}

.lf-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 32px;
  padding: 0 8px 0 12px;
  cursor: move;
  background: linear-gradient(90deg, var(--ui-tint), var(--ui-subtle));
  border-bottom: 1px solid var(--ui-line);
  font-size: 12px;
  color: var(--ui-text);
}

.lf-title {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.lf-actions {
  display: flex;
  gap: 4px;
}

.lf-min,
.lf-close {
  width: 24px;
  height: 24px;
  line-height: 20px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--ui-muted);
  cursor: pointer;
  font-size: 14px;
}

.lf-min:hover:not(:disabled),
.lf-close:hover:not(:disabled) {
  background: var(--ui-line);
}

.lf-min:disabled,
.lf-close:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.lf-body {
  flex: 1;
  min-height: 0;
  background: #0f172a;
  display: flex;
  align-items: center;
  justify-content: center;
}

.lf-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  cursor: default;
}

.lf-img.is-picking {
  cursor: crosshair;
}

.lf-empty {
  color: #c0c4cc;
  font-size: 12px;
}

.lf-resize {
  position: absolute;
  right: 0;
  bottom: 0;
  width: 14px;
  height: 14px;
  cursor: nwse-resize;
  background: linear-gradient(135deg, transparent 45%, var(--ui-muted) 46%, var(--ui-muted) 55%, transparent 56%);
}

.lf-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 100%;
  padding: 0 12px;
  cursor: pointer;
  background: linear-gradient(90deg, var(--ui-tint), var(--ui-subtle));
  font-size: 12px;
  color: var(--ui-text);
}

.lf-bar-expand {
  color: var(--ui-primary);
}
</style>
