import { expect, test } from '@playwright/test';

const routes = [
  ['overview', 'local/overview', 'Overview'],
  ['experiments', 'local/experiments', 'Experiments'],
  ['compare', 'local/compare', 'Scaling comparison'],
  ['history', 'local/history', 'Benchmark history'],
  ['api', 'support/api', 'API Diagnostics'],
  ['distributed', 'cluster/overview', 'Distributed workspace'],
] as const;

for (const width of [1440, 390, 320]) {
  test(`opens the existing and grouped route links at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.goto('/');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(
      'Overview',
    );
    for (const [legacy, grouped, heading] of routes) {
      await page.evaluate((fragment) => {
        location.hash = fragment;
      }, grouped);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(heading);
      const current = page.locator('.desktop-navigation [aria-current="page"]');
      await expect(current).toHaveAttribute('href', `#${legacy}`);
      await expect(current).toHaveCSS('background-color', 'rgb(48, 48, 48)');
      await expect(current).toHaveCSS('box-shadow', 'none');
      await page.evaluate((fragment) => {
        location.hash = fragment;
      }, legacy);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(heading);
      const fits = await page
        .locator('#workspace-scroll')
        .evaluate((pane) => pane.scrollWidth <= pane.clientWidth);
      expect(fits, `${legacy} fits its scroll pane`).toBe(true);
    }
  });
}

test('keeps both scroll panes independent and preserves shared selections on Back', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 435 });
  await page.goto('/#experiments');
  const pane = page.locator('#workspace-scroll');
  const sidebar = page.locator('.sidebar');
  const dataset = page.getByRole('combobox', { name: 'Dataset', exact: true });
  const mode = page.getByRole('combobox', { name: 'Execution mode' });
  const scrollTop = (element: typeof pane) =>
    element.evaluate((node) => node.scrollTop);
  const sidebarBounds = await sidebar.boundingBox();
  await mode.click();
  await page.getByRole('option', { name: 'Manual', exact: true }).click();
  await dataset.click();
  await page.getByRole('option', { name: /^filter-test ·/u }).click();
  expect(await sidebar.boundingBox()).toEqual(sidebarBounds);

  await sidebar.hover();
  await page.mouse.wheel(0, 512);
  await expect.poll(() => scrollTop(sidebar)).toBeGreaterThan(0);
  const sidebarTop = await scrollTop(sidebar);
  const paneTop = await scrollTop(pane);
  await page.mouse.move(700, 300);
  await page.mouse.wheel(0, 270);
  await expect.poll(() => scrollTop(pane)).toBeGreaterThan(paneTop);
  expect(await scrollTop(sidebar)).toBe(sidebarTop);
  expect(await page.evaluate(() => window.scrollY)).toBe(0);

  const saved = await scrollTop(pane);
  await page.getByRole('link', { name: 'API Diagnostics' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused();
  await page.goBack();
  await expect.poll(() => scrollTop(pane)).toBe(saved);
  await expect(pane).toBeFocused();
  await expect(dataset).toHaveJSProperty('value', 'filter-test');
  await expect(mode).toHaveText('Manual');
  await page.keyboard.press('Home');
  await expect.poll(() => scrollTop(pane)).toBe(0);
  await page.goForward();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(
    'API Diagnostics',
  );
  await page.keyboard.press('Control+k');
  await expect(page.locator('#history-search')).toBeFocused();
});

test.describe('mobile shell', () => {
  test.use({
    hasTouch: true,
    isMobile: true,
    viewport: { width: 390, height: 700 },
  });

  test('isolates the menu, wraps keyboard focus, and restores it on close', async ({
    page,
  }) => {
    await page.goto('/#experiments');
    const pane = page.locator('#workspace-scroll');
    const menu = page.getByRole('dialog', { name: 'Navigation' });
    const trigger = page.getByRole('button', {
      name: 'Navigation',
      exact: true,
    });
    const position = () =>
      pane.evaluate((node) => ({
        top: node.scrollTop,
        y: node.getBoundingClientRect().y,
      }));
    await pane.evaluate((node) => {
      node.scrollTop = 130;
    });
    await expect.poll(async () => (await position()).top).toBeGreaterThan(0);
    const before = await position();
    await trigger.tap();
    await expect(menu.getByRole('link', { name: 'Experiments' })).toBeFocused();
    await expect(page.locator('.mobile-menu')).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(await position()).toEqual(before);
    const close = menu.getByRole('button', { name: 'Close navigation' });
    await close.focus();
    await page.keyboard.press('Shift+Tab');
    await expect(
      menu.getByRole('button', { name: 'Quick Start', exact: true }),
    ).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(close).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(trigger).toBeFocused();
    await expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(await position()).toEqual(before);
    await trigger.tap();
    await menu.getByRole('button', { name: 'Quick Start', exact: true }).tap();
    await page.getByRole('button', { name: 'Skip for now' }).click();
    await expect(trigger).toBeFocused();
    await trigger.tap();
    await menu.getByRole('link', { name: 'Distributed' }).press('Enter');
    await expect(
      page.getByRole('heading', { name: 'Distributed workspace', exact: true }),
    ).toBeFocused();
    await trigger.tap();
    await page.setViewportSize({ width: 1280, height: 700 });
    await expect(menu).toBeHidden();
    await expect(
      page.getByRole('link', { name: 'Distributed', exact: true }),
    ).toBeFocused();
  });
});
