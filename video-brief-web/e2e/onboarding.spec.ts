import { readFileSync } from 'node:fs'
import { expect, test, type APIRequestContext } from '@playwright/test'

const fixture = Buffer.from(
  readFileSync(new URL('./fixtures/minimal-video.mp4.b64', import.meta.url), 'utf8').replace(/\s/g, ''),
  'base64'
)

async function registerByApi(request: APIRequestContext, phone: string, password: string) {
  const sendCode = await request.post('/api/user/send-code', { params: { phone } })
  expect(sendCode.ok()).toBe(true)
  const registration = await request.post('/api/user/register', {
    data: { phone, password, code: '123456' }
  })
  expect(registration.ok()).toBe(true)
  const login = await request.post('/api/user/login', { data: { phone, password } })
  expect(login.ok()).toBe(true)
  return (await login.json()).data as { accessToken: string; refreshToken: string }
}

test('first registration, login and real access-token refresh', async ({ page }) => {
  const suffix = String(Date.now()).slice(-8)
  const phone = `139${suffix}`
  const password = 'BrowserPass123!'

  await page.goto('/register')
  await page.getByLabel('手机号').fill(phone)
  await page.getByRole('button', { name: '发送验证码' }).click()
  await expect(page.getByText('本地测试验证码：123456')).toBeVisible()
  await page.getByLabel('验证码').fill('123456')
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '注册', exact: true }).click()

  await expect(page).toHaveURL(/\/login$/)
  await page.getByLabel('手机号').fill(phone)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(/\/$/)

  await page.waitForTimeout(6_000)
  await page.reload()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByText('上传并分析')).toBeVisible()
})

test('upload, refresh, terminal polling, cross-user authorization and checkpoint recovery', async ({ page }) => {
  test.setTimeout(120_000)
  const suffix = String(Date.now()).slice(-8)
  const phone = `138${suffix}`
  const password = 'FullFlowPass123!'
  let refreshRequests = 0
  let analysisStatusRequests = 0
  page.on('request', (request) => {
    if (request.url().includes('/api/user/refresh')) refreshRequests++
    if (/\/api\/videos\/\d+\/analyses\/\d+$/.test(new URL(request.url()).pathname)) {
      analysisStatusRequests++
    }
  })

  await registerByApi(page.request, phone, password)
  await page.goto('/login')
  await page.getByLabel('手机号').fill(phone)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(/\/$/)

  await page.waitForTimeout(6_000)
  await page.locator('input[type="file"]').setInputFiles({
    name: 'minimal-video.mp4',
    mimeType: 'video/mp4',
    buffer: fixture
  })
  await page.getByRole('button', { name: '上传并分析' }).click()
  await expect(page).toHaveURL(/\/videos\/\d+$/)
  expect(refreshRequests).toBeGreaterThanOrEqual(1)
  const videoId = Number(new URL(page.url()).pathname.split('/').pop())

  await page.getByRole('button', { name: '创建 V2 分析' }).click()
  await expect(page).toHaveURL(/runId=\d+/)
  const runId = Number(new URL(page.url()).searchParams.get('runId'))
  await expect(page.getByText('FAILED', { exact: true })).toBeVisible({ timeout: 45_000 })

  const failedRequestCount = analysisStatusRequests
  await page.waitForTimeout(5_000)
  expect(analysisStatusRequests).toBe(failedRequestCount)

  const otherPhone = `137${String(Date.now() + 1).slice(-8)}`
  const other = await registerByApi(page.request, otherPhone, password)
  const forbidden = await page.request.get(`/api/videos/${videoId}`, {
    headers: { Authorization: `Bearer ${other.accessToken}` }
  })
  expect(forbidden.status()).toBe(403)
  expect((await forbidden.json()).code).toBe(403)

  await page.getByRole('button', { name: '从 Checkpoint 恢复' }).click()
  await expect(page.getByText('SUCCESS', { exact: true })).toBeVisible({ timeout: 45_000 })
  await expect(page.getByRole('heading', { name: '概览' })).toBeVisible()
  expect(runId).toBeGreaterThan(0)

  await page.waitForTimeout(2_500)
  const successRequestCount = analysisStatusRequests
  await page.waitForTimeout(5_000)
  expect(analysisStatusRequests).toBe(successRequestCount)
})
