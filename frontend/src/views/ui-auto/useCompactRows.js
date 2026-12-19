import { onMounted, onUnmounted, ref } from 'vue'

export function useCompactRows() {
  const narrow = window.matchMedia?.('(max-width: 760px)')
  const compact = ref(!!narrow?.matches)
  const resize = event => { compact.value = event.matches }
  onMounted(() => narrow?.addEventListener?.('change', resize))
  onUnmounted(() => narrow?.removeEventListener?.('change', resize))
  return compact
}
