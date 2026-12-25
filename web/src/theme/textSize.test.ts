import { afterEach, expect, test, vi } from 'vitest';
import { followSystemTextSize, setTextSize, systemTextScale } from './textSize';

const root = document.documentElement;
const scale = () => root.style.getPropertyValue('--system-text-scale');

afterEach(() => {
  setTextSize('normal');
  root.removeAttribute('style');
});

test('only text above the default of iOS makes the app larger, up to twice the size', () => {
  expect(systemTextScale(17)).toBe(1);
  expect(systemTextScale(14)).toBe(1);
  expect(systemTextScale(NaN)).toBe(1);
  expect(systemTextScale(23)).toBeCloseTo(1.353);
  expect(systemTextScale(53)).toBe(2);
});

test('the system size is followed on iOS only, and again when the page comes back', () => {
  let size = '17px';
  vi.stubGlobal('CSS', { supports: () => false });
  followSystemTextSize();
  expect(scale()).toBe('');

  vi.stubGlobal('CSS', { supports: () => true });
  vi.spyOn(window, 'getComputedStyle').mockImplementation(
    () => ({ fontSize: size }) as CSSStyleDeclaration,
  );
  followSystemTextSize();
  expect(scale()).toBe('1');
  size = '34px';
  document.dispatchEvent(new Event('visibilitychange'));
  expect(scale()).toBe('2');
});

test('the choice is stored, and the default leaves nothing behind', () => {
  setTextSize('large');
  expect(root.dataset.textSize).toBe('large');
  expect(localStorage.getItem('textSize')).toBe('large');
  setTextSize('normal');
  expect(root.dataset.textSize).toBeUndefined();
  expect(localStorage.getItem('textSize')).toBeNull();
});
