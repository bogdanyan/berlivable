import { expect, expectAccessible, test } from './fixtures';

const MESSAGE = 'Wird in künftigen Versionen unterstützt';
const TRUSTED = 'Vertrauenswürdige Orte';

for (const [width, height] of [
  [390, 844],
  [1440, 900],
] as const) {
  test(`Trusted places only says that it is not supported yet (${width})`, async ({ page }) => {
    const searches: string[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/utilities/search')) searches.push(request.postData() ?? '');
    });
    await page.setViewportSize({ width, height });

    await page.goto('/map?flags=accessible,trusted');
    const pill = page.getByRole('button', { name: TRUSTED });
    await pill.click();
    await expect(page.getByText(MESSAGE)).toBeVisible();
    await expect(pill).toHaveAttribute('aria-pressed', 'false');

    await page.goto('/filters?flags=accessible,trusted');
    await page.getByText(TRUSTED).click();
    await expect(page.getByText(MESSAGE)).toBeVisible();
    await expect(page.getByRole('switch', { name: TRUSTED })).not.toBeChecked();
    await expectAccessible(page);
    // Playwright refuses to click a button that the message covers.
    await page.getByRole('button', { name: 'Zurücksetzen' }).click({ trial: true });
    await page.getByRole('button', { name: 'Anwenden' }).click();
    await expect(page).toHaveURL('/?flags=accessible');
    await expect.poll(() => searches.length).toBeGreaterThan(0);
    expect(searches.join()).not.toContain('is_trusted');
  });
}
