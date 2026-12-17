<script setup>
import { computed } from 'vue'
import SpectrumRibbon from '@/components/SpectrumRibbon.vue'

const props = defineProps({
  coverage: { type: Number, required: true },
  active: { type: Number, required: true },
  delay: { type: Number, required: true },
  quality: { type: Number, required: true },
  highest: Object,
  top: Object,
})
const groups = computed(() => [
  ['节点延期', props.delay, 'warning'],
  ['质量事项', props.quality, 'danger'],
  ['未识别风险', props.active - props.delay - props.quality, 'primary'],
])
</script>

<template>
  <div class="portfolio-hero">
    <SpectrumRibbon />
    <div class="portfolio-values">
      <div v-for="[label, n] in [['已授权项目', coverage], ['未归档', active], ['有风险', delay + quality]]" :key="label">
        {{ label }} <strong :key="n">{{ n }}</strong> <span>个</span>
      </div>
    </div>
    <div v-if="highest" class="portfolio-lead">
      <span>最高风险项目</span>
      <button type="button" class="text-link" data-action="open-project" :data-project="top.id">{{ top.name }}</button>
      <span class="pill" :class="highest.tone">{{ highest.label }}</span>
      <span>{{ highest.title }} · 影响 {{ highest.scope }}</span>
    </div>
    <span v-else class="portfolio-lead">{{ coverage ? '当前范围暂无已识别风险' : '当前范围暂无可查看进度的项目' }}</span>
  </div>
  <section class="portfolio-chart" aria-label="按未归档授权项目的最高风险分类">
    <div><h2>最高风险分布</h2><small>未归档 · 每项目计一次</small></div>
    <template v-if="active">
      <div v-for="[title, count, tone] in groups" :key="title" class="portfolio-bar">
        {{ title }}
        <div aria-hidden="true"><i :style="{ '--portion': count / active, background: 'var(--ui-' + tone + ')' }"/></div>
        <b>{{ count }}</b>
      </div>
    </template>
    <p v-else>当前范围无未归档的授权项目</p>
  </section>
</template>

<style scoped>
.portfolio-hero, .portfolio-chart {
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 14px;
  border: 1px solid var(--ui-line);
  border-radius: var(--ui-raised-radius);
  background: var(--ui-surface);
  box-shadow: var(--ui-shadow);
  padding: 20px 24px;
}
.portfolio-hero {
  isolation: isolate;
  position: relative;
  overflow: hidden;
  background: var(--ui-spectrum);
  gap: 18px;
}
.portfolio-hero .ribbon {
  position: absolute;
  z-index: -1;
  inset: -10% -5% auto auto;
  width: 75%;
  height: 120%;
  mask-image: linear-gradient(90deg, transparent 5%, #0002 36%, black 75%);
  opacity: var(--ui-identity-exposure);
}
.portfolio-values { display: flex; gap: clamp(16px, 3vw, 48px); align-items: baseline; font-size: 14px; }
.portfolio-values strong { display: block; font: 650 32px/1.2 var(--ui-font); margin-top: 4px; }
.portfolio-values div:first-child strong { font-size: 46px; color: var(--ui-primary-hover); }
.portfolio-values span { position: absolute; clip-path: inset(50%); }
.portfolio-lead {
  display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; align-self: flex-start;
  padding: 8px 12px; border-radius: 10px; background: var(--ui-surface); font-size: 13px; box-shadow: var(--ui-shadow);
}
.portfolio-lead .text-link { font-size: 14px; font-weight: 650; white-space: normal; text-align: start; overflow-wrap: anywhere; }
.portfolio-chart { gap: 10px; }
.portfolio-chart > div:first-child { display: flex; align-items: baseline; justify-content: space-between; gap: 3px 12px; flex-wrap: wrap; }
.portfolio-chart h2 { font-size: 16px; margin: 0; }
.portfolio-chart small { font-size: 12px; color: var(--ui-muted); }
.portfolio-bar { display: grid; grid-template-columns: 6em 1fr 3em; align-items: center; font-size: 13px; }
.portfolio-bar > div { height: 7px; background: var(--ui-tint); border-radius: 8px; overflow: hidden; }
.portfolio-bar b { text-align: end; }
.portfolio-bar i { display: block; height: 100%; border-radius: inherit; transform-origin: left; transform: scaleX(var(--portion)); }
@media (prefers-reduced-motion: no-preference) {
  .portfolio-bar i { animation: fill .48s var(--ui-ease); transition: transform .36s var(--ui-ease); }
  .portfolio-values strong { animation: ui-enter .22s var(--ui-ease); }
}
@keyframes fill { from { transform: scaleX(0); } }
@media (max-width: 1120px) {
  .portfolio-hero, .portfolio-chart { padding: 16px; }
  .portfolio-values { gap: 20px; }
}
@media (max-width: 900px) {
  .portfolio-hero { gap: 10px; }
  .portfolio-values strong, .portfolio-values div:first-child strong { font-size: 26px; }
  .portfolio-values { font-size: 13px; }
  .portfolio-chart { flex-direction: row; flex-wrap: wrap; justify-content: flex-start; gap: 4px 16px; padding: 7px 12px; }
  .portfolio-chart > div:first-child { width: 100%; }
  .portfolio-chart h2 { font-size: 14px; }
  .portfolio-bar { display: flex; gap: 3px; font-size: 12px; }
  .portfolio-bar > div { display: none; }
  .portfolio-hero { padding: 12px 14px; }
  .portfolio-lead { padding: 6px 8px; font-size: 12px; gap: 3px 6px; }
}
</style>
