import { defineConfig } from 'vite'

export default defineConfig({
  server: {
    proxy: {
      '/api/v1': { target: process.env.ILFA_API_PROXY ?? 'http://127.0.0.1:8000' },
    },
  },
})
