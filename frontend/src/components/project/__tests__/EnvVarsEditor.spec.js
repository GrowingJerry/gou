import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import EnvVarsEditor from '@/components/project/EnvVarsEditor.vue'

enableAutoUnmount(afterEach)

const ENV = 'https://a.com'

const mountEditor = async () => {
  const wrapper = mount(EnvVarsEditor, {
    props: { environments: [ENV] },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) => wrapper.findAllComponents({ name: 'ElButton' })
  .find((button) => button.text() === text)

const rows = (wrapper) => wrapper.findAll('.env-var-row')
  .map((row) => row.findAll('input').map((input) => input.element.value))

describe('EnvVarsEditor 环境键值编辑', () => {
  it('添加变量与移除行保留其余键值，空环境显示提示', async () => {
    const wrapper = await mountEditor()
    wrapper.vm.fillEnvVars({ [ENV]: { HOST: '10.0.0.1' } })
    await flushPromises()
    expect(rows(wrapper)).toEqual([['HOST', '10.0.0.1']])

    await findBtn(wrapper, '添加变量').trigger('click')
    const secondRow = wrapper.findAll('.env-var-row')[1]
    await secondRow.findAll('input')[0].setValue('TOKEN')
    await secondRow.findAll('input')[1].setValue('abc')
    expect(rows(wrapper)).toEqual([['HOST', '10.0.0.1'], ['TOKEN', 'abc']])

    await wrapper.findAll('.env-var-row')[0].findAllComponents({ name: 'ElButton' })[0].trigger('click')
    expect(rows(wrapper)).toEqual([['TOKEN', 'abc']])
    expect(wrapper.vm.collectEnvVars()).toEqual({ [ENV]: { TOKEN: 'abc' } })

    await wrapper.setProps({ environments: [] })
    expect(wrapper.text()).toContain('先填写环境地址，再按环境配置键值')
  })

  it('移除分组只清该环境键值，不删除环境地址', async () => {
    const wrapper = await mountEditor()
    wrapper.vm.fillEnvVars({ [ENV]: { HOST: '10.0.0.1' } })
    await flushPromises()

    await findBtn(wrapper, '移除分组').trigger('click')

    expect(wrapper.props('environments')).toEqual([ENV])
    expect(wrapper.find('.env-vars-title').text()).toBe(ENV)
    expect(rows(wrapper)).toEqual([])
    expect(wrapper.vm.collectEnvVars()).toEqual({})
  })

  it('新键未填值时不提前裁剪，提交按现状序列化', async () => {
    const wrapper = await mountEditor()
    await findBtn(wrapper, '添加变量').trigger('click')
    await wrapper.find('.env-var-row input').setValue('EMPTY_VALUE')
    await flushPromises()

    expect(rows(wrapper)).toEqual([['EMPTY_VALUE', '']])
    expect(wrapper.vm.collectEnvVars()).toEqual({ [ENV]: { EMPTY_VALUE: '' } })
  })
})
