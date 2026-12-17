// US-SESSION-01 PBI-03-FE：会话工作台共享上下文的 provide/inject 键。
// SessionWorkbench 创建唯一数据流实例（useSessionPage）并 provide；StepFlow 与后续 panels/ 面板 inject 同一实例，
// 跨组件共享的是同一批 ref/computed，模板语义与原单文件完全一致（零语义平移的承载机制）。
export const SESSION_CTX = Symbol('session-workbench-ctx')
