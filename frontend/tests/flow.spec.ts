import { mkdir } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'
import { fileURLToPath } from 'node:url'
import type { Schema } from '../src/api'

const fixture = (name: string) => fileURLToPath(new URL(`../../tests/fixtures/synthetic/${name}`, import.meta.url))
const batchId = '00000000-0000-4000-8000-000000000001'
const campaignId = '00000000-0000-4000-8000-000000000002'
const patientId = '00000000-0000-4000-8000-000000000003'
const messageId = '00000000-0000-4000-8000-000000000004'
const moment = '2026-11-24T00:00:00Z'
const demo = { is_demo: true, provider: 'demo' }
const template = { id: 'demo', version: 1, allowed_slots: [], text: 'Приглашение на повторный визит', rendered_text: 'Приглашение на повторный визит' }

async function installFixtureApi(page: Page) {
  let created = false
  let uploads = 0
  let finalized = false
  let statusReads = 0
  let campaign: Schema<'CampaignView'> | undefined
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/api/v1/', '')
    const post = request.method() === 'POST'
    function reply(json: unknown, status = 200) {
      return route.fulfill({ status, json })
    }
    if (path === 'session') return reply({ role: 'operator', employee_id: 'local-operator', local_demo: true })
    if (path === 'invitation-reviews') return reply({ items: [], total: 0, limit: 25, offset: 0 })
    const done = finalized && statusReads > 1
    const progress: Schema<'Progress'> = {
      import_id: batchId, origin: 'api', created_at: moment, total: uploads,
      status: done ? 'completed_with_errors' : finalized ? 'processing' : 'uploading',
      analytics_state: done ? 'ready' : 'pending',
      pending: done ? 0 : uploads, imported: done ? 1 : 0, duplicate: done ? 1 : 0,
      rejected: done ? 1 : 0, needs_review: 0,
    }
    if (path === 'imports') {
      if (post) { created = true; return reply({ import_id: batchId }, 201) }
      return reply({ items: created ? [progress] : [], total: Number(created), limit: 20, offset: 0 })
    }
    if (path === `imports/${batchId}`) { if (finalized) statusReads++; return reply(progress) }
    if (path === `imports/${batchId}/files`) {
      if (post) {
        const payload = request.postDataBuffer()?.toString('latin1') ?? ''
        uploads += (payload.match(/name="files"; filename="/g) ?? []).length
        return reply([], 201)
      }
      return reply({ total: 3, limit: 20, offset: 0, items: [
        { file_id: batchId, status: 'imported', reason_code: null },
        { file_id: campaignId, status: 'duplicate', reason_code: null },
        { file_id: patientId, status: 'rejected', reason_code: 'XLS_CORRUPT' },
      ] })
    }
    if (path === `imports/${batchId}/finalize`) { finalized = true; return reply({ import_id: batchId }, 202) }
    if (path === `imports/${batchId}/report`) return reply({ counts: {}, reason_counts: { XLS_CORRUPT: 1 } })
    if (path === 'invitations') return reply({ items: [], total: 0, limit: 10, offset: 0 })
    if (path === 'patients') return reply({ items: [{ patient_id: patientId }] })
    if (path === 'campaigns') {
      if (!post) return reply(campaign ? [campaign] : [])
      campaign = {
        ...demo, id: campaignId, created_at: moment, status: 'draft', revision: 1, control_percent: 0,
        window_days: 30, scenario: 'lapsed-first-visit', approved_at: null, approved_by: null,
        snapshot_version: null, as_of_date: null, started_at: null, window_start: null, template: null,
      }
      return reply(campaign, 201)
    }
    if (path === `campaigns/${campaignId}`) return reply(campaign)
    if (campaign && path === `campaigns/${campaignId}/preview`) return reply({
      ...demo, version: batchId, as_of_date: '2026-11-24', template,
      review_token: 'a'.repeat(64), assignments: { treatment: 2, control: 0, excluded: 0 },
      reason_counts: {}, examples: [
        { patient_id: patientId, assignment: 'treatment', reason_code: 'LAPSED_AFTER_FIRST_VISIT', text: 'Здравствуйте, Анна!' },
        { patient_id: batchId, assignment: 'treatment', reason_code: 'LAPSED_AFTER_FIRST_VISIT', text: 'Здравствуйте, Ирина!' },
      ],
    } satisfies Schema<'Preview'>)
    if (path === `campaigns/${campaignId}/demo-test`) return reply({ ...demo, status: 'accepted', template })
    if (campaign && path === `campaigns/${campaignId}/approve`) {
      campaign = { ...campaign, status: 'approved', approved_at: moment, template }
      return reply(campaign)
    }
    if (campaign && path === `campaigns/${campaignId}/start`) {
      campaign = { ...campaign, status: 'completed', started_at: moment }
      return reply(campaign)
    }
    if (path === `campaigns/${campaignId}/messages`) {
      const status = url.searchParams.get('status')
      const items: Schema<'MessageView'>[] = status && status !== 'delivered'
        ? [] : [{ id: messageId, patient_id: patientId, status: 'delivered', skip_reason: null }]
      return reply({ ...demo, items, total: items.length } satisfies Schema<'MessageHistory'>)
    }
    if (path === `messages/${messageId}/events`) return reply({
      ...demo, items: [
        { provider_event_id: 'demo-1', status: 'accepted', occurred_at: moment, received_at: moment },
        { provider_event_id: 'demo-2', status: 'delivered', occurred_at: moment, received_at: moment },
      ],
    } satisfies Schema<'EventHistory'>)
    if (path === `campaigns/${campaignId}/results`) return reply({
      ...demo, campaign_id: campaignId, status: 'completed', window_start: '2026-11-24',
      window_end_exclusive: '2026-12-24', control_enabled: false, difference_pp: null,
      treatment: { assigned: 1, returned_patients: 0, visits: 0, return_rate_pct: '0.00' },
      control: { assigned: 0, returned_patients: 0, visits: 0, return_rate_pct: null },
      accepted: 1, delivered: 1, reach: 1, message_status_counts: { delivered: 1 },
      excluded_by_reason: {}, skipped_by_reason: {}, metric_label: 'Сценарный отчёт',
      economics: { basis: 'scenario', label: 'Сценарный результат', margin_per_visit: '0.00', cost: '0.00', scenario_net: '0.00' },
    } satisfies Schema<'CampaignResults'>)
    return reply({ error: { code: 'unexpected_test_request' } }, 404)
  })
}

const live = Boolean(process.env.ILFA_A10_URL)
test('импорт XLS, кампания, события сообщения и окно результата', async ({ page }) => {
  if (live) test.setTimeout(600_000)
  if (!live) await installFixtureApi(page)
  await page.goto('/#imports')
  if (live) await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await page.getByLabel('Файлы XLS').setInputFiles([
    fixture('normal.xls'), fixture('exact_duplicate.xls'), fixture('corrupted.xls'),
  ])
  await page.getByRole('button', { name: 'Загрузить и запустить импорт' }).click()
  const batch = page.getByRole('heading', { name: 'Состояние пачки' }).locator('..')
  await expect(batch.getByText('Готово', { exact: true })).toBeVisible({ timeout: live ? 240_000 : 5_000 })
  const report = page.getByRole('heading', { name: 'Отчёт по файлам' }).locator('..')
  await expect(report.getByText('Импортирован', { exact: true })).toBeVisible()
  await expect(report.getByText('Дубликат', { exact: true })).toBeVisible()
  await expect(report.getByText('Отклонён', { exact: true })).toBeVisible()
  if (live) {
    const downloaded = await page.evaluate(async () => {
      const imports = await (await fetch('/api/v1/imports')).json()
      return (await fetch(`/api/v1/imports/${imports.items[0].import_id}/report`)).json()
    })
    expect(downloaded.counts).toMatchObject({ imported: 1, duplicate: 1, rejected: 1 })
    expect(downloaded.reason_counts).toMatchObject({ XLS_CORRUPT: 1 })
  }


  let reviewedText: string | undefined
  if (live && process.env.ILFA_E2E_CLINICAL === '1') {
    await page.getByRole('link', { name: 'Пациенты и сегменты', exact: true }).click()
    await page.getByRole('link', { name: 'Тестовый Пациент', exact: true }).click()
    await page.getByRole('button', { name: 'Подготовить сообщение' }).click()
    await expect(page.getByText(/Вероятность возврата за 90 дней/)).toBeVisible()
    await expect(page.getByText('Повторный визит после первого приёма', { exact: true })).toBeVisible()
    reviewedText = (await page.locator('.message-text').innerText()).trim()
  }

  const campaigns = page.getByRole('link', { name: 'Рассылки', exact: true })
  await campaigns.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Рассылки', exact: true })).toBeFocused()
  const theme = page.getByRole('button', { name: 'Тёмная тема' })
  if (await theme.getAttribute('aria-pressed') === 'false') await theme.click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.reload()
  await expect(theme).toHaveAttribute('aria-pressed', 'true')
  await theme.click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
  await page.getByRole('button', { name: 'Новая рассылка' }).click()
  await page.getByRole('button', { name: 'Создать черновик' }).click()
  if (!live) {
    const close = page.getByRole('button', { name: 'К списку кампаний' })
    const campaignRow = page.getByRole('button', { name: 'Пригласить на повторный визит' })
    await close.click()
    await expect(page.getByRole('heading', { name: 'Список кампаний' })).toBeFocused()
    await campaignRow.press('Enter')
    await close.click()
    await expect(campaignRow).toBeFocused()
    await campaignRow.press('Enter')
  }
  await page.getByRole('button', { name: 'Рассчитать аудиторию и показать текст' }).click()
  await expect(page.getByText('Получат сообщение', { exact: true }).locator('..')).toContainText(live ? '1' : '2')
  await page.getByRole('button', { name: 'Проверить на тестовом получателе' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Тестовый результат' })).toContainText('Принято провайдером')
  const approve = page.getByRole('button', { name: 'Подтвердить аудиторию и текст' })
  await expect(approve).toBeDisabled()
  if (live) {
    if (reviewedText !== undefined) {
      await page.getByText('Тексты для получателей', { exact: true }).click()
      await expect(page.locator('details .message-preview .message-text')).toContainText(reviewedText)
    }
    const rejected = await page.evaluate(async () => {
      const campaign = (await (await fetch('/api/v1/campaigns')).json())[0]
      const path = `/api/v1/campaigns/${campaign.id}`
      const start = await fetch(`${path}/start`, { method: 'POST' })
      const queue = await (await fetch(`${path}/messages`)).json()
      return { status: start.status, total: queue.total }
    })
    expect(rejected).toEqual({ status: 409, total: 0 })
  }
  await page.getByRole('checkbox', { name: 'Состав аудитории и текст проверены' }).check()
  if (live) {
    await approve.click()
  } else {
    await page.getByText('Тексты для получателей', { exact: true }).click()
    const editor = page.getByRole('textbox', { name: 'Текст сообщения' })
    const search = page.getByRole('searchbox')
    await expect(editor).toHaveValue('Здравствуйте, Анна!')
    await editor.fill(' ')
    await expect(approve).toBeDisabled()
    await editor.fill('Анна, спасибо за визит!')
    await page.getByRole('button', { name: 'Далее', exact: true }).click()
    await expect(editor).toHaveValue('Здравствуйте, Ирина!')
    await page.getByRole('button', { name: 'Назад', exact: true }).click()
    await expect(editor).toHaveValue('Анна, спасибо за визит!')
    await search.fill('нет совпадений')
    await expect(page.getByText('Получатели не найдены.')).toBeVisible()
    await search.fill('анна')
    await expect(editor).toHaveValue('Анна, спасибо за визит!')
    await page.getByRole('checkbox', { name: 'Состав аудитории и текст проверены' }).check()
    const request = page.waitForRequest(req => req.url().endsWith('/approve') && req.method() === 'POST')
    await approve.click()
    expect((await request).postDataJSON().recipient_edits).toEqual({ [patientId]: 'Анна, спасибо за визит!' })
  }
  await page.getByRole('button', { name: 'Запустить деморассылку' }).click()
  await expect(page.getByRole('heading', { name: 'История отправок' })).toBeVisible()
  await expect(page.getByText('Демо-режим', { exact: true })).toBeVisible()
  const message = page.getByRole('row').filter({ has: page.getByRole('button', { name: /^События/ }) })
  await expect(message.getByRole('cell', { name: /^(Принято провайдером|Доставлено|Ошибка|Статус неизвестен)$/ })).toBeVisible()
  await message.getByRole('button', { name: /^События/ }).click()
  await expect(page.getByRole('heading', { name: 'История событий' })).toBeVisible()
  const events = page.getByRole('heading', { name: 'История событий' }).locator('..')
  await expect(events.getByRole('cell', { name: /^(Принято провайдером|Доставлено|Ошибка|Статус неизвестен)$/ }).first()).toBeVisible()
  if (!live) {
    await expect(events.getByRole('cell', { name: 'Принято провайдером', exact: true })).toBeVisible()
    await expect(events.getByRole('cell', { name: 'Доставлено', exact: true })).toBeVisible()
    await events.getByRole('button', { name: 'К сообщениям кампании' }).click()
    await expect(message.getByRole('button', { name: /^События/ })).toBeFocused()
    await page.getByLabel('Статус доставки').selectOption('accepted')
    await expect(message).toHaveCount(0)
  }
  const result = page.getByRole('heading', { name: 'Результаты кампании' }).locator('..')
  await expect(result.getByText('Принято провайдером')).toBeVisible()
  await expect(result.getByText('Доставлено', { exact: true }).first()).toBeVisible()
  await expect(result.getByText('Считаем повторные визиты с')).toBeVisible()
  await expect(result.getByRole('columnheader', { name: 'Визиты' })).toBeVisible()
  if (live) {
    const selected = await page.evaluate(async () => (await (await fetch('/api/v1/campaigns')).json())[0].id)
    const before = await page.evaluate(async id => (await (await fetch(`/api/v1/campaigns/${id}/results`)).json()).treatment, selected)
    expect(before.visits).toBe(0)
    await page.getByRole('link', { name: 'Данные и импорт', exact: true }).click()
    await page.getByLabel('Файлы XLS').setInputFiles(process.env.ILFA_A10_RETURN_XLS!)
    await page.getByRole('button', { name: 'Загрузить и запустить импорт' }).click()
    await expect(page.getByRole('heading', { name: 'Состояние пачки' }).locator('..').getByText('Готово', { exact: true })).toBeVisible({ timeout: 240_000 })
    await expect.poll(async () => page.evaluate(async id =>
      (await (await fetch(`/api/v1/campaigns/${id}/results`)).json()).treatment.visits, selected),
      { timeout: 70000 }).toBe(1)
    await page.goto(`/#messages?campaign=${selected}`)
    const updated = page.getByRole('heading', { name: 'Результаты кампании' }).locator('..')
    await expect(updated.getByRole('row', { name: 'Получатели 1 1 1 100.00' })).toBeVisible()
    await test.info().attach('campaign-results-after-return', {
      body: await page.screenshot({ fullPage: true }), contentType: 'image/png',
    })
    await page.reload()
    const after = await page.evaluate(async id => (await (await fetch(`/api/v1/campaigns/${id}/results`)).json()).treatment, selected)
    expect(after.returned_patients).toBe(1)
    await page.getByRole('link', { name: 'Пациенты и сегменты', exact: true }).click()
    await page.getByRole('link', { name: 'Тестовый Пациент', exact: true }).click()
    await expect(page.getByText('Начисления неизвестны', { exact: false })).toBeVisible()
  }

})

test('обзор сохраняет доступные данные при частичной ошибке 403', async ({ page }) => {
  test.skip(live, 'Проверка синтетического отказа выполняется локально.')
  await page.route('**/api/v1/session', route => route.fulfill({ json: { role: 'operator', local_demo: false } }))
  await page.route('**/api/v1/overview', route => route.fulfill({
    json: { snapshot: null }, status: 200,
  }))
  await page.route('**/api/v1/invitations?*', route => route.fulfill({
    json: { items: [], total: 0, limit: 10, offset: 0 },
  }))
  await page.route('**/api/v1/imports?*', route => route.fulfill({ json: { items: [] } }))
  await page.route('**/api/v1/campaigns?*', route => route.fulfill({ json: [] }))
  await page.route('**/api/v1/invitation-reviews?*', route => route.fulfill({ json: { items: [], total: 0, limit: 25, offset: 0 } }))
  await page.route('**/api/v1/segments?*', route => route.fulfill({
    json: { error: { code: 'forbidden' } }, status: 403, headers: { 'x-request-id': 'demo-request' },
  }))
  await page.goto('/')
  await expect(page.getByText('Загрузите данные для первого среза')).toBeVisible()
  await expect(page.getByRole('alert')).toContainText('403')
  await expect(page.getByRole('alert')).toContainText('demo-request')
})

test('два сотрудника редактируют общий черновик, наблюдатель получает 403', async ({ browser, baseURL }) => {
  test.skip(!live, 'Для проверки нужны реальные PostgreSQL и серверные сессии.')
  const first = await browser.newContext()
  const second = await browser.newContext()
  const viewer = await browser.newContext()
  try {
    const [a, b, readOnly] = await Promise.all([first.newPage(), second.newPage(), viewer.newPage()])
    const origin = new URL(baseURL!).origin
    const options = { headers: { Origin: origin } }
    await Promise.all([a, b, readOnly].map(page => page.goto(`${origin}/#campaigns`)))
    await b.getByLabel('Учётная запись').selectOption('local-colleague')
    await readOnly.getByLabel('Учётная запись').selectOption('local-viewer')
    await Promise.all([a, b, readOnly].map(page => page.getByRole('button', { name: 'Войти', exact: true }).click()))
    await expect(readOnly.getByRole('heading', { name: 'Список кампаний' })).toBeVisible()

    const rejected = await viewer.request.post(`${origin}/api/v1/campaigns`, {
      headers: { Origin: origin, 'X-Ilfa-Role': 'admin', 'X-Ilfa-User': 'local-operator' }, data: {},
    })
    expect(rejected.status()).toBe(403)
    expect((await viewer.request.get(`${origin}/api/v1/patients`, {
      headers: { 'X-Ilfa-Role': 'operator' },
    })).status()).toBe(403)

    const creationKey = crypto.randomUUID()
    const create = { ...options, data: { creation_key: creationKey, window_days: 30 } }
    const responses = await Promise.all([1, 2].map(() => first.request.post(`${origin}/api/v1/campaigns`, create)))
    expect(responses.map(response => response.status())).toEqual([201, 201])
    const created = await responses[0].json()
    expect((await responses[1].json()).id).toBe(created.id)
    const path = `${origin}/api/v1/campaigns/${created.id}`
    const url = `${origin}/#campaigns?campaign=${created.id}`
    await a.goto(url)
    await a.reload()
    await a.getByText('Настройки оценки', { exact: true }).click()
    const editor = a.getByRole('button', { name: 'Сохранить черновик' }).locator('..')
    await editor.getByLabel('Сколько дней после запуска считать повторные визиты').fill('45')

    const updated = await second.request.patch(path, { ...options,
      data: { expected_revision: created.revision, window_days: 60, control_percent: 5 },
    })
    expect(updated.status()).toBe(200)
    await expect(a.getByRole('alert').filter({ hasText: 'окно 60 дней' })).toBeVisible({ timeout: 10000 })
    await expect(editor.getByLabel('Сколько дней после запуска считать повторные визиты')).toHaveValue('45')
    expect((await first.request.patch(path, { ...options,
      data: { expected_revision: created.revision, window_days: 45 },
    })).status()).toBe(409)
    await a.getByRole('button', { name: 'Принять актуальную версию' }).click()
    await expect(editor.getByLabel('Сколько дней после запуска считать повторные визиты')).toHaveValue('60')

    await a.getByRole('button', { name: 'Выйти' }).click()
    await expect(a.getByRole('heading', { name: 'Вход в кабинет' })).toBeVisible()
    expect((await first.request.get(path)).status()).toBe(401)
    await a.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(a.getByText('Последняя правка', { exact: false })).toContainText('Сотрудник 2')
    expect((await second.request.get(path)).status()).toBe(200)
    await Promise.all([a, b].map(page => page.goto(`${origin}/#overview`)))
    await a.getByLabel('Группировка графиков').selectOption('daily')
    await expect(b.getByLabel('Группировка графиков')).toHaveValue('monthly')
    await a.reload()
    await expect(a.getByLabel('Группировка графиков')).toHaveValue('daily')
    await a.getByRole('button', { name: 'Выйти' }).click()
    await a.getByLabel('Учётная запись').selectOption('local-colleague')
    await a.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(a.getByLabel('Группировка графиков')).toHaveValue('monthly')
  } finally {
    await Promise.all([first.close(), second.close(), viewer.close()])
  }
})

test('рабочие экраны в четырёх размерах и недоступный сервер', async ({ page }) => {
  test.skip(!live, 'Снимки делаются на изолированном синтетическом стенде.')
  await page.goto('/')
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Обзор', exact: true })).toBeVisible()
  const campaign = await page.evaluate(async () => {
    const data = await (await fetch('/api/v1/campaigns')).json()
    return data.find((item: { started_at: string | null }) => item.started_at).id
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'К содержимому' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'Обзор', exact: true })).toBeFocused()
  const gallery = process.env.ILFA_SCREENSHOTS_DIR
  if (gallery) await mkdir(gallery, { recursive: true })
  const screens = [
    ['overview', 'Обзор', 'Результат недавней рассылки'],
    ['imports', 'Данные и импорт', 'Завершено с ошибками'],
    ['patients', 'Пациенты и сегменты', 'Последний визит'],
    ['campaigns', 'Рассылки', 'Черновик'],
    [`messages?campaign=${campaign}`, 'История отправок', 'Доля возврата, %'],
    ['help', 'Настройки и помощь', 'Первый рабочий цикл'],
  ] as const
  for (const theme of ['light', 'dark']) {
    const toggle = page.getByRole('button', { name: 'Тёмная тема' })
    if (await toggle.getAttribute('aria-pressed') !== String(theme === 'dark')) await toggle.click()
    for (const width of [1440, 1024, 768, 390]) {
      await page.setViewportSize({ width, height: 900 })
      for (const [hash, heading, landmark] of screens) {
        await page.goto(`/#${hash}`)
        await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible()
        await expect(page.getByText(landmark, { exact: true }).first()).toBeVisible()
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
        if (gallery) await page.screenshot({ path: `${gallery}/${hash.split('?')[0]}-${theme}-${width}.png` })
      }
    }
  }
  await page.route('**/api/v1/session', route => route.abort('connectionfailed'))
  await page.goto('/')
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Связь с API прервалась')
  await expect(page.getByRole('heading', { name: 'Загрузите данные для первого среза' })).toHaveCount(0)
})

test('обзор сворачивает длинную таблицу и переключает страницы по 25 или 50 строк', async ({ page }) => {
  test.skip(live, 'Длинная таблица проверяется на синтетическом ответе.')
  await installFixtureApi(page)
  await page.route('**/api/v1/overview', route => route.fulfill({ json: {
    snapshot: { as_of_date: '2026-11-24' },
    visit_count: 60, patient_count: 60, revenue: '60.00',
    visits_daily: [], visits_monthly: [
      { month: '2026-10-01', visit_count: 12, revenue: '120.00' },
      { month: '2026-11-01', visit_count: 48, revenue: '480.00' },
    ], ltv_cohorts: [],
    service_revenue: Array.from({ length: 60 }, (_, index) => ({
      service_name: `Услуга ${index + 1}`, quantity: '1', revenue: '1.00',
    })),
  } }))
  await page.goto('/#overview')
  const plot = page.getByRole('group', { name: /Визиты по времени/ })
  const readout = page.locator('.panel').filter({ has: plot }).locator('.chart-readout')
  await plot.focus()
  await plot.press('ArrowRight')
  await expect(readout).toContainText('2026-10')
  await plot.press('ArrowRight')
  await expect(readout).toContainText('48')
  await plot.locator('circle').first().hover()
  await expect(readout).toContainText('12')

  const section = page.locator('details').filter({ hasText: 'Выручка по услугам' })
  await expect(section.getByRole('table')).toBeHidden()
  await section.locator('summary').click()
  await expect(section.getByRole('row')).toHaveCount(26)
  await section.getByRole('button', { name: 'Далее' }).click()
  await expect(section.getByRole('cell', { name: 'Услуга 26', exact: true })).toBeVisible()
  await section.getByLabel('Строк на странице').selectOption('50')
  await expect(section.getByRole('row')).toHaveCount(51)
  await section.getByRole('button', { name: 'Далее' }).click()
  await expect(section.getByRole('row')).toHaveCount(11)
  await expect(section.getByRole('button', { name: 'Далее' })).toBeDisabled()
})
