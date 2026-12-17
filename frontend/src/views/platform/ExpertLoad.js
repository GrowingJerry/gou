import { ref, watch } from 'vue'
import { requestMessage } from './ExpertLabels'

export function useExpertLoad(parameters, request, message) {
  const data = ref(null)
  const loading = ref(false)
  const error = ref('')
  const refresh = ref(0)
  watch(() => [refresh.value, parameters()], async ([, args], _, onCleanup) => {
    data.value = null
    error.value = ''
    loading.value = Boolean(args)
    if (!args) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const response = await request(...args, controller.signal)
      if (!controller.signal.aborted) data.value = response
    } catch (errorResponse) {
      if (!controller.signal.aborted) error.value = requestMessage(errorResponse, message)
    } finally {
      if (!controller.signal.aborted) loading.value = false
    }
  }, { immediate: true })
  return { data, loading, error, reload: () => refresh.value++ }
}
