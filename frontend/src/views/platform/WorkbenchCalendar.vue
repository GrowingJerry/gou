<script setup>
import { computed } from 'vue'
import { ArrowLeft, ArrowRight, Plus } from '@element-plus/icons-vue'
import { calendarDays, dayKey, offset, toDay } from './workbench'

const props = defineProps({ day: String, today: String, mode: String, events: Array, limited: Boolean, canCreate: Boolean, isTeam: Boolean })
const emit = defineEmits(['navigate', 'mode', 'create', 'event'])
const modes = { day: '日', week: '周', month: '月' }
const shortKinds = { record: '记录', task: '计划', verified: '验证', milestone: '节点' }
const kinds = { record: '工作记录', task: '计划任务', verified: '验证完成', milestone: '阶段节点' }
const weekdays = ['一', '二', '三', '四', '五', '六', '日']
const week = computed(() => calendarDays(props.day, 'week'))
const days = computed(() => calendarDays(props.day, props.mode))
const grouped = computed(() => {
  const groups = new Map()
  for (const event of props.events) {
    if (!groups.has(event.day)) groups.set(event.day, [])
    groups.get(event.day).push(event)
  }
  return groups
})
const title = computed(() => props.mode === 'month' ? props.day.slice(0, 7).replace('-', ' 年 ') + ' 月'
  : props.mode === 'week' ? `${days.value[0].replaceAll('-', '.')} — ${days.value.at(-1).replaceAll('-', '.')}` : props.day.replaceAll('-', '.'))
function move(direction) {
  const day = toDay(props.day)
  emit('navigate', dayKey(props.mode === 'month' ? new Date(day.getFullYear(), day.getMonth() + direction, 1)
    : offset(day, direction * (props.mode === 'week' ? 7 : 1))))
}
</script>

<template>
  <section class="wb-panel">
    <header class="wb-panel-head">
      <div><h2>{{ title }}</h2><p>{{ isTeam ? '团队视图' : '个人视图' }} · 计划与实际记录分别标识</p></div>
      <div class="wb-calendar-actions">
        <button class="wb-button" :aria-label="`上${modes[mode]}`" :title="`上${modes[mode]}`" @click="move(-1)"><ArrowLeft />上{{ modes[mode] }}</button>
        <button class="wb-button" @click="emit('navigate', today)">今天</button>
        <button class="wb-button" :aria-label="`下${modes[mode]}`" :title="`下${modes[mode]}`" @click="move(1)"><ArrowRight />下{{ modes[mode] }}</button>
        <div class="wb-segmented" role="group" aria-label="日历视图">
          <button v-for="(label, key) in modes" :key="key" :aria-pressed="mode === key" @click="emit('mode', key)">{{ label }}</button>
        </div>
      </div>
    </header>
    <nav v-if="mode === 'day'" class="date-rail" aria-label="切换本周日期">
      <button v-for="(date,index) in week" :key="date" type="button"
        :aria-pressed="date === day" :aria-label="date + ' 周' + weekdays[index]" :class="{current:date === today}"
        @click="emit('navigate', date)">
        <small>周{{ weekdays[index] }}</small>
        <b>{{ date.slice(-2) }}</b>
      </button>
    </nav>
    <div class="wb-calendar-scroll" tabindex="0" aria-label="工作日历">
      <div class="wb-calendar" :class="`wb-cal-${mode}`">
        <div v-for="label in mode !== 'month' ? [] : weekdays" :key="label" class="wb-weekday">{{ label }}</div>
        <div v-for="date in days" :key="date" class="wb-day" :class="{ 'wb-today': date === today, 'wb-outside': mode === 'month' && !date.startsWith(day.slice(0, 7)) }">
          <header><time :datetime="date">{{ mode === 'month' ? Number(date.slice(-2)) : date.replaceAll('-', '.') }}</time><small v-if="mode !== 'month'">{{ weekdays[(toDay(date).getDay() + 6) % 7] }}</small>
            <button v-if="canCreate && date <= today" class="wb-text" :aria-label="mode === 'day' ? '记一笔' : `${date} 记一笔`" @click="emit('create', date)"><Plus /><span v-if="mode !== 'month'">记一笔</span></button>
          </header>
          <button v-for="item in grouped.get(date) || []" :key="`${item.kind}:${item.id}:${item.title}`" class="wb-calendar-event" :data-kind="item.kind" @click="emit('event', item)">
            <strong>{{ shortKinds[item.kind] }} · {{ item.title }}</strong><small v-if="item.person">{{ item.person }}</small>
          </button>
          <p v-if="mode === 'day' && !grouped.get(date)?.length" class="wb-empty">当天没有计划或工作记录</p>
        </div>
      </div>
    </div>
    <footer class="wb-calendar-key">
      <span v-for="(label, key) in kinds" :key="key" :data-kind="key">{{ label }}</span>
      <small>点击事件查看源记录，工作记录不表示测试通过。<template v-if="limited">仅显示前 500 条，请缩小日期范围或查看工作记录。</template></small>
    </footer>
  </section>
</template>

<style scoped>
.date-rail { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); gap:6px; padding:12px 16px; }
.date-rail button { display:flex; align-items:center; justify-content:center; gap:12px; position:relative; border:0; border-radius:12px; min-height:52px; color:var(--ui-text); background:var(--ui-subtle); font:inherit; cursor:pointer; }
.date-rail small { font-size:13px; color:var(--ui-muted); }
.date-rail b { font-size:18px; }
.date-rail .current::after { content:''; position:absolute; top:7px; right:7px; width:6px; height:6px; border-radius:50%; background:var(--signal); }
.date-rail button:hover { background:var(--ui-tint); }
.date-rail button[aria-pressed=true] { background:var(--ui-brand); color:white; box-shadow:0 5px 10px #18233821; }
.date-rail [aria-pressed=true] small { color:inherit; }
.wb-calendar .wb-day.wb-today { background:var(--ui-subtle); box-shadow:inset 0 3px var(--signal); }
.wb-cal-day .wb-day.wb-today { background:transparent; box-shadow:none; }
.wb-calendar .wb-calendar-event { border-radius:10px; padding:10px; gap:4px; min-height:44px; }
.wb-cal-day .wb-calendar-event { padding:14px 18px; }
.wb-cal-day .wb-day { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(250px,100%),1fr)); gap:8px; }
.wb-cal-day .wb-day > :is(header,p) { grid-column:1/-1; }
@media(max-width:800px) {
  .date-rail { padding:8px; gap:4px; }
  .date-rail button { padding:10px 0 6px; flex-direction:column; gap:4px; }
  .date-rail .current::after { top:3px; right:4px; width:4px; height:4px; }
  .date-rail small { font-size:12px; }
}
@media(prefers-reduced-motion:no-preference) {
  .date-rail button { transition:transform .22s var(--ui-ease),background .18s; }
  .date-rail button:hover { transform:translateY(-2px); }
  .wb-cal-day .wb-day { animation:ui-enter .2s var(--ui-ease); }
}
</style>
