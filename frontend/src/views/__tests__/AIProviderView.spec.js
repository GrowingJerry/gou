import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import AIProviderView from '../settings/AIProviderView.vue'
import { getAIProviders, switchAIProvider } from '@/api/uiAuto'

vi.mock('@/api/uiAuto', () => ({
  getAIProviders: vi.fn(),
  switchAIProvider: vi.fn(),
}))

const PROVIDERS_RESP = {
  data: {
    providers: [
      { name: 'ollama', available: true, reason: '' },
      { name: 'openai_compat', available: false, reason: '未配置 AI_ONLINE_API_KEY' },
    ],
    current: {
      current_provider: 'ollama',
      model: 'qwen3:28b',
      base_url: 'http://127.0.0.1:11434',
      extra: {},
      updated_at: '2026-09-21T21:30:08.212051+08:00',
    },
  },
}

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/portal', component: { template: '<div>portal</div>' } },
    { path: '/settings/ai-provider', component: { template: '<div>s</div>' } },
  ],
})

const mountView = () => mount(AIProviderView, {
  global: { plugins: [testRouter, ElementPlus] },
})

describe('AIProviderView（AI Provider 设置页）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAIProviders.mockResolvedValue(PROVIDERS_RESP)
    switchAIProvider.mockResolvedValue({})
  })

  it('挂载后展示当前配置与各 Provider 可用性', async () => {
    const wrapper = mountView()
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('qwen3:28b')
    expect(text).toContain('http://127.0.0.1:11434')
    expect(text).toContain('ollama')
    expect(text).toContain('openai_compat')
    expect(text).toContain('未配置 AI_ONLINE_API_KEY')
  })

  it('Kimi Code 预设填充后提交：extra 带 temperature=1/max_tokens=16384', async () => {
    const wrapper = mountView()
    await flushPromises()
    const presetBtn = wrapper.findAll('button').find((b) => b.text().includes('Kimi Code'))
    await presetBtn.trigger('click')
    const submitBtn = wrapper.findAll('button').find((b) => b.text() === '确认切换')
    await submitBtn.trigger('click')
    await flushPromises()
    expect(switchAIProvider).toHaveBeenCalledWith({
      current_provider: 'openai_compat',
      model: 'kimi-for-coding',
      base_url: 'https://api.kimi.com/coding/v1',
      extra: { temperature: 1, max_tokens: 16384 },
    })
  })

  it('切回 Ollama 提交：extra 为空对象（保持配置行干净）', async () => {
    const wrapper = mountView()
    await flushPromises()
    const submitBtn = wrapper.findAll('button').find((b) => b.text() === '确认切换')
    await submitBtn.trigger('click')
    await flushPromises()
    expect(switchAIProvider).toHaveBeenCalledWith({
      current_provider: 'ollama',
      model: 'qwen3:28b',
      base_url: 'http://127.0.0.1:11434',
      extra: {},
    })
  })

  it('模型名为空时不发 PUT', async () => {
    const wrapper = mountView()
    await flushPromises()
    // 清空模型名（找到模型名输入框——placeholder 唯一）
    const modelInput = wrapper.find('input[placeholder*="qwen3"]')
    await modelInput.setValue('   ')
    const submitBtn = wrapper.findAll('button').find((b) => b.text() === '确认切换')
    await submitBtn.trigger('click')
    await flushPromises()
    expect(switchAIProvider).not.toHaveBeenCalled()
  })
})

describe('AIProviderView 去壳（US-NAV-01 B1）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAIProviders.mockResolvedValue(PROVIDERS_RESP)
  })

  it('可独立挂载：不渲染 旧壳 壳（无左菜单/顶栏）', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
    expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
    expect(wrapper.find('.ai-provider-page').exists()).toBe(true)
    expect(wrapper.text()).toContain('当前配置')
  })
})
