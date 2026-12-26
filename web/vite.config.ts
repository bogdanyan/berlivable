import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { defineConfig } from 'vitest/config';

/** `PORT` and `API_PORT` let several checkouts run side by side. */
const port = Number(process.env.PORT ?? 5173);
const api = `http://127.0.0.1:${process.env.API_PORT ?? 8000}`;

/**
 * The release being built, for example `0.9.1`. Vercel knows only the commit and fetches no tags, so
 * GitHub is asked. Without a release, or without an answer, it is the short commit.
 */
function appVersion(): string {
  const commit = process.env.VERCEL_GIT_COMMIT_SHA;
  if (!commit) return 'dev';
  try {
    const repository = 'https://github.com/bogdanyan/berlivable';
    const tags = execFileSync('git', ['ls-remote', '--tags', repository], {
      encoding: 'utf8',
      timeout: 15_000,
    });
    const line = tags.split('\n').find((entry) => entry.startsWith(commit));
    const version = line?.split('refs/tags/v')[1];
    if (version) return version;
  } catch (error) {
    console.warn('The release could not be looked up', error);
  }
  return commit.slice(0, 7);
}

/** The security headers of the public site, so that `make dev-readonly` shows what they block. */
function securityHeaders(): Record<string, string> {
  const { services } = JSON.parse(readFileSync('../vercel.json', 'utf8')) as {
    services: { web: { headers: { headers: { key: string; value: string }[] }[] } };
  };
  return Object.fromEntries(services.web.headers[0].headers.map(({ key, value }) => [key, value]));
}

/** The licence of a font must accompany it. */
const fontLicences = (): Plugin => ({
  name: 'font-licences',
  generateBundle() {
    for (const font of ['Fredoka', 'Inter']) {
      this.emitFile({
        type: 'asset',
        fileName: `fonts/${font}-OFL.txt`,
        source: readFileSync(`src/theme/fonts/${font}-OFL.txt`),
      });
    }
  },
});

/** Link previews need full addresses, and only Vercel knows the public one. */
const previewImage = (): Plugin => ({
  name: 'preview-image',
  transformIndexHtml() {
    const host = process.env.VERCEL_PROJECT_PRODUCTION_URL;
    if (!host) return [];
    const meta = (property: string, path: string) => ({
      tag: 'meta',
      attrs: { property, content: `https://${host}${path}` },
    });
    return [meta('og:url', '/'), meta('og:image', '/apple-touch-icon.png')];
  },
});

export default defineConfig(({ isPreview }) => ({
  plugins: [react(), fontLicences(), previewImage()],
  define: { 'import.meta.env.VITE_VERSION': JSON.stringify(appVersion()) },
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
  preview: { port, headers: isPreview ? securityHeaders() : undefined },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    setupFiles: ['src/test/setup.ts'],
    restoreMocks: true,
    unstubGlobals: true,
  },
}));
