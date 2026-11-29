import { mkdir } from 'node:fs/promises'
import { expect, test } from '@playwright/test'
import type { Schema } from '../src/api'

const live = Boolean(process.env.ILFA_A10_URL)
const moment = '2026-11-24T10:00:00Z'
const taskFixture = (index: number): Schema<'Invitation'> => ({
  id: `00000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
  revision: 1,
  status: 'pending',
  patient: { id: '00000000-0000-4000-8000-000000000990', display_name: `Учебный пациент ${index}` },
  reason: {
    rule_id: 'last_visit', rule_version: 1, label: 'Общий контакт по последнему визиту',
    source: 'Состоявшийся визит', fact_date: '2026-01-03', due_date: '2026-07-02',
  },
  alternatives: [{
    rule_id: 'hygiene', rule_version: 1, label: 'Профгигиена',
    source: 'Справочник услуг', fact_date: '2026-01-02', due_date: '2026-07-01',
  }],
  consent: 'granted',
  booking_status: 'unknown',
  text: 'Здравствуйте! Предлагаем согласовать время планового визита.',
  blocks: [{ id: 'greeting', version: 1 }],
  channel: 'demo',
  can_approve: true,
  stop_reason: null,
  history: [{ status: 'pending', occurred_at: moment, reason: null }],
})

test('очередь, прямая ссылка, конфликт версии и история доставки', async ({ page }) => {
  test.skip(live, 'Конфликт версии имитируется синтетическими ответами.')
  const tasks = Array.from({ length: 11 }, (_, index) => taskFixture(index + 1))
  let task = taskFixture(11)
  let attempts = 0
  let reads = 0
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/api/v1/', '')
    const reply = (json: unknown, status = 200) => route.fulfill({ status, json })
    if (path === 'session') return reply({ role: 'operator', employee_id: 'local-operator', local_demo: true })
    if (path === 'overview') return reply({ snapshot: null })
    if (path === 'segments') return reply({ snapshot: null, items: [] })
    if (path === 'invitations') {
      const archive = url.searchParams.get('status') === 'history'
      const offset = Number(url.searchParams.get('offset'))
      const limit = Number(url.searchParams.get('limit'))
      const items = archive ? task.status === 'delivered' ? [task] : [] : task.status === 'delivered' ? tasks.slice(0, -1) : tasks
      return reply({ items: items.slice(offset, offset + limit), total: items.length, limit, offset })
    }
    if (path === `invitations/${task.id}`) {
      reads++
      return reply(task)
    }
    if (path === `invitations/${task.id}/approve`) {
      attempts++
      if (attempts === 1) {
        expect(request.postDataJSON()).toEqual({ revision: 1 })
        task = { ...task, revision: 2, text: 'Здравствуйте! Предлагаем обсудить дату планового визита.' }
        return reply({ error: { code: 'conflict', message: 'Черновик изменился. Проверьте актуальную версию.' } }, 409)
      }
      expect(request.postDataJSON()).toEqual({ revision: 2 })
      task = {
        ...task, can_approve: false, status: 'delivered',
        history: [...task.history, { status: 'accepted', occurred_at: moment, reason: null },
          { status: 'delivered', occurred_at: moment, reason: null }],
      }
      return reply({ ...task, status: 'queued', history: [] }, 202)
    }
    return reply({}, 404)
  })

  await page.setViewportSize({ width: 390, height: 850 })
  await page.goto('/#overview')
  await expect(page.getByText('Ожидают проверки · 11')).toBeVisible()
  await page.getByRole('button', { name: 'Далее', exact: true }).click()
  await expect(page.getByText('11–11 из 11')).toBeVisible()
  await page.getByRole('link', { name: 'Учебный пациент 11', exact: true }).click()
  const directLink = page.url()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Проверка приглашения' })).toBeFocused()
  await expect(page.getByText('Сведения о записи неизвестны')).toBeVisible()
  await expect(page.getByText(task.text, { exact: true })).toBeVisible()
  const gallery = process.env.ILFA_SCREENSHOTS_DIR
  if (gallery) await mkdir(gallery, { recursive: true })
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    const queue = page.getByRole('heading', { name: 'Приглашения на проверке' })
    if (width === 390) await expect(queue).toBeHidden()
    else await expect(queue).toBeVisible()
    if (gallery) await page.screenshot({ path: `${gallery}/invitation-${width}.png`, fullPage: true })
  }
  expect(attempts).toBe(0)

  const approve = page.getByRole('button', { name: 'Утвердить и отправить' })
  await approve.click()
  await expect(page.getByRole('alert')).toContainText('Черновик изменился')
  await expect(approve).toHaveCount(0)
  const readsBeforeRefresh = reads
  await page.getByRole('button', { name: 'Загрузить актуальный черновик' }).click()
  await expect(page.getByText(task.text, { exact: true })).toBeVisible()
  expect(reads).toBeGreaterThan(readsBeforeRefresh)
  await approve.click()
  await expect(page.getByText('Принято провайдером', { exact: true })).toBeVisible()
  await expect(page.getByText('Доставлено', { exact: true }).first()).toBeVisible()
  expect(attempts).toBe(2)
  await page.getByRole('link', { name: 'К очереди приглашений' }).click()
  await expect(page.getByText('Ожидают проверки · 10')).toBeVisible()
  await page.getByRole('link', { name: 'История приглашений' }).click()
  await expect(page.getByRole('link', { name: 'Учебный пациент 11' })).toBeVisible()
  await page.goto(directLink)
  await expect(page.getByText('Доставлено', { exact: true }).first()).toBeVisible()
  await expect(approve).toHaveCount(0)
})

test('приглашение проходит проверку и демо-доставку на локальном API', async ({ page }) => {
  const patient = process.env.ILFA_INVITATION_E2E_PATIENT
  test.skip(!live || !patient, 'Требуется отдельный синтетический стенд и имя записи ILFA_INVITATION_E2E_PATIENT.')
  await page.goto('/#overview')
  const signIn = page.getByRole('button', { name: 'Войти', exact: true })
  await expect(page.getByRole('heading', { name: 'Приглашения на проверке' }).or(signIn)).toBeVisible()
  if (await signIn.isVisible()) await signIn.click()
  await page.getByRole('link', { name: patient!, exact: true }).click()
  const directLink = page.url()
  await expect(page.getByRole('heading', { name: 'Проверка приглашения' })).toBeVisible()
  await expect(page.getByText('Действует', { exact: true })).toBeVisible()
  await expect(page.getByText('Принято провайдером', { exact: true })).toHaveCount(0)
  await page.getByText('Версии правила и блоков').click()
  await expect(page.getByText(/версия \d+/).first()).toBeVisible()
  await page.getByRole('button', { name: 'Утвердить и отправить' }).click()
  const history = page.getByRole('list').filter({ has: page.locator('time') })
  const outcome = history.getByText(/^(Доставлено|Ошибка отправки|Результат неизвестен)$/)
  await expect(outcome).toBeVisible()
  const status = await outcome.innerText()
  await page.goto(directLink)
  await expect(history.getByText(status, { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Утвердить и отправить' })).toHaveCount(0)
})
