import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as api from '@/api/platform'

export const contentTags = row => Array.isArray(row.tags) ? row.tags.filter(tag => typeof tag === 'string') : []
export function exportContent(value, filename) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json;charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function useContentWorkspace(props, kind, source = () => undefined, { serverPaging = false, liveSource = () => false } = {}) {
  const route = useRoute(), router = useRouter()
  const rows = ref([]), loading = ref(false), error = ref(''), editable = ref(false)
  const detail = ref(null), detailLoading = ref(false), detailError = ref('')
  const query = ref(''), category = ref(''), status = ref(''), tag = ref(''), page = ref(1)
  const search = ref(''), total = ref(0)
  const reportFilters = ref({})
  const reportParams = computed(() => kind() === 'reports' ? Object.fromEntries(Object.entries({ ...reportFilters.value, status: status.value }).filter(([, value]) => value)) : {})
  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / 25)))
  const listSource = () => serverPaging && kind() === 'reports' ? category.value || undefined : source()
  let generation = 0, detailGeneration = 0
  const filtered = computed(() => {
    const search = serverPaging ? '' : query.value.trim().toLocaleLowerCase()
    return rows.value.filter(row => (!category.value || (row.category || row.source || '未分类') === category.value)
      && (!status.value || row.status === status.value)
      && (!tag.value || contentTags(row).includes(tag.value))
      && (!search || [row.title, row.name, row.content, row.category, row.source_ref, row.source, ...contentTags(row)].filter(Boolean).join(' ').toLocaleLowerCase().includes(search)))
  })
  const visible = computed(() => serverPaging ? filtered.value : filtered.value.slice((page.value - 1) * 12, page.value * 12))
  const categories = computed(() => [...new Set([...(serverPaging && kind() === 'reports' ? ['ui', 'api', 'perf', 'plan'] : []), ...(category.value ? [category.value] : []), ...rows.value.map(row => row.category || row.source || '未分类')])])
  const tags = computed(() => [...new Set(rows.value.flatMap(contentTags))])
  const statuses = computed(() => [...new Set([...(kind() === 'reports' ? ['passed', 'failed', 'ready', 'unconfirmed', 'data_failed'] : []), status.value, ...rows.value.map(row => row.status)].filter(Boolean))])
  const canEdit = computed(() => props.manage && editable.value && !loading.value && !error.value)
  async function load() {
    const current = ++generation
    rows.value = []
    total.value = 0
    editable.value = false
    error.value = ''
    loading.value = true
    if (!props.project) { loading.value = false; return }
    try {
      if (serverPaging) {
        const result = liveSource()
          ? await api.integrationList(props.project, 'tdsp', { page: page.value, q: search.value })
          : await api.list(props.project, kind(), { page: page.value, q: search.value, source: listSource(), ...reportParams.value })
        if (current !== generation) return
        total.value = result.total
        if (page.value > pageCount.value) { page.value = pageCount.value; return }
        rows.value = result.results
        editable.value = !!result.editable
        return
      }
      const loaded = []
      let expectedTotal = 0, writable = false
      for (let n = 1; ; n++) {
        const result = await api.list(props.project, kind(), { page: n, source: source() })
        if (current !== generation) return
        if (n === 1) { expectedTotal = result.total; writable = result.editable }
        loaded.push(...result.results)
        if (!result.results.length || loaded.length >= expectedTotal) break
      }
      rows.value = loaded
      editable.value = !!writable
      page.value = Math.min(page.value, Math.max(1, Math.ceil(filtered.value.length / 12)))
    } catch (e) {
      if (current === generation) error.value = e.response?.data?.message || '加载失败，请重试。'
    } finally {
      if (current === generation) loading.value = false
    }
  }
  async function openDetail(id) {
    const current = ++detailGeneration
    detail.value = null
    detailError.value = ''
    detailLoading.value = false
    if (id == null) return
    if (!['number', 'string'].includes(typeof id) || !/^[1-9]\d{0,15}$/.test(String(id))) {
      detailError.value = '记录编号无效'
      return
    }
    if (liveSource()) {
      detail.value = rows.value.find(row => String(row.id) === String(id)) || null
      if (!detail.value) detailError.value = '请从当前文档列表打开记录；原系统文档编号不能作为本地知识编号读取。'
      return
    }
    detailLoading.value = true
    try {
      const result = await api.getRecord(props.project, kind(), id, { source: source() })
      if (current === detailGeneration) detail.value = result
    } catch (e) {
      if (current === detailGeneration) detailError.value = e.response?.data?.message || '记录加载失败，请重新打开。'
    } finally {
      if (current === detailGeneration) detailLoading.value = false
    }
  }
  function closeDetail() {
    detailGeneration++
    detail.value = null
    detailLoading.value = false
    if (props.record != null) {
      const { record, ...query } = route.query
      router.replace({ query })
    }
  }
  function submitSearch() { search.value = query.value.trim().slice(0, 200); page.value = 1 }
  function resetFilters() { reportFilters.value = {}; query.value = category.value = status.value = tag.value = search.value = '' }
  if (serverPaging) {
    watch([search, listSource, reportParams], () => { page.value = 1 }, { flush: 'sync' })
    watch([() => props.project, kind, source], () => { resetFilters(); page.value = 1 }, { flush: 'sync' })
    watch([() => props.project, kind, source, page, search, listSource, reportParams], load, { immediate: true })
  } else {
    watch([query, category, status, tag], () => { page.value = 1 })
    watch([() => props.project, kind, source], () => { resetFilters(); page.value = 1; load() }, { immediate: true })
  }
  watch([() => props.record, () => props.project, kind, source], () => openDetail(props.record), { immediate: true })
  onBeforeUnmount(() => { generation++; detailGeneration++ })
  return { reportFilters, rows, loading, error, canEdit, query, category, status, tag, page, total, pageCount, submitSearch, filtered, visible, categories, tags, statuses,
    detail, detailLoading, detailError, openDetail, closeDetail, load, resetFilters }
}
