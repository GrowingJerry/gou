<script setup>
import { ArrowRight } from '@element-plus/icons-vue'
import { stages } from './workbench'
defineProps({ title: String, rows: Array, total: Number, full: Boolean, showVoided: Boolean, loadMore: Boolean, busy: Boolean })
const emit = defineEmits(['all', 'detail', 'project', 'task', 'voided', 'more'])
</script>

<template>
  <section class="wb-panel">
    <header class="wb-panel-head"><h2>{{ title }}</h2>
      <label v-if="full" class="wb-check"><input :checked="showVoided" type="checkbox" @change="emit('voided', $event.target.checked)" />显示作废记录</label>
      <button v-else class="wb-text" @click="emit('all')">查看全部 <ArrowRight /></button>
    </header>
    <div v-if="rows.length" class="wb-table-scroll" tabindex="0" aria-label="工作记录列表">
      <table class="wb-table worklog-table">
        <thead><tr><th scope="col">日期 / 人员</th><th scope="col">工作内容 / 成果</th><th scope="col">项目 / 阶段</th><th scope="col">关联任务</th><th scope="col">工时 / 状态</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id">
          <td>{{ row.work_date.replaceAll('-', '.') }}<small>{{ row.person }}</small></td>
          <td><button class="wb-text" @click="emit('detail', row)">{{ row.content }}</button><small>{{ row.outcome }}</small></td>
          <td><button class="wb-text" @click="emit('project', row.project_id)">{{ row.project_name }}</button><small>{{ stages[row.stage] }}</small></td>
          <td><button v-if="row.task_id || row.pm_task_id" class="wb-text" @click="emit('task', row)">{{ row.task }}</button><span v-else>{{ row.task || '不关联任务' }}</span></td>
          <td>{{ row.hours === null ? '未填写' : `${Number(row.hours)} 小时` }}<small>{{ row.voided_at ? '已作废' : '有效记录' }}</small></td>
          <td><button class="wb-text" @click="emit('detail', row)">{{ row.can_edit ? '查看 / 更正' : '查看' }}</button></td>
        </tr></tbody>
      </table>
    </div>
    <p v-else class="wb-empty" role="status">{{ busy ? '正在加载工作记录…' : '当前筛选范围内没有工作记录' }}</p>
    <footer class="wb-panel-foot"><small role="status" aria-atomic="true">{{ total }} 条记录 · 工时只汇总实际填写值；任务状态单独维护</small>
      <button v-if="loadMore" class="wb-button" :disabled="busy" @click="emit('more')">{{ busy ? '加载中…' : '加载更多' }}</button>
    </footer>
  </section>
</template>

<style scoped>
@media (max-width: 767px) {
  .worklog-table { min-width: 0; }
  .worklog-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .worklog-table tbody, .worklog-table tr { display: block; }
  .worklog-table tr { padding: 12px 16px; border-bottom: 1px solid var(--wb-line); }
  .worklog-table td { display: block; width: auto; border: 0; padding: 2px 0; overflow-wrap: anywhere; }
  .worklog-table td small { display: inline; margin-inline-start: 8px; }
  .worklog-table td .wb-text { display: inline; }
}
</style>
