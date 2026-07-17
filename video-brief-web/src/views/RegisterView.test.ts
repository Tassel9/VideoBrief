// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RegisterView from './RegisterView.vue'
import { api } from '../api'

const push = vi.fn()

vi.mock('vue-router', () => ({
  useRouter: () => ({ push })
}))

vi.mock('../api', () => ({
  api: {
    sendCode: vi.fn(),
    register: vi.fn()
  },
  errorMessage: (cause: unknown) => cause instanceof Error ? cause.message : '请求失败'
}))

function wrapper() {
  return mount(RegisterView, {
    global: { stubs: { RouterLink: true } }
  })
}

async function fillRegistrationForm(component: ReturnType<typeof wrapper>) {
  await component.get('input[autocomplete="tel"]').setValue('13912345678')
  await component.get('input[inputmode="numeric"]').setValue('123456')
  await component.get('input[type="password"]').setValue('BrowserPass123!')
}

describe('RegisterView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('completes registration and redirects to login', async () => {
    vi.mocked(api.register).mockResolvedValue(undefined)
    const component = wrapper()
    await fillRegistrationForm(component)

    await component.get('form').trigger('submit')
    await flushPromises()

    expect(api.register).toHaveBeenCalledWith('13912345678', 'BrowserPass123!', '123456')
    expect(push).toHaveBeenCalledWith('/login')
    component.unmount()
  })

  it('shows registration failure without redirecting', async () => {
    vi.mocked(api.register).mockRejectedValue(new Error('验证码错误'))
    const component = wrapper()
    await fillRegistrationForm(component)

    await component.get('form').trigger('submit')
    await flushPromises()

    expect(component.text()).toContain('验证码错误')
    expect(push).not.toHaveBeenCalled()
    component.unmount()
  })

  it('shows a local mock code only when the response contains one', async () => {
    vi.mocked(api.sendCode)
      .mockResolvedValueOnce({ mockCode: '123456' })
      .mockResolvedValueOnce({})
    const local = wrapper()
    await local.get('input[autocomplete="tel"]').setValue('13912345678')
    await local.get('button[type="button"]').trigger('click')
    await flushPromises()
    expect(local.text()).toContain('本地测试验证码：123456')
    local.unmount()

    const production = wrapper()
    await production.get('input[autocomplete="tel"]').setValue('13912345678')
    await production.get('button[type="button"]').trigger('click')
    await flushPromises()
    expect(production.text()).not.toContain('本地测试验证码')
    production.unmount()
  })
})
