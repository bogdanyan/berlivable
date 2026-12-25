/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';

const css = readFileSync('src/theme/tokens.css', 'utf8');

type Rgb = [number, number, number];
type Tokens = Record<string, string>;

const blocks = [...css.matchAll(/(:root[^{]*)\{([^}]*)\}/g)].map(
  ([, selector = '', body = '']) => ({
    selector: selector.trim(),
    tokens: Object.fromEntries(
      [...body.matchAll(/([\w-]+):\s*([^;]+);/g)].map(([, key = '', value = '']) => [key, value]),
    ) as Tokens,
  }),
);
const [light, dark, chosenLight, chosenDark, moreContrast] = blocks.map(({ tokens }) => tokens) as [
  Tokens,
  Tokens,
  Tokens,
  Tokens,
  Tokens,
];

const rgb = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb;
const luminance = (color: Rgb) => {
  const [r, g, b] = color.map((value) => {
    const v = value / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  }) as Rgb;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a: Rgb, b: Rgb) => {
  const [low = 0, high = 0] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (high + 0.05) / (low + 0.05);
};
const tint = (color: Rgb, surface: Rgb, share: number) =>
  color.map((value, i) => value * share + (surface[i] ?? 0) * (1 - share)) as Rgb;

const SURFACES = ['--color-bg', '--color-surface', '--color-surface-high'];

test('a chosen theme has the same values as the system theme', () => {
  expect(blocks.map(({ selector }) => selector)).toEqual([
    ':root',
    ':root',
    ":root[data-theme='light']",
    ":root[data-theme='dark']",
    ':root,\n  :root[data-theme]',
  ]);
  expect(chosenDark).toEqual(dark);
  expect(light).toMatchObject(chosenLight);
  expect(Object.keys(chosenLight).sort()).toEqual(Object.keys(chosenDark).sort());
});

test.each([
  ['light', chosenLight],
  ['dark', chosenDark],
])('%s colours meet WCAG AA', (_name, tokens) => {
  const color = (name: string) => rgb(tokens[name] ?? '');
  const failures: string[] = [];
  const check = (name: string, on: Rgb, minimum: number, where: string) => {
    const ratio = contrast(color(name), on);
    if (ratio < minimum) failures.push(`${name} on ${where}: ${ratio.toFixed(2)}`);
  };
  const names = Object.keys(tokens);
  const status = names.filter((name) => name.startsWith('--status-'));
  for (const where of SURFACES) {
    const surface = color(where);
    for (const name of ['--color-text', '--color-text-muted', '--color-brand-red', ...status])
      if (!(name === '--color-brand-red' && tokens === chosenLight))
        check(name, surface, 4.5, where);
    check('--color-text-accent', surface, 4.5, where);
    for (const name of ['--color-focus', '--color-border-control']) check(name, surface, 3, where);
    // A tag icon sits on a wash of its own colour, a badge text on a stronger one.
    for (const name of names.filter((key) => key.startsWith('--tag-')))
      check(name, tint(color(name), surface, 0.16), 3, `${where} with wash`);
    for (const name of status)
      check(name, tint(color(name), surface, 0.15), 4.5, `${where} with wash`);
    if (where !== '--color-surface-high')
      check(
        '--color-text-accent',
        tint(color('--color-accent'), surface, 0.12),
        4.5,
        `${where} pill`,
      );
  }
  expect(contrast(rgb(light['--color-on-accent'] ?? ''), color('--color-accent'))).toBeGreaterThan(
    4.5,
  );
  expect(failures).toEqual([]);
});

test.each([
  ['light', chosenLight],
  ['dark', chosenDark],
])('more contrast strengthens borders and muted text (%s)', (_name, tokens) => {
  const color = (name: string) => rgb(tokens[name] ?? '');
  for (const [name, minimum] of [
    ['--color-text-muted', 7],
    ['--color-border', 3],
    ['--color-border-control', 4.5],
  ] as const) {
    const share = Number(/--color-text\) (\d+)%/.exec(moreContrast[name] ?? '')?.[1]) / 100;
    const mixed = tint(color('--color-text'), color('--color-bg'), share);
    for (const where of SURFACES) {
      const ratio = contrast(mixed, color(where));
      expect(ratio, `${name} on ${where}`).toBeGreaterThanOrEqual(minimum);
      expect(ratio, `${name} on ${where}`).toBeGreaterThan(contrast(color(name), color(where)));
    }
  }
});
