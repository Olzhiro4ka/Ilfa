import { defineConfig } from '@playwright/test'

const stand = process.env.ILFA_A10_URL
const previewPort = Number(process.env.ILFA_PLAYWRIGHT_PORT ?? 4173)
const preview = `http://127.0.0.1:${previewPort}`
if (process.env.ILFA_E2E_LIVE === '1' && !stand) throw new Error('Укажите ILFA_A10_URL синтетического стенда.')

export default defineConfig({
  testDir: './tests',
  workers: 1,
  timeout: stand ? 180_000 : 30_000,
  expect: { timeout: stand ? 70_000 : 5_000 },
  use: {
    baseURL: stand ?? preview,
    storageState: process.env.ILFA_A10_STORAGE_STATE,
  },
  webServer: stand ? undefined : {
    command: `npm run build && npm exec vite preview -- --host 127.0.0.1 --port ${previewPort} --strictPort`,
    url: preview,
  },
})
