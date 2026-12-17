<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { Upload } from '@element-plus/icons-vue'
import { importKnowledge } from '@/api/platform'

const props = defineProps({ project: Number, category: String })
const emit = defineEmits(['close', 'imported'])
const open = ref(true), input = ref(null), chooser = ref(null), file = ref(null), dragging = ref(false)
const preview = ref(null), result = ref(null), error = ref(''), phase = ref(''), percent = ref(0), page = ref(1)
let controller
const pageSize = 15
const pages = computed(() => Math.max(1, Math.ceil((preview.value?.rows.length || 0) / pageSize)))
const visible = computed(() => preview.value?.rows.slice((page.value - 1) * pageSize, page.value * pageSize) || [])
async function send(action) {
  controller?.abort()
  const current = new AbortController()
  controller = current
  phase.value = action
  error.value = ''
  percent.value = 0
  try {
    const data = await importKnowledge(props.project, action, file.value, props.category, preview.value?.token, {
      signal: current.signal,
      onUploadProgress(event) {
        if (current === controller && event.total) percent.value = Math.min(100, Math.round(100 * event.loaded / event.total))
      },
    })
    if (current !== controller) return
    if (action === 'preview') preview.value = data
    else { result.value = data; emit('imported') }
  } catch (e) {
    if (current !== controller || current.signal.aborted) return
    error.value = e.response?.data?.message || (action === 'preview' ? '文件读取失败，请重试。' : '暂未收到导入回执，请重试以核对结果。')
  } finally {
    if (current === controller) phase.value = ''
  }
}
function select(files) {
  if (!files?.length || phase.value === 'confirm') return
  controller?.abort(); controller = undefined
  const next = files[0]
  phase.value = error.value = ''
  preview.value = result.value = null
  file.value = next
  page.value = 1
  if (files.length !== 1) error.value = '请每次选择一个文件'
  else if (!/\.(xlsx?|docx?)$/i.test(next.name)) error.value = '请选择 Excel（.xls、.xlsx）或 Word（.doc、.docx）文件'
  else if (!next.size || next.size > 10 * 1024 * 1024) error.value = '请选择大于 0 且不超过 10 MB 的文件'
  else send('preview')
}
function drop(event) { dragging.value = false; select(event.dataTransfer.files) }
function close(done) {
  if (phase.value === 'confirm') return
  controller?.abort()
  done()
}
onBeforeUnmount(() => { controller?.abort(); controller = undefined })
</script>
<template>
  <el-dialog v-model="open" title="导入知识文件" class="knowledge-dialog import-dialog" width="min(760px, 94vw)"
    append-to-body destroy-on-close align-center :before-close="close" :show-close="phase !== 'confirm'"
    @opened="chooser?.focus()" @closed="emit('close')">
    <template v-if="!result">
      <input ref="input" class="visually-hidden-file" type="file" tabindex="-1" aria-label="选择知识文件" accept=".xls,.xlsx,.doc,.docx"
        @change="select($event.target.files); $event.target.value = ''">
      <button ref="chooser" type="button" class="knowledge-drop" :class="{ dragging }" :disabled="phase === 'confirm'"
        @click="input.click()" @dragover.prevent="dragging = true" @dragleave.prevent="dragging = false" @drop.prevent="drop">
        <Upload aria-hidden="true" /><strong>{{ file?.name || '选择文件或拖到这里' }}</strong><span>Excel 或 Word · 最大 10 MB</span>
      </button>
      <p class="import-help">Excel 按标题列表头识别，每行一篇，可附正文、分类、专家姓名、甲方名称、标签和状态。Word 的正文和表格将合为一篇知识。</p>
      <div v-if="phase" role="status" aria-live="polite" class="import-progress">
        {{ percent < 100 ? `正在上传 ${percent}%` : phase === 'preview' ? '正在解析文件…' : '正在写入知识目录…' }}
        <progress :value="percent < 100 ? percent : undefined" max="100" aria-label="导入进度"></progress>
      </div>
      <section v-if="preview" aria-label="待导入数据"><h3>导入预览</h3><p>可导入 {{ preview.valid }} 条，需修正 {{ preview.failed }} 条。</p>
        <div v-for="row in visible" :key="row.source" class="import-row"><small>{{ row.source }} · {{ row.category }}</small>
          <strong>{{ row.title }}</strong><span v-if="row.expert_name || row.client_name">{{ [row.expert_name, row.client_name].filter(Boolean).join(' · ') }}</span>
          <p v-if="row.content">{{ row.content }}</p><small v-if="row.tags?.length">{{ row.tags.join('、') }}</small></div>
        <div v-if="pages > 1" class="import-pages"><el-button :disabled="page === 1" @click="page--">上一页</el-button> {{ page }} / {{ pages }} <el-button :disabled="page >= pages" @click="page++">下一页</el-button></div>
      </section>
    </template>
    <p v-else class="import-result" role="status">导入完成，成功 {{ result.imported }} 条，失败 {{ result.failed }} 条。</p>
    <details v-if="(result || preview)?.errors?.length" class="import-issues"><summary>查看失败详情（{{ (result || preview).failed }}）</summary>
      <ul><li v-for="item in (result || preview).errors" :key="item.source">{{ item.source }} · {{ item.reason }}</li></ul></details>
    <p v-if="error" role="alert" class="import-error">{{ error }}</p>
    <template #footer>
      <el-button v-if="!result" :disabled="phase === 'confirm'" @click="open = false">取消</el-button>
      <el-button v-if="!result" type="primary" :loading="phase === 'confirm'" :disabled="!!phase || !preview?.valid" @click="send('confirm')">确认导入</el-button>
      <el-button v-else type="primary" @click="open = false">完成</el-button>
    </template>
  </el-dialog>
</template>
<style scoped>
.visually-hidden-file { display: none; }
.knowledge-drop { display: grid; justify-items: center; gap: 7px; width: 100%; padding: 22px 16px; border: 1px dashed var(--el-border-color-darker); border-radius: 10px; color: var(--el-text-color-primary); background: var(--el-fill-color-lighter); cursor: pointer; font: inherit; overflow-wrap: anywhere; }
.knowledge-drop.dragging, .knowledge-drop:focus-visible { outline: 2px solid var(--el-color-primary); }
.knowledge-drop svg { width: 24px; color: var(--el-color-primary); }
.knowledge-drop span, .import-help, .import-row small { color: var(--el-text-color-secondary); font-size: 12px; }
.import-help, .import-row p { line-height: 1.6; }
.import-progress progress { display: block; width: 100%; margin: 6px 0; }
.import-row { display: grid; gap: 4px; border-top: 1px solid var(--el-border-color-lighter); padding: 9px 0; overflow-wrap: anywhere; }
.import-row p { white-space: pre-wrap; margin: 0; }
.import-pages, .import-issues { margin-top: 12px; }
.import-error { color: var(--el-color-danger); }
</style>
