<script setup>
import { nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import glyphs from './pmGlyphs'
import { USER_MANAGEMENT_PATH } from '@/router/nav'
import { modules } from '@/views/platform/catalog'
import './pmChrome.css'
const props = defineProps({path:String, trail:String, account:String, supervisor:Boolean, canManageUsers:Boolean, staff:Boolean, busy:Boolean, recordDisabled:Boolean, count:Number, date:String, target:Function})
const emit = defineEmits(['action','account','help','drawer'])
const menu = ref(false), sidebar = ref(null), toggle = ref(null)
const names = ['layout-dashboard','panels-top-left','inbox','file-pen-line','history','library-big','sparkles','scan-text','monitor-check','braces','gauge','database','rocket','plug-zap','chart-no-axes-combined']
const glyph = key => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">${glyphs[key]}</svg>`
function open() { menu.value = true; nextTick(() => (sidebar.value?.querySelector('.active') || sidebar.value?.querySelector('a'))?.focus()) }
function close() { menu.value = false; nextTick(() => toggle.value?.focus()) }
const mobile = window.matchMedia?.('(max-width:720px)')
const compact = ref(mobile?.matches ?? false)
function resize() { compact.value = mobile.matches; if (!mobile.matches) menu.value = false }
onMounted(() => mobile?.addEventListener?.('change', resize))
onBeforeUnmount(() => { mobile?.removeEventListener?.('change', resize); emit('drawer', false) })
watch(menu, value => emit('drawer', value))
function trap(event) {
  if (!menu.value) return
  const controls = [...sidebar.value.querySelectorAll('button:not(:disabled), a[href]')].filter(el => el.getClientRects().length)
  const first = controls[0], last = controls.at(-1)
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
  if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
}
watch(() => props.path, () => {menu.value=false})
</script>
<template>
  <div class="pm-chrome" @keydown.esc="menu && close()">
    <button v-if="menu" tabindex="-1" class="pm-scrim" aria-label="关闭平台导航" @click="close" />
    <aside :inert="compact && !menu" :role="menu ? 'dialog' : undefined" :aria-modal="menu || undefined" aria-label="平台导航菜单" @keydown.tab="trap" id="platform-sidebar" ref="sidebar" class="sidebar" :class="{'mobile-open':menu}">
      <router-link class="brand" to="/project-management" aria-label="测试管理平台项目管理" @click="menu=false"><span class="brand-mark" v-html="glyph('layers-2')"/><div><strong>测试管理平台</strong><small lang="en">Test Management Platform</small></div></router-link>
      <button class="icon-button sidebar-close" aria-label="收起平台导航" @click="close" v-html="glyph('x')" />
      <div class="workspace"><span class="dot"/>测试科室工作空间<span class="spacer"/><span v-html="glyph('chevrons-up-down')"/></div>
      <nav class="nav" aria-label="平台导航">
        <div v-for="[group,title] in [['workspace','工作空间'],['platform','平台能力']]" :key="group" role="group" :aria-label="title"><div class="nav-label">{{title}}</div>
          <router-link v-for="item in modules.filter(x => x.group === group)" :key="item.path" class="nav-item" :class="{active:item.path === (path === '/test-mgmt' ? '/project-management' : path)}" :to="target(item.path)" :aria-label="item.path === '/my-todos' && !busy ? `${item.title}，全项目 ${count} 项` : item.title" :title="item.title" @click="menu=false"><span v-html="glyph(names[modules.indexOf(item)])"/><span>{{item.title}}</span><span v-if="item.demo" class="ai-tag">AI</span><span v-if="item.path === '/my-todos' && !busy" class="count">{{count}}</span></router-link>
        </div>
      </nav><button class="side-footer" @click="menu = false; emit('help')"><span v-html="glyph('shield-check')"/>项目数据按权限访问</button>
    </aside>
    <header class="topbar" :inert="menu"><button ref="toggle" class="icon-button mobile-menu" aria-label="平台导航" aria-controls="platform-sidebar" :aria-expanded="menu" @click="menu ? close() : open()" v-html="glyph('menu')" />
      <nav class="breadcrumb" aria-label="面包屑"><span v-html="glyph('house')"/><span>/</span><router-link to="/project-management">项目管理</router-link><template v-for="(part,i) in (trail || (path === '/my-todos' ? '我的待办':'项目总览')).split(' / ')" :key="i"><span>/</span><b>{{part}}</b></template></nav><span class="spacer"/><time class="top-date">{{date}}</time>
      <button class="btn global-worklog" aria-label="记录工作" :disabled="busy || recordDisabled" @click="emit('action','record')"><i v-html="glyph('notebook-pen')"/><span>记录工作</span></button><router-link class="icon-button" aria-label="查看待办" to="/my-todos" v-html="glyph('bell')"/><span class="divider"/>
      <el-dropdown @command="v => emit('account',v)"><button class="role-button" :aria-label="`当前用户：${account}`"><span class="avatar" :class="{supervisor}">{{supervisor ? '主' : '测'}}</span><span class="pm-account">{{account}}<small>{{supervisor ? '测试主管' : '测试人员'}}</small></span><i v-html="glyph('chevron-down')"/></button><template #dropdown><el-dropdown-menu><el-dropdown-item command="/portal">返回门户</el-dropdown-item><el-dropdown-item v-if="supervisor" command="/project-members">项目成员</el-dropdown-item><el-dropdown-item v-if="canManageUsers" :command="USER_MANAGEMENT_PATH">用户管理</el-dropdown-item><el-dropdown-item v-if="staff" command="/settings/ai-provider">AI Provider 设置</el-dropdown-item><el-dropdown-item v-if="supervisor" command="/settings/integration-health">接入状态</el-dropdown-item><el-dropdown-item command="/change-password">修改密码</el-dropdown-item><el-dropdown-item command="logout" divided>退出登录</el-dropdown-item></el-dropdown-menu></template></el-dropdown>
    </header>
  </div>
</template>
