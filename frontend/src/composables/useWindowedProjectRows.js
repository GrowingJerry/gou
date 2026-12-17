import { computed, nextTick, onMounted, ref, watch } from 'vue'

export const PROJECT_CARD_HEIGHT = 236
export const PROJECT_ROW_GAP = 16
export const PROJECT_MIN_CARD_WIDTH = 320
const OVERSCAN_ROWS = 2
const ROW_BLOCK_HEIGHT = PROJECT_CARD_HEIGHT + PROJECT_ROW_GAP

const clamp = (value, min, max) => Math.min(Math.max(value, min), max)
const nextFrame = () => new Promise((resolve) => {
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(resolve)
  else setTimeout(resolve, 0)
})

export function useWindowedProjectRows({ cards, gridRef, life }) {
  const enabled = ref(typeof ResizeObserver !== 'undefined')
  const columns = ref(1)
  const startRow = ref(0)
  const endRow = ref(0)

  let scrollContainer = null
  let observer = null
  let mutationObserver = null
  const observedCards = new WeakSet()
  let disposed = false
  let movingFocus = false

  const totalRows = computed(() => Math.ceil(cards.value.length / columns.value))
  const visibleRows = computed(() => {
    if (!enabled.value) return []
    const rows = []
    for (let row = startRow.value; row < endRow.value; row += 1) {
      const start = row * columns.value
      rows.push({
        key: row,
        cards: cards.value.slice(start, start + columns.value),
      })
    }
    return rows
  })
  const topSpacer = computed(() => startRow.value * ROW_BLOCK_HEIGHT)
  const bottomSpacer = computed(() => Math.max(totalRows.value - endRow.value, 0) * ROW_BLOCK_HEIGHT)

  const gridOffset = () => {
    const grid = gridRef.value
    if (!grid || !scrollContainer) return 0
    return grid.getBoundingClientRect().top
      - scrollContainer.getBoundingClientRect().top
      + scrollContainer.scrollTop
  }

  const cardIndexOf = (element) => {
    const id = Number(element?.dataset?.projectId)
    return cards.value.findIndex((card) => card.id === id)
  }

  const closeMenus = () => {
    document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }))
  }

  const preserveFocus = (nextStart, nextEnd) => {
    if (movingFocus) return
    const grid = gridRef.value
    const activeCard = document.activeElement?.closest?.('.project-card')
    if (!grid || !activeCard || !grid.contains(activeCard)) return
    const index = cardIndexOf(activeCard)
    const first = nextStart * columns.value
    const last = nextEnd * columns.value - 1
    if (index >= first && index <= last) return
    closeMenus()
    grid.focus({ preventScroll: true })
  }

  const observeMountedCards = () => {
    const grid = gridRef.value
    if (!grid || !observer) return
    grid.querySelectorAll('.project-row .project-card').forEach((card) => {
      if (observedCards.has(card)) return
      observer.observe(card)
      observedCards.add(card)
    })
  }

  const validateRowHeights = () => {
    const grid = gridRef.value
    if (!grid || !enabled.value) return
    const mountedCards = [...grid.querySelectorAll('.project-row .project-card')]
    const overflowed = mountedCards.some((card) => {
      const rectHeight = card.getBoundingClientRect().height
      return card.scrollHeight > card.clientHeight + 1
        || (rectHeight > 0 && Math.abs(rectHeight - PROJECT_CARD_HEIGHT) > 1)
    })
    if (overflowed) {
      enabled.value = false
      endRow.value = totalRows.value
    }
  }

  const attachScrollContainer = (grid) => {
    if (scrollContainer) return
    scrollContainer = grid.closest('.shell-main')
    if (!scrollContainer) {
      enabled.value = false
      return
    }
    scrollContainer.addEventListener('scroll', updateWindow, { passive: true })
    if (!observer && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(updateWindow)
      observer.observe(grid)
      observer.observe(scrollContainer)
    }
    if (!mutationObserver && typeof MutationObserver !== 'undefined') {
      mutationObserver = new MutationObserver(() => nextTick(validateRowHeights))
      mutationObserver.observe(grid, {
        subtree: true,
        childList: true,
        characterData: true,
        attributes: true,
        attributeFilter: ['class', 'style'],
      })
    }
    document.fonts?.ready.then(() => {
      if (!disposed) validateRowHeights()
    })
  }

  const updateWindow = () => {
    const grid = gridRef.value
    if (!grid || disposed) return
    attachScrollContainer(grid)
    const width = grid.clientWidth
    columns.value = width > 0
      ? Math.max(1, Math.floor((width + PROJECT_ROW_GAP) / (PROJECT_MIN_CARD_WIDTH + PROJECT_ROW_GAP)))
      : 1
    const rows = totalRows.value
    if (!enabled.value || !scrollContainer) {
      startRow.value = 0
      endRow.value = rows
      return
    }
    const viewportStart = scrollContainer.scrollTop - gridOffset()
    const viewportEnd = viewportStart + scrollContainer.clientHeight
    const nextStart = clamp(Math.floor(viewportStart / ROW_BLOCK_HEIGHT) - OVERSCAN_ROWS, 0, rows)
    const nextEnd = clamp(Math.ceil(viewportEnd / ROW_BLOCK_HEIGHT) + OVERSCAN_ROWS, 0, rows)
    preserveFocus(nextStart, nextEnd)
    startRow.value = nextStart
    endRow.value = Math.max(nextEnd, nextStart)
    nextTick(() => {
      observeMountedCards()
      validateRowHeights()
    })
  }

  const focusableOf = (card) => [card, ...card.querySelectorAll(
    'button:not([disabled]), [tabindex="0"]',
  )].filter((element) => element.getAttribute('aria-disabled') !== 'true')

  const scrollRowIntoWindow = (row) => {
    if (!scrollContainer) return
    const target = gridOffset() + row * ROW_BLOCK_HEIGHT
    scrollContainer.scrollTop = Math.max(0, target - scrollContainer.clientHeight / 2)
    updateWindow()
  }

  const moveFocus = async (targetIndex, direction) => {
    const target = cards.value[targetIndex]
    const grid = gridRef.value
    if (!target || !grid) return
    movingFocus = true
    scrollRowIntoWindow(Math.floor(targetIndex / columns.value))
    for (let attempt = 0; attempt < 10 && !disposed; attempt += 1) {
      await nextTick()
      await nextFrame()
      const card = grid.querySelector(`[data-project-id="${target.id}"]`)
      if (card) {
        const focusables = focusableOf(card)
        const destination = direction > 0 ? focusables[0] : focusables[focusables.length - 1]
        ;(destination || card).focus()
        movingFocus = false
        return
      }
    }
    movingFocus = false
    grid.focus({ preventScroll: true })
  }

  const handleGridKeydown = (event) => {
    if (event.key !== 'Tab' || !enabled.value) return
    const grid = gridRef.value
    const active = document.activeElement
    if (!grid || active === grid) return
    const activeCard = active?.closest?.('.project-card')
    if (!activeCard || !grid.contains(activeCard)) return
    const mounted = [...grid.querySelectorAll('.project-card')]
    const focusables = mounted.flatMap((card) => focusableOf(card))
    if (!focusables.length) return
    const boundary = event.shiftKey
      ? active === focusables[0]
      : active === focusables[focusables.length - 1]
    if (!boundary) return
    const index = cardIndexOf(activeCard)
    const targetIndex = index + (event.shiftKey ? -1 : 1)
    if (targetIndex < 0 || targetIndex >= cards.value.length) return
    const target = grid.querySelector(`[data-project-id="${cards.value[targetIndex].id}"]`)
    if (target) return
    event.preventDefault()
    moveFocus(targetIndex, event.shiftKey ? -1 : 1)
  }

  const refresh = () => nextTick(updateWindow)

  onMounted(refresh)

  watch(() => cards.value, refresh, { deep: false })
  watch(gridRef, refresh)
  watch(columns, refresh)

  life.onDispose(() => {
    disposed = true
    observer?.disconnect()
    mutationObserver?.disconnect()
    scrollContainer?.removeEventListener('scroll', updateWindow)
  })

  return {
    windowed: enabled,
    columns,
    visibleRows,
    topSpacer,
    bottomSpacer,
    handleGridKeydown,
    refresh,
  }
}
