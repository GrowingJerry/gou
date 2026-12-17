import { createApp } from 'vue'
import 'element-plus/dist/index.css'
import Icon from '../src/components/WorkspaceIcon.vue'
import Lab from './Lab.vue'
import './lab.css'

createApp(Lab).component('LabIcon', Icon).mount('#lab')
