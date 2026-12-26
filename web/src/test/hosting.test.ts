import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { STYLE_URLS } from '../features/map/baseMap';

const vercel = JSON.parse(readFileSync('../vercel.json', 'utf8')) as {
  services: { web: { headers: { headers: { key: string; value: string }[] }[] } };
};
const policy = new Map(
  vercel.services.web.headers[0]?.headers
    .find(({ key }) => key === 'Content-Security-Policy')
    ?.value.split('; ')
    .map((directive) => {
      const [name = '', ...sources] = directive.split(' ');
      return [name, sources];
    }),
);

test('the content security policy allows the inline script of index.html', () => {
  const scripts = [...readFileSync('index.html', 'utf8').matchAll(/<script>(.*?)<\/script>/gs)];
  expect(scripts).toHaveLength(1);
  const hash = createHash('sha256')
    .update(scripts[0]?.[1] ?? '')
    .digest('base64');
  expect(policy.get('script-src')).toContain(`'sha256-${hash}'`);
});

test('the content security policy allows every base map', () => {
  for (const url of Object.values(STYLE_URLS).flatMap(Object.values<string>)) {
    expect(policy.get('connect-src')).toContain(new URL(url).origin);
  }
});
