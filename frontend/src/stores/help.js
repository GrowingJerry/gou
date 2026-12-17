import { defineStore } from 'pinia'

// US-GUIDE-01 BR-9：帮助中心抽屉的全局开关（顶栏常驻入口与工作台入口共用）。
// 永不消退：无关闭状态、无偏好存储，关闭仅收起本次抽屉。
export const useHelpStore = defineStore('help', {
  state: () => ({
    visible: false,
  }),
  actions: {
    open() {
      this.visible = true
    },
    close() {
      this.visible = false
    },
  },
})
