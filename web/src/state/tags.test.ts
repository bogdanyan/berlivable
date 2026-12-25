import { expect, test } from 'vitest';
import { i18n } from '../i18n';
import fixture from '../test/fixtures/tags.json';
import { TAGS, tagLabel, tagStyle } from './tags';

const t = (key: string) => i18n.t(key);

test('every tag the API sends has its own style and label', () => {
  expect(TAGS.map((tag) => tag.name).sort()).toEqual(fixture.items.map((tag) => tag.name).sort());
  for (const { name, labelKey, actionKey } of TAGS) {
    expect(i18n.exists(labelKey ?? ''), name).toBe(true);
    expect(i18n.exists(actionKey ?? ''), name).toBe(true);
  }
  expect(tagLabel('drinking_water', t)).toBe('Drinking water');
});

test('an unknown tag gets a neutral style and a readable label', () => {
  expect(tagStyle('book_exchange').color).toBe('--tag-other');
  expect(tagLabel('book_exchange', t)).toBe('Book exchange');
});
