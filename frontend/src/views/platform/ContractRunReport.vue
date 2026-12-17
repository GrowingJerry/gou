<script setup>
import LinkedPerfLaunch from './LinkedPerfLaunch.vue'
import ExpertRecommendations from './ExpertRecommendations.vue'
import { runReasons, runStates } from './ContractState'

defineProps({ project: Number, manage: Boolean, run: Object })
</script>

<template>
  <section v-if="run" class="contract-report" aria-label="接口执行结果">
    <header><h3>运行 #{{ run.id }} · {{ runStates[run.status] || run.status }}</h3>
      <router-link v-if="run.report_id" class="wb-button" :to="{ path: '/test-reports', query: { project, record: run.report_id } }">查看报告 #{{ run.report_id }}</router-link>
    </header>
    <LinkedPerfLaunch :project="project" :manage="manage" kind="contract" :run="run" />
    <template v-if="run.summary">
      <p v-if="run.summary.first_failure" class="contract-failure" role="status"><strong>首次失败：</strong>
        <template v-if="run.summary.first_failure.step">第 {{ run.summary.first_failure.row }} 行 · {{ run.summary.first_failure.step }} · </template>
        <template v-else-if="run.summary.first_failure.row_id">{{ run.summary.first_failure.row_id }} · </template>
        <template v-if="run.summary.first_failure.recipe_step != null">配方步骤 #{{ Number(run.summary.first_failure.recipe_step) + 1 }} · </template>
        {{ runReasons[run.summary.first_failure.reason] || run.summary.first_failure.reason }}
      </p>
      <ExpertRecommendations v-if="run.summary.first_failure" :project="project" context="deployment" :module="run.summary.module" />
      <dl class="report-refs">
        <div v-if="run.summary.contract"><dt>契约</dt><dd>v{{ run.summary.contract.version }} · <code>{{ run.summary.contract.commit_sha }}</code></dd></div>
        <div v-if="run.summary.environment"><dt>运行环境</dt><dd>{{ run.summary.environment.name }} · <code>{{ run.summary.environment.actual_sha }}</code></dd></div>
        <div v-if="run.summary.case"><dt>用例</dt><dd>{{ run.summary.case.case_id }} · <code>{{ run.summary.case.version }}</code></dd></div>
        <div v-if="run.summary.recipe"><dt>数据配方</dt><dd>#{{ run.summary.recipe.id }} · 运行 #{{ run.summary.recipe.run_id ?? '—' }}</dd></div>
        <div v-if="run.summary.sample"><dt>样本来源版本</dt><dd>{{ run.summary.sample.version }}</dd></div>
        <div v-if="run.summary.knowledge?.length"><dt>知识版本</dt><dd>{{ run.summary.knowledge.join('、') }}</dd></div>
      </dl>
      <div v-if="run.summary.steps?.length" class="wb-table-scroll">
        <table class="wb-table"><thead><tr><th scope="col">数据行 / 步骤</th><th scope="col">结果</th><th scope="col">状态码</th><th scope="col">原因</th></tr></thead>
          <tbody><tr v-for="row in run.summary.steps" :key="`${row.row}:${row.step}`"><td>{{ row.row }} / {{ row.step }}</td>
            <td>{{ runStates[row.outcome] || row.outcome }}</td><td>{{ row.actual ?? '—' }} / {{ row.expected ?? '—' }}</td>
            <td>{{ runReasons[row.reason] || row.reason || row.blocked_by?.join('、') || '—' }}</td></tr></tbody></table>
      </div>
      <details v-if="run.summary.data?.rows?.length"><summary>数据证据（脱敏）</summary><ol>
        <li v-for="(row, index) in run.summary.data.rows" :key="`${row.row_id}:${index}`">
          {{ row.row_id }}<template v-if="row.intent"> · {{ row.intent }}</template><template v-if="row.expected"> · 预期：{{ row.expected }}</template>
          <dl class="report-refs"><div v-for="(value, key) in row.inputs" :key="key"><dt>{{ key }}</dt><dd>{{ value ?? 'null' }}</dd></div>
            <div v-for="(value, key) in row.outputs" :key="`output:${key}`"><dt>输出 {{ key }}</dt><dd>{{ value }}</dd></div></dl>
        </li>
      </ol></details>
    </template>
    <p v-else class="wb-muted" role="status">这次运行尚无可读的报告。</p>
  </section>
</template>

<style scoped>
.contract-report { display: grid; gap: 12px; }
.contract-report > header { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; justify-content: space-between; }
.contract-report h3, .contract-report p { margin: 0; }
.contract-failure { border-left: 3px solid var(--el-color-danger); padding: 6px 9px; }
.report-refs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr)); gap: 8px 14px; margin: 0; }
.report-refs dt { color: var(--wb-muted); }
.report-refs dd { margin: 0; overflow-wrap: anywhere; }
</style>
