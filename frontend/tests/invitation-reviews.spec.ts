import { mkdir } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'
import type { Schema } from '../src/api'

const stand = process.env.ILFA_A10_URL
const queuePath = '/api/v1/invitation-reviews'
const patientId = '00000000-0000-4000-8000-000000000001'
const campaignId = '00000000-0000-4000-8000-000000000002'
const messageId = '00000000-0000-4000-8000-000000000003'
const syntheticReview: Schema<'InvitationReview'> = {
  patient_id: patientId,
  patient_name: 'Пациент Синтетический',
  last_visit_date: '2024-01-25',
  as_of_date: '2025-01-25',
  eligible_on: '2024-07-23',
  snapshot_version: '00000000-0000-4000-8000-000000000004',
  reason_code: 'LAPSED_AFTER_FIRST_VISIT',
  consent_granted: true,
  blocked_reason: null,
  review_token: 'a'.repeat(64),
  draft: {
    text: 'Добрый день! Приглашаем вас на повторный приём.',
    blocks: ['greeting', 'follow_up'],
    reason: 'Срок приглашения наступил после единственного визита.',
    template_version: 1,
  },
}

const queue = (page: Page) => page.getByRole('region', { name: 'Приглашения к проверке' })
const approve = (page: Page) => queue(page).getByRole('button', { name: 'Утвердить и отправить' })
const openFirst = (page: Page) => queue(page).getByRole('button', { name: 'Открыть первую задачу' })

test('состояния очереди, устаревший текст и журнал', async ({ page }) => {
  test.skip(Boolean(stand), 'Проверка переходов на детерминированных ответах.')
  let loadFailed = true
  let current = syntheticReview
  let queued = false
  let releaseApproval: () => void = () => {}
  const pendingApproval = new Promise<void>(resolve => { releaseApproval = resolve })
  const withoutConsent: Schema<'InvitationReview'> = {
    ...syntheticReview, patient_id: '00000000-0000-4000-8000-000000000005', patient_name: 'Пациент без согласия',
    review_token: null, consent_granted: false, blocked_reason: 'consent_required',
  }
  const withoutDraft: Schema<'InvitationReview'> = {
    ...syntheticReview, patient_id: '00000000-0000-4000-8000-000000000006', patient_name: 'Пациент без текста',
    review_token: null, draft: null, blocked_reason: 'draft_missing',
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return route.fulfill({ json: { role: 'operator', employee_id: 'local-operator', local_demo: true } })
    if (path === queuePath) {
      if (loadFailed) return route.fulfill({ status: 503, json: {} })
      const items = queued ? [] : [current, withoutConsent, withoutDraft]
      return route.fulfill({ json: { total: items.length, items, limit: 25, offset: 0 } })
    }
    if (path === `${queuePath}/${patientId}/approve-and-send`) {
      if (current === syntheticReview) {
        current = {
          ...syntheticReview, review_token: 'b'.repeat(64),
          draft: { ...syntheticReview.draft!, text: 'Обновлённый текст приглашения.' },
        }
        return route.fulfill({ status: 409, json: { code: 'invitation_review_stale', message: 'Черновик устарел' } })
      }
      expect(route.request().postDataJSON()).toEqual({ review_token: current.review_token })
      await pendingApproval
      queued = true
      return route.fulfill({
        status: 202, json: { campaign_id: campaignId, message_id: messageId, status: 'queued', provider: 'demo', is_demo: true },
      })
    }
    if (path.endsWith(`/messages/${messageId}/events`)) return route.fulfill({
      json: { items: [{ provider_event_id: 'demo-event', status: 'delivered', occurred_at: '2025-01-25T15:00:00Z' }] },
    })
    if (path.endsWith(`/campaigns/${campaignId}/messages`)) return route.fulfill({
      json: { items: [{ id: messageId, patient_id: patientId, status: 'delivered' }], total: 1 },
    })
    if (path.endsWith('/overview')) return route.fulfill({ json: { snapshot: null } })
    if (path.endsWith('/segments')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/imports')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/campaigns')) return route.fulfill({ json: [] })
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/#overview?invitations=a05')
  await expect(queue(page).getByRole('alert')).toBeVisible()
  loadFailed = false
  await queue(page).getByRole('button', { name: 'Обновить', exact: true }).click()
  await expect(queue(page).getByText('Задач в очереди 3')).toBeVisible()
  await queue(page).getByRole('button', { name: /Пациент без согласия/ }).click()
  await expect(approve(page)).toBeDisabled()
  await expect(queue(page).getByText(/Для отправки требуется действующее согласие/)).toBeVisible()
  await queue(page).getByRole('button', { name: /Пациент без текста/ }).click()
  await expect(approve(page)).toBeDisabled()
  await expect(queue(page).getByText(/Сервер пока не подготовил/)).toBeVisible()
  await queue(page).getByRole('button', { name: /Пациент Синтетический/ }).click()
  await expect(queue(page).getByRole('heading', { name: 'Пациент Синтетический' })).toBeFocused()
  await queue(page).getByText('Версии и дата среза').click()
  await expect(queue(page).getByText('Версия шаблона')).toBeVisible()
  await approve(page).click()
  await expect(queue(page).getByRole('alert')).toContainText('Черновик устарел')
  await expect(approve(page)).toBeDisabled()
  await queue(page).getByRole('button', { name: 'Обновить очередь' }).click()
  await expect(queue(page).getByText('Обновлённый текст приглашения.')).toBeVisible()
  await approve(page).click()
  await expect(queue(page).getByRole('button', { name: 'Передаём в очередь…' })).toBeDisabled()
  releaseApproval()
  await expect(queue(page).getByText('Сейчас нет приглашений для проверки.')).toBeVisible()
  await queue(page).getByRole('link', { name: 'Открыть в журнале' }).click()
  await expect(page).toHaveURL(new RegExp(`#messages\\?campaign=${campaignId}&message=${messageId}$`))
  await expect(page.getByRole('heading', { name: 'Статусы сообщений' })).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Доставлено', exact: true }).first()).toBeVisible()
})

test('реальный API: смена согласия, 409, отправка, журнал и роль наблюдателя', async ({ page, browser, baseURL }) => {
  test.skip(!stand || process.env.ILFA_INVITATION_LIVE !== '1', 'Нужна синтетическая очередь с хотя бы одним действующим согласием.')
  const origin = new URL(baseURL!).origin
  const headers = { Origin: origin }
  await page.goto('/#overview?invitations=a05')
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(openFirst(page)).toBeVisible()
  const list = await page.request.get(queuePath)
  expect(list.ok()).toBe(true)
  const { items } = await list.json() as Schema<'Page_InvitationReview_'>
  const selected = items[0]
  expect(selected?.review_token, 'Первая задача должна быть готова к утверждению').toBeTruthy()
  const gallery = process.env.ILFA_SCREENSHOTS_DIR
  if (gallery) {
    await mkdir(gallery, { recursive: true })
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 })
      await page.screenshot({ path: `${gallery}/queue-open-first-${width}.png` })
    }
  }
  await openFirst(page).focus()
  await page.keyboard.press('Enter')
  const detail = queue(page).getByRole('article')
  await expect(detail.getByRole('heading', { name: selected.patient_name })).toBeFocused()
  await expect(detail.getByText(selected.draft!.text)).toBeVisible()
  try {
    for (const theme of ['light', 'dark'] as const) {
      const toggle = page.getByRole('button', { name: 'Тёмная тема' })
      if (await toggle.getAttribute('aria-pressed') !== String(theme === 'dark')) await toggle.click()
      for (const width of [1440, 1024, 768, 390]) {
        await page.setViewportSize({ width, height: 900 })
        await expect(approve(page)).toBeVisible()
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
        if (gallery) await page.screenshot({ path: `${gallery}/queue-${theme}-${width}.png` })
      }
    }
    await page.addStyleTag({ content: 'html { font-size: 200% }' })
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  } finally {
    await page.reload()
    await openFirst(page).click()
  }
  const consentPath = `/api/v1/patients/${selected.patient_id}/messaging-consent`
  const consentVersion = async () => {
    const response = await page.request.get(`/api/v1/patients/${selected.patient_id}`)
    expect(response.ok()).toBe(true)
    return (await response.json() as Schema<'PatientDetail'>).consent_updated_at ?? null
  }
  const change = async (granted: boolean, expected_updated_at: string | null) => {
    const response = await page.request.put(consentPath, { headers, data: { granted, expected_updated_at } })
    expect(response.ok()).toBe(true)
  }
  await change(false, await consentVersion())
  await change(true, await consentVersion())
  const approvePath = `${queuePath}/${selected.patient_id}/approve-and-send`
  const staleResponse = page.waitForResponse(response => response.url().endsWith(approvePath))
  await approve(page).click()
  expect((await staleResponse).status()).toBe(409)
  await expect(queue(page).getByRole('alert')).toContainText('Черновик устарел')
  await queue(page).getByRole('button', { name: 'Обновить очередь' }).click()
  await expect(approve(page)).toBeEnabled()
  const queuedResponse = page.waitForResponse(response => response.url().endsWith(approvePath))
  await approve(page).click()
  expect((await queuedResponse).status()).toBe(202)
  const link = queue(page).getByRole('link', { name: 'Открыть в журнале' })
  await expect(link).toBeVisible()
  if (gallery) await page.screenshot({ path: `${gallery}/queue-receipt.png` })
  await link.click()
  await expect(page.getByRole('heading', { name: 'История событий' })).toBeFocused()
  const events = page.locator('section').filter({ has: page.getByRole('heading', { name: 'История событий' }) })
  await expect(events.getByRole('cell', { name: /^(Доставлено|Ошибка|Статус неизвестен)$/ }).first()).toBeVisible()
  if (gallery) {
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('heading', { name: 'Статусы сообщений' }).evaluate(heading => heading.scrollIntoView({ block: 'start' }))
    await page.screenshot({ path: `${gallery}/queue-journal.png` })
  }

  const viewerContext = await browser.newContext()
  try {
    const viewer = await viewerContext.newPage()
    await viewer.goto(`${origin}/#overview?invitations=a05`)
    await viewer.getByLabel('Учётная запись').selectOption('local-viewer')
    await viewer.getByRole('button', { name: 'Войти', exact: true }).click()
    await expect(queue(viewer).getByText('Очередь и отправка доступны сотрудникам клиники.')).toBeVisible()
    await expect(openFirst(viewer)).toHaveCount(0)
    expect((await viewer.request.get(`${origin}${queuePath}`)).status()).toBe(403)
    expect((await viewer.request.post(`${origin}${approvePath}`, {
      headers, data: { review_token: selected.review_token },
    })).status()).toBe(403)
  } finally {
    await viewerContext.close()
  }
})
