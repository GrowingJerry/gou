<script setup>
import { computed, ref, onBeforeUnmount, watch, nextTick } from 'vue'
import Optics from './Optics.vue'
import SignalTerrain from '../src/views/platform/SignalTerrain.vue'
import { projects, summary } from './projects'
import { dates, today, tasks, seed, phases, parseDraft } from './prismData'

const nav=['工作台','项目管理','项目详情','我的待办','工作记录']
const page=ref(0), selected=ref(0), stage=ref(''), dense=ref(false)
const current=computed(()=>projects[selected.value])
const original=computed(()=>tasks[selected.value])
const query=ref(''), risk=ref(false), search=ref(''), status=ref('全部')
const day=ref(''), scope=ref(''), entries=ref(seed()), processed=ref([])
const queue=computed(()=>tasks.filter(t=>!processed.value.includes(t.id)))
const visible=computed(()=>queue.value.filter(t=>(status.value==='全部'||state(t)===status.value) &&
  (t.title+project(t).name).includes(search.value.trim())))
const accepted=ref([])
const state=t=>accepted.value.includes(t.id)?'进行中':t.state
const project=t=>projects.find(p=>p.code===t.project)
const task=id=>tasks.find(t=>t.id===id)
const rows=computed(()=>projects.filter(p=>(!risk.value||p.tone!=='success') &&
  (p.name+p.code+p.owner).toLowerCase().includes(query.value.trim().toLowerCase())))
const metrics=computed(()=>summary(page.value===1 ? rows.value : projects))
const counts=computed(()=>dates.map(d=>entries.value.filter(e=>e.date===d && (!scope.value||task(e.task).project===scope.value)).length))
const logs=computed(()=>entries.value.filter(e=>(!scope.value||task(e.task).project===scope.value) &&
  (!day.value||e.date===day.value)).sort((a,b)=>b.date.localeCompare(a.date)||b.id-a.id))
const hours=computed(()=>logs.value.reduce((sum,e)=>sum+e.hours,0))
const message=ref(''), modal=ref(), draft=ref({}), raw=ref(''), notice=ref('')
const opening=ref(false)
const daily=computed(()=>dates.map(date=>entries.value.reduce((n,e)=>
  n+(e.date===date&&(!scope.value||task(e.task).project===scope.value)?e.hours:0),0)))
const focus=computed(()=>visible.value[0])
const attention=computed(()=>rows.value.map(p=>projects.indexOf(p)))
const prior=ref(1)
const progress=computed(()=>processed.value.length/tasks.length)
let timer, cameraTimer
function feedback(text) {
  message.value=text
  clearTimeout(timer)
  timer=setTimeout(()=>message.value='',2800)
}
function go(n) {
  clearTimeout(cameraTimer)
  opening.value=false
  if (n===1 && rows.value.length && !rows.value.includes(current.value)) selected.value=projects.indexOf(rows.value[0])
  if (n===2) stage.value=current.value.stage
  page.value=n
  window.scrollTo(0,0)
}
function detail(i) {
  if (opening.value) return
  if (page.value!==2) prior.value=page.value
  selected.value=i
  if (page.value===1 && !dense.value && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    clearTimeout(cameraTimer)
    opening.value=true
    cameraTimer=setTimeout(()=>{ selected.value=i; go(2) },650)
  } else go(2)
}
function records(code='') {
  scope.value=code
  day.value=''
  go(4)
}
function reset() {
  entries.value=seed()
  accepted.value=[]
  processed.value=[]
  selected.value=0
  query.value=search.value=day.value=scope.value=''
  status.value='全部'
  dense.value=risk.value=false
  go(0)
  feedback('已恢复初始样例')
}
function edit(t) {
  raw.value=notice.value=''
  draft.value={task:t?.id||'',date:day.value && page.value===4 ? day.value:today,hours:1,content:''}
  modal.value.showModal()
}
function fill() {
  const data=parseDraft(raw.value)
  Object.assign(draft.value,data)
  notice.value=data.task ? '已匹配项目，请核对任务和工时。':'请核对任务，未唯一匹配可登记的项目。'
  if (!data.task) draft.value.task=''
}
function save() {
  const d=draft.value
  if (!d.content.trim()||task(d.task)?.owner!=='我'||!dates.includes(d.date)||!(d.hours>0&&d.hours<=24)) {
    notice.value='请核对本人的任务、样例日期、内容及工时。'
    return
  }
  entries.value.push({...d,id:entries.value.length+1})
  if (page.value===4) {
    if (scope.value) scope.value=task(d.task).project
    if (day.value) day.value=d.date
  }
  modal.value.close()
  feedback('已添加到工作记录 · 任务状态保持不变')
}
function handle(t) {
  if (state(t)==='待接收') {
    accepted.value.push(t.id)
    feedback('已接收样例任务')
  } else {
    processed.value.push(t.id)
    feedback(t.owner==='我'?'已提交，等待独立复核':'已退回提交人补充材料')
  }
}
watch([query,risk],()=>{
  if (rows.value.length&&!rows.value.includes(current.value)) selected.value=projects.indexOf(rows.value[0])
})
onBeforeUnmount(()=>{ clearTimeout(timer);clearTimeout(cameraTimer) })
watch(page,async()=>{
  await nextTick()
  document.querySelector('main h1, main .panel h2')?.focus({preventScroll:true})
})
</script>

<template>
  <header class="top"><div class="wrap">
    <button class="brand" @click="go(0)"><i><Glyph name="layers-2"/></i>测试管理平台</button>
    <nav><button v-for="(name,i) in nav" :key="name" :aria-current="page===i?'page':undefined" @click="go(i)">{{ name }}</button></nav>
    <div class="tools"><a href="./index.html#C">旧版对照</a><button title="重置全部样例" aria-label="重置全部样例" @click="reset"><Glyph name="refresh-cw"/></button><b>林</b></div>
  </div></header>
  <main class="wrap">
    <div v-if="page<2 && !(page===1&&dense)" class="hero" :class="{map:page===1}">
      <div class="intro">
        <div class="kicker"><i/>{{ page===0?'质量总览':'项目空间' }}　 /　12 月 18 日 · 样例</div>
        <h1 tabindex="-1">{{ page===0?'测试工作台':!rows.length?'暂无匹配项目':current.name }}</h1>
        <p v-if="!page">跟进 <strong>{{ metrics.delayed }}</strong> 个风险项目，处理 <strong>{{ queue.length }}</strong> 项个人待办。</p>
        <p v-else-if="rows.length">{{ current.code }}　·　{{ current.stage }}　·　{{ current.risk }}</p>
        <p v-else>请重新选择项目范围。</p>
        <div class="actions">
          <button v-if="page&&!rows.length" class="cta" @click="query='';risk=false">清除筛选</button>
          <button v-else class="cta" @click="page?detail(selected):go(1)">{{ page?'查看项目':'进入项目空间' }}<Glyph name="arrow-right"/></button>
          <button class="soft" @click="page?dense=true:edit()"><Glyph :name="page?'list':'square-pen'"/>{{ page?'紧凑列表':'记录工作' }}</button>
        </div>
      </div>
      <Optics :map="page===1" :indices="attention" :selected="selected" :zoom="opening" @point="!opening && (selected=$event)" @choose="detail"/>
    </div>
    <section v-if="page<2" class="stats">
      <button @click="risk=false;query='';go(1)"><span><Glyph name="folders"/>项目总数</span><b>{{ metrics.total? (page?rows.length:projects.length):0 }}</b><small>个</small></button>
      <button @click="query='';risk=true;go(1)"><span><Glyph name="circle-alert"/>风险项目</span><b class="warm">{{ metrics.delayed }}</b><small>个</small></button>
      <div><span><Glyph name="circle-check"/>交付任务完成率</span><b>{{ metrics.percent??'—' }}</b><small v-if="metrics.total">%　{{ metrics.done }}/{{ metrics.total }}</small></div>
      <div><span><Glyph name="chart-no-axes-column"/>近七日完成</span><div class="bars" aria-label="七日完成数"><i v-for="(n,i) in metrics.days" :key="i" :style="{'--h':n/Math.max(1,...metrics.days)*100+'%'}" :title="n+' 项'">{{ n }}</i></div></div>
    </section>
    <div :key="page" class="enter">
      <div v-if="page<2" :class="{columns:!page}">
        <section class="panel">
          <header><h2 tabindex="-1">{{ page?'项目管理':'重点项目' }}</h2>
            <button v-if="!page" class="link" @click="go(1)">查看全部 <Glyph name="arrow-up-right"/></button>
            <div v-else class="actions">
              <input v-model="query" type="search" placeholder="项目、编号或负责人" aria-label="搜索项目">
              <button class="chip" :aria-pressed="risk" @click="risk=!risk">仅风险</button>
              <button class="chip" @click="dense=!dense">{{ dense?'三维视图':'紧凑列表' }}</button>
            </div>
          </header>
          <div class="ledger muted"><span>项目名称</span><span>当前阶段</span><span>任务完成率</span><span>风险</span></div>
          <div>
            <button v-for="p in (page?rows:projects.slice(0,4))" :key="p.code" class="ledger row" :class="{active:page===1&&current===p}"
              @mouseenter="selected=projects.indexOf(p)" @focus="selected=projects.indexOf(p)" @click="detail(projects.indexOf(p))">
              <span class="identity"><i :class="p.color"><Glyph :name="p.icon"/></i><span>{{ p.name }}<small>{{ p.code }}　{{ p.owner }}</small></span></span>
              <span>{{ p.stage }}</span><span>{{ p.percent }}%<progress max="100" :value="p.percent"/></span>
              <span class="badge" :class="p.tone">{{ p.risk }}</span>
            </button>
            <p v-if="page&&!rows.length">没有匹配的项目。<button class="link" @click="query='';risk=false">清除筛选</button></p>
          </div>
        </section>
        <section v-if="!page" class="panel">
          <header><h2>我的待办 <small>{{ queue.length }}</small></h2><button class="link" @click="go(3)">全部待办 <Glyph name="arrow-up-right"/></button></header>
          <article v-for="t in queue.slice(0,3)" :key="t.id">
            <button class="item" @click="detail(tasks.indexOf(t))"><b>{{ t.title }}</b><small>{{ project(t).name }} · {{ state(t) }}</small></button>
            <button class="chip" @click="state(t)==='进行中'?edit(t):detail(tasks.indexOf(t))">{{ state(t)==='进行中'?'记进展':'查看' }}</button>
          </article>
          <p v-if="!queue.length">当前待办已处理完毕。</p>
        </section>
      </div>
      <template v-if="page===2">
        <div class="heading"><div><button class="link" @click="go(prior)">← {{ nav[prior] }}　/　{{ current.code }}</button><h1 tabindex="-1">{{ current.name }}</h1></div>
          <button class="soft" @click="records(current.code)">项目记录 <Glyph name="arrow-right"/></button></div>
        <section class="panel journey">
          <header><h2>测试阶段</h2><span>当前阶段 · {{ current.stage }}　<em class="badge" :class="current.tone">{{ current.risk }}</em></span></header>
          <div class="rail" :style="{'--at':phases.indexOf(stage)}">
            <button v-for="(s,i) in phases" :key="s" :aria-pressed="stage===s" @click="stage=s"><i>{{ i+1 }}</i>{{ s }}</button>
          </div>
        </section>
        <div class="columns">
          <section class="panel" :key="stage"><h2>{{ stage }} · 阶段详情</h2>
            <template v-if="stage===current.stage">
              <p>关键节点　<b>{{ current.node }}</b>　·　计划 12 月 {{ current.date }} 日</p>
              <p>{{ current.next }}</p>
              <p>任务完成率　<b>{{ current.percent }}%</b>　·　已完成 {{ current.done }} / {{ current.total }} 项</p>
              <article><div><b>{{ original.title }}</b><small>{{ original.owner }} · {{ processed.includes(original.id)?(original.owner==='我'?'等待独立复核':'已退回'):state(original) }}</small></div>
                <button v-if="original.owner==='我'" class="cta" @click="edit(original)">记录进展</button>
                <button v-else-if="!processed.includes(original.id)" class="chip" @click="status='全部';search=current.name;go(3)">查看复核待办</button>
              </article>
            </template>
            <p v-else>样例未提供此阶段的任务和节点。<button class="link" @click="stage=current.stage">定位当前阶段</button></p>
          </section>
          <section class="panel"><h2>阶段工作记录</h2>
            <template v-if="stage===current.stage&&entries.some(e=>e.task===original.id)">
              <article v-for="e in entries.filter(e=>e.task===original.id).slice(-3).reverse()" :key="e.id">{{ e.content }} <small>{{ e.date.slice(5) }} · {{ e.hours }} h</small></article>
            </template><p v-else>暂无关联工作记录。</p>
          </section>
        </div>
      </template>
      <template v-if="page===3">
        <div class="heading"><div><small>个人任务 · 样例</small><h1 tabindex="-1">我的待办</h1></div><input v-model="search" type="search" placeholder="搜索任务或项目" aria-label="搜索任务"></div>
        <section class="panel focus">
          <SignalTerrain/>
          <div class="ring" :style="{'--angle':progress*360+'deg'}"><b>{{ processed.length }}/{{ tasks.length }}</b><small>本轮已处理</small></div>
          <div v-if="focus" :key="focus.id" class="enter">
            <small>当前首项　/　{{ project(focus).name }}　·　{{ state(focus) }}</small>
            <h2>{{ focus.title }}</h2>
            <button class="link" @click="detail(tasks.indexOf(focus))">查看阶段和来源 <Glyph name="arrow-right"/></button>
          </div>
          <h2 v-else>{{ queue.length?'没有匹配项':'本轮待办已处理' }}</h2>
        </section>
        <section class="panel">
          <header><div class="actions"><button v-for="s in ['全部','进行中','待接收','待复核']" :key="s" class="chip" :aria-pressed="s===status" @click="status=s">{{ s }} · {{ s==='全部'?queue.length:queue.filter(t=>state(t)===s).length }}</button></div>
            <small>当前显示 {{ visible.length }} 项</small>
          </header>
          <TransitionGroup name="task" tag="div">
            <article v-for="t in visible" :key="t.id">
              <button class="item" @click="detail(tasks.indexOf(t))"><b>{{ t.title }}</b><small>{{ project(t).name }} · {{ t.stage }} · {{ state(t) }}</small></button>
              <button v-if="state(t)==='进行中'" class="chip" @click="edit(t)">记进展</button>
              <button class="cta" @click="handle(t)">{{ state(t)==='待复核'?'退回补充':state(t)==='进行中'?'提交复核':'接收任务' }}</button>
            </article>
          </TransitionGroup>
          <p v-if="!visible.length">没有匹配的待办。<button class="link" @click="search='';status='全部'">查看全部</button></p>
        </section>
      </template>
      <template v-if="page===4">
        <div class="heading"><div><small>2026 年 12 月 · 样例</small><h1 tabindex="-1">工作记录</h1></div>
          <button class="cta" @click="edit(scope&&tasks.find(t=>t.project===scope&&t.owner==='我'))"><Glyph name="plus"/>新增记录</button></div>
        <div class="columns reverse">
          <section class="panel"><header><h2>活动日历</h2><button class="link" @click="day=''">全部日期</button></header>
            <div class="effort">
              <b>每日工时</b><small>12 月 1 日至 18 日</small>
              <div><button v-for="(v,i) in daily" :key="dates[i]" :aria-label="dates[i]+'，'+v+' 小时'" :title="dates[i]+' · '+v+' 小时'" :aria-pressed="day===dates[i]" @click="day=day===dates[i]?'':dates[i]">
                <i :style="{'--bar':v/Math.max(...daily,1)*100+'%', '--delay':i*20+'ms'}"/>
              </button></div>
            </div>
            <div class="heat"><button v-for="(d,i) in dates" :key="d" :aria-pressed="day===d" :title="d+' · '+counts[i]+' 条'" :style="{'--level':Math.min(54,counts[i]*24)}" @click="day=day===d?'':d">{{ i+1 }}</button></div>
            <p>颜色越深，记录越多。再次点击可取消选择。</p>
          </section>
          <section class="panel">
            <header><h2>{{ day?day.slice(5):'全部日期' }} · {{ logs.length }} 条 / {{ hours }} h</h2>
              <select v-model="scope" aria-label="项目范围"><option value="">全部项目</option><option v-for="p in projects" :key="p.code" :value="p.code">{{ p.name }}</option></select>
            </header>
            <article v-for="e in logs" :key="e.id"><button class="item" @click="detail(tasks.indexOf(task(e.task)))"><b>{{ e.content }}</b><small>{{ e.date }} · {{ project(task(e.task)).name }} · {{ task(e.task).title }}</small></button>{{ e.hours }} h</article>
            <p v-if="!logs.length">当前范围没有工作记录。</p>
          </section>
        </div>
      </template>
    </div>
    <footer>Design Lab　/　隔离样例 · 刷新即重置　<small>所有操作仅在当前页面生效</small></footer>
    <div role="status" class="toast" v-if="message">{{ message }}</div>
    <dialog ref="modal" aria-label="记录工作">
      <form @submit.prevent="save">
        <header><h2>记录工作</h2><button type="button" aria-label="关闭" @click="modal.close()"><Glyph name="x"/></button></header>
        <label>一句话预填 · 本地规则<div class="actions"><input v-model="raw" placeholder="昨天 QA-1024 核对接口，2小时"><button class="chip" type="button" :disabled="!raw.trim()" @click="fill">预填</button></div></label>
        <label>我的关联任务<select required v-model="draft.task"><option disabled value="">请选择任务</option><option v-for="t in tasks.filter(t=>t.owner==='我')" :key="t.id" :value="t.id">{{ project(t).name }} · {{ t.title }}</option></select></label>
        <div class="actions"><label>样例日期<input type="date" required v-model="draft.date" :min="dates[0]" :max="today"></label><label>工时<input type="number" min=".1" max="24" step=".1" required v-model.number="draft.hours"></label></div>
        <label>工作内容<textarea v-model="draft.content" required rows="3" maxlength="500"/></label>
        <p v-if="notice" role="status">{{ notice }}</p>
        <button class="cta">保存样例记录 <Glyph name="check"/></button>
      </form>
    </dialog>
  </main>
</template>
