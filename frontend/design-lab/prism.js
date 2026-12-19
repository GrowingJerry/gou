import { createApp } from 'vue'
import Icon from '@/components/WorkspaceIcon.vue'
import Prism from './Prism.vue'
import './prism.css'

createApp(Prism).component('Glyph', Icon).mount('#prism')
