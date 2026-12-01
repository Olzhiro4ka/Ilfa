import { expect, test } from '@playwright/test'
import type { Schema } from '../src/api'

const id = '00000000-0000-4000-8000-000000000009'
const patient = {
  patient_id: id, surname: 'Учебный', given_name: 'Пациент',
  first_visit_date: '2026-11-01', last_visit_date: '2026-11-24',
  frequency: 2, monetary: '4500.00', recency_days: 0, memberships: [], possible_unfinished_stage: null,
} satisfies Schema<'Patient'>
const snapshot = {
  version: id, as_of_date: '2026-11-24', published_at: '2026-11-24T09:00:00Z',
  source_captured_at: '2026-11-24T08:00:00Z',
}
const detail = {
  ...patient, snapshot, contacts: [], messaging_consent: true,
  interval_visit_days: 2, typical_interval_days: 23,
  visits: {
    limit: 20, offset: 0, total: 1,
    items: [{
      id, visit_date: patient.last_visit_date, revenue: '4500.00',
      services: [{ name: 'Профилактический осмотр', doctor: 'Учебный Специалист' }],
    }],
  },
} satisfies Schema<'PatientDetail'>

test('поиск, переход в карточку и возврат к списку', async ({ page }) => {
  test.skip(Boolean(process.env.ILFA_A10_URL), 'Сценарий использует синтетические ответы API')
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname.replace('/api/v1/', '')
    if (path === 'session') return route.fulfill({ json: { employee_id: 'local-operator', role: 'operator' } })
    if (path === 'patients') return route.fulfill({
      json: { items: [patient], limit: 20, offset: 0, total: 1, snapshot },
    })
    if (path === `patients/${id}`) return route.fulfill({ json: detail })
    return route.fulfill({ status: 404, json: {} })
  })

  await page.goto('/#patients')
  await page.getByRole('searchbox').fill('Учебный')
  const filtered = page.waitForRequest(request => new URL(request.url()).searchParams.get('search') === 'Учебный')
  await page.getByRole('button', { name: 'Найти' }).click()
  await filtered
  await page.getByText('Учебный Пациент', { exact: true }).click()

  await expect(page).toHaveURL(new RegExp(`#patients\\?patient=${id}$`))
  await expect(page.getByRole('heading', { name: 'Карточка пациента', exact: true })).toBeFocused()
  await expect(page.getByRole('heading', { name: 'Учебный Пациент' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Список пациентов' })).toHaveCount(0)
  await page.getByText('Профилактический осмотр', { exact: true }).click()
  await expect(page.getByText('Учебный Специалист')).toBeVisible()

  await page.getByRole('link', { name: 'Назад к списку пациентов' }).click()
  await expect(page.getByRole('searchbox')).toHaveValue('Учебный')
  await page.goBack()
  await expect(page.getByRole('heading', { name: 'Учебный Пациент' })).toBeVisible()
  await page.setViewportSize({ width: 375, height: 800 })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Учебный Пациент' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'История визитов' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(375)

  await page.goto(`/#patients?patient=${id}&invitations=a05`)
  await page.getByRole('link', { name: 'Назад к приглашениям' }).click()
  await expect(page).toHaveURL(/#overview\?invitations=a05$/)
})
