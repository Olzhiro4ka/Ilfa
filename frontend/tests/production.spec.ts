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

test('администратор видит текущую и новую роль и версию модели перед изменением', async ({ page }) => {
  test.skip(process.env.ILFA_E2E_LIVE === '1', 'Использует синтетические ответы API')
  let role = 'operator'
  let active = 'v1'
  const employee = { id: 'fixture-employee', login: 'employee', role, blocked: false }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return route.fulfill({ json: { role: 'admin', production: true, employee_login: 'admin' } })
    if (path === '/api/v1/staff') return route.fulfill({ json: [{ ...employee, role }] })
    if (path === '/api/v1/staff/fixture-employee' && route.request().method() === 'PATCH') {
      role = route.request().postDataJSON().role
      return route.fulfill({ json: { ...employee, role } })
    }
    if (path === '/api/v1/models') return route.fulfill({ json: {
      active, versions: ['v1', 'v2'].map(version => ({ version, algorithm: 'CatBoost', trained_at: '2026-11-27T12:00:00Z' })),
    } })
    if (path === '/api/v1/models/v2/activate' && route.request().method() === 'POST') {
      active = 'v2'
      return route.fulfill({ json: { active } })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.setViewportSize({ width: 390, height: 900 })
  await page.goto('/#staff')
  const roles = page.getByLabel('Роль employee')
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('employee: Оператор → Наблюдатель')
    await dialog.dismiss()
  })
  await roles.selectOption('viewer')
  await expect(roles).toHaveValue('operator')
  expect(role).toBe('operator')
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('Оператор → Наблюдатель')
    await dialog.accept()
  })
  await roles.selectOption('viewer')
  await expect(roles).toHaveValue('viewer')
  expect(role).toBe('viewer')
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('Активная версия: v1. Сделать активной версию v2?')
    await dialog.accept()
  })
  await page.getByRole('button', { name: 'Активировать', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: 'v2' })).toContainText('Активна')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('мобильное меню открывает раздел и возвращает фокус в рабочую область', async ({ page }) => {
  test.skip(Boolean(process.env.ILFA_A10_URL), 'Проверяется навигация на синтетической сессии.')
  await page.route('**/api/v1/session', route => route.fulfill({ json: { role: 'viewer' } }))
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/#patients')
  const menu = page.getByRole('button', { name: 'Разделы' })
  await expect(menu).toHaveAttribute('aria-expanded', 'false')
  await menu.focus()
  await page.keyboard.press('Enter')
  const help = page.getByRole('link', { name: 'Настройки и помощь' })
  await help.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Настройки и помощь' })).toBeFocused()
  await expect(menu).toHaveAttribute('aria-expanded', 'false')
  await expect(help).toBeHidden()
})
