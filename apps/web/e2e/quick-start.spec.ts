import { expect, test } from '@playwright/test';

test.use({ storageState: { cookies: [], origins: [] } });

test('walks through empty workspace views without writing data or replacing the route', async ({
  page,
}) => {
  const writes: string[] = [];
  await page.route('**/api/**', async (route) => {
    if (route.request().method() !== 'GET')
      writes.push(route.request().method());
    await route.fulfill({ json: [] });
  });
  await page.goto('/#experiments');
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('heading')).toHaveText('Welcome to Tachyron');
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  await expect(dialog.getByRole('heading')).toHaveText('Read the overview');
  await page.keyboard.press('Shift+Tab');
  await expect(dialog.getByRole('button', { name: 'Next' })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(
    dialog.getByRole('button', { name: 'Skip', exact: true }),
  ).toBeFocused();
  await dialog.getByRole('button', { name: 'Back' }).click();
  await expect(dialog.getByRole('heading')).toHaveText('Welcome to Tachyron');
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();

  const titles = [
    'Read the overview',
    'Choose a dataset',
    'Choose an execution mode',
    'Set the image transformation',
    'Choose worker counts',
    'Review the benchmark plan',
    'Follow execution',
    'Compare measured results',
    'Find a previous experiment',
    'Check the local API',
  ];
  for (const [index, title] of titles.entries()) {
    await expect(dialog.getByRole('heading')).toHaveText(title);
    await expect(dialog.getByText(`Step ${index + 1} of 10`)).toBeVisible();
    await page.setViewportSize({
      width: [1440, 820, 320][index % 3] ?? 320,
      height: 700,
    });
    const panel = dialog.locator('.quick-start-card');
    await expect(panel).toBeInViewport({ ratio: 1 });
    await expect(page.locator('.quick-start-spotlight')).toBeVisible();
    await expect(page).toHaveURL(/#experiments$/u);
    await dialog
      .getByRole('button', { name: index === 9 ? 'Finish' : 'Next' })
      .click();
  }
  await expect(dialog).toHaveCount(0);
  expect(writes).toEqual([]);
  await page.reload();
  await expect(dialog).toHaveCount(0);
  await expect(
    page.getByRole('heading', { name: 'Experiments' }),
  ).toBeVisible();
});

test('remembers Skip and Escape, supports replay, and preserves an experiment draft', async ({
  page,
}) => {
  await page.goto('/#experiments');
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'Skip for now' }).click();
  await page.reload();
  await expect(dialog).toHaveCount(0);
  const replay = page.getByRole('button', { name: 'Quick Start', exact: true });
  const width = page.getByRole('spinbutton', { name: 'Width' });
  await width.fill('321');
  const mode = page.getByRole('combobox', { name: 'Execution mode' });
  await mode.click();
  await page.getByRole('option', { name: 'Manual', exact: true }).click();
  await replay.click();
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  await expect(dialog.getByRole('heading')).toHaveText('Read the overview');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(replay).toBeFocused();
  await expect(width).toHaveValue('321');
  await expect(mode).toHaveText('Manual');
  await replay.click();
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  for (let count = 0; count < 4; count++)
    await dialog.getByRole('button', { name: 'Next' }).click();
  await expect(dialog.getByRole('heading')).toHaveText('Choose worker counts');
  await expect(page.locator('.quick-start-spotlight')).toBeVisible();
  await dialog.getByRole('button', { name: 'Skip', exact: true }).click();
  await expect(replay).toBeFocused();
  await page.reload();
  await expect(dialog).toHaveCount(0);
});
