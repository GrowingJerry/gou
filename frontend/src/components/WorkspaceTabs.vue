<script setup>
const props = defineProps({ idPrefix: String, label: String, items: Array, selected: String })
const emit = defineEmits(['select'])

function move(event, index) {
  const count = props.items.length
  const destinations = {
    ArrowLeft: (index + count - 1) % count, ArrowRight: (index + 1) % count, Home: 0, End: count - 1,
  }
  if (!Object.hasOwn(destinations, event.key)) return
  event.preventDefault()
  const next = destinations[event.key]
  event.currentTarget.parentElement.children[next].focus()
  emit('select', props.items[next][0])
}
</script>

<template>
  <div class="wb-tab-strip workspace-tabs">
    <div role="tablist" :aria-label="label">
      <button v-for="([key, title], index) in items" :id="idPrefix + '-tab-' + key" :key="key" type="button"
        role="tab" :aria-selected="selected === key" :tabindex="selected === key ? 0 : -1"
        :aria-controls="idPrefix + '-panel'" @click="emit('select', key)" @keydown="move($event, index)">{{ title }}</button>
    </div>
  </div>
</template>

<style scoped>
.workspace-tabs { margin: 0; padding-inline: var(--space-4); }
.workspace-tabs [role=tablist] { max-width: 100%; }
.workspace-tabs button { min-height: max(var(--ui-control), 46px); }
.workspace-tabs button:focus-visible { outline-offset: -3px; }
</style>
