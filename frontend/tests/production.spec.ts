import { expect, test } from '@playwright/test'

test('рабочий вход, первичная смена пароля и журнал администратора', async ({ page }) => {
  test.skip(process.env.ILFA_E2E_LIVE === '1', 'Использует синтетические ответы рабочего API')
  let signedIn = false
  let passwordChangeRequired = true
  const employee = '00000000-0000-4000-8000-000000000001'
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1', '')
    if (path === '/session/mode') return route.fulfill({ json: { mode: 'staff' } })
    if (path === '/session') return signedIn
      ? route.fulfill({ json: {
        role: 'admin', production: true, employee_id: employee, employee_login: 'admin',
        password_change_required: passwordChangeRequired,
      } })
      : route.fulfill({ status: 401, json: {} })
    if (path === '/session/login') {
      signedIn = true
      return route.fulfill({ json: { password_change_required: passwordChangeRequired } })
    }
    if (path === '/session/password') {
      signedIn = false
      passwordChangeRequired = false
      return route.fulfill({ json: { signed_out: true } })
    }
    if (path === '/staff-audit') return route.fulfill({ json: [{
      id: 1, actor: employee, login: 'admin', action: 'staff.login', entity_id: employee,
      request_id: '00000000-0000-4000-8000-000000000002', occurred_at: '2026-11-27T12:00:00Z',
      result: 'success', details: {},
    }] })
    return route.fulfill({ status: 404, json: {} })
  })

  await page.goto('/#audit')
  await page.getByLabel('Логин').fill('admin')
  await page.getByLabel('Пароль', { exact: true }).fill('Synthetic temporary password')
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByRole('heading', { name: 'Задайте постоянный пароль' })).toBeVisible()
  await page.getByLabel('Временный пароль').fill('Synthetic temporary password')
  await page.getByLabel('Новый пароль', { exact: true }).fill('Synthetic permanent password')
  await page.getByLabel('Повторите новый пароль').fill('Synthetic permanent password')
  await page.getByRole('button', { name: 'Сохранить пароль и войти заново' }).click()
  await page.getByLabel('Логин').fill('admin')
  await page.getByLabel('Пароль', { exact: true }).fill('Synthetic permanent password')
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByRole('cell', { name: 'Вход', exact: true })).toBeVisible()
  await expect(page.getByRole('cell', { name: /15:00:00/ })).toBeVisible()
})
