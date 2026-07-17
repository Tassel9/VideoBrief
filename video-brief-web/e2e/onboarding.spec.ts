import { expect, test } from '@playwright/test'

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
