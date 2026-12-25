import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

/** `PORT` and `API_PORT` let several checkouts run side by side. */
const port = Number(process.env.PORT ?? 5173);
const api = `http://127.0.0.1:${process.env.API_PORT ?? 8000}`;

export default defineConfig({
  plugins: [react()],
  // Vite allows one development server per cache folder. The browser tests bring their own.
  cacheDir: process.env.VITE_CACHE_DIR,
  // Writes the licence notices of all bundled packages to dist/licenses.md.
  build: { license: { fileName: 'licenses.md' } },
  server: {
    port,
    strictPort: true,
    proxy: { '/api': api },
  },
  // Takes `strictPort` and `proxy` from `server`.
  preview: { port },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    setupFiles: ['src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
