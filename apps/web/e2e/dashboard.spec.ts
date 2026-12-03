import { expect, test } from '@playwright/test';

import {
  checkResponsiveViews,
  controlResizeDelivery,
  expectChartsResized,
  inspectLayout,
} from './layout';

test('runs the real tiny 1/2/4/8-worker comparison and restores saved evidence', async ({
  page,
}, testInfo) => {
  const resize = await controlResizeDelivery(page);
  await page.goto('/#experiments');
  await expect(page.getByLabel('Dataset', { exact: true })).toHaveJSProperty(
    'value',
    'browser-test',
  );
  await page.getByLabel('Width (px)').fill('4');
  await page.getByLabel('Height (px)').fill('3');
  await page.getByLabel('Tiny functional test', { exact: false }).check();
  await page.getByLabel('Measured repetitions per worker').fill('1');
  await page.getByRole('button', { name: /Run experiment/ }).click();
  await expect(page.getByRole('progressbar')).toBeVisible();
  await expect(page.getByText('COMPLETED', { exact: true })).toBeVisible({
    timeout: 90000,
  });
  await page.getByRole('link', { name: 'Compare', exact: true }).click();
  await expect(page.getByRole('table')).toBeVisible();
  await expect(page.locator('canvas')).toHaveCount(6);
  await expect(
    page.getByText('CPU (% of 1 core)', { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(/Tiny functional test\. These timings/),
  ).toBeVisible();
  await page.getByRole('link', { name: /View all worker results/ }).click();
  await expect(
    page.getByRole('heading', { name: 'All worker results', level: 1 }),
  ).toBeVisible();
  await expect(page.getByText('Benchmark v1', { exact: true })).toBeVisible();
  await expect(page.getByRole('rowheader')).toHaveText([
    '1W',
    '2W',
    '4W',
    '8W',
  ]);
  await page.getByRole('link', { name: /Back to Compare/ }).click();
  await page.getByRole('button', { name: '8 workers', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '8 workers', exact: true }),
  ).toHaveAttribute('aria-pressed', 'true');
  await page.reload();
  await expect(page.getByRole('table')).toBeVisible();
  await expect(page.locator('canvas')).toHaveCount(6);
  await expect(page.getByText('Loading charts…')).toHaveCount(0);
  await page.screenshot({
    path: testInfo.outputPath('real-tiny-comparison.png'),
    fullPage: true,
  });
  await testInfo.attach('capture-context', {
    body: JSON.stringify(
      {
        captured_at: new Date().toISOString(),
        state:
          'Completed real tiny functional benchmark; generated eight-image test-only dataset, 4x3 output, one repetition, not performance evidence.',
      },
      null,
      2,
    ),
    contentType: 'application/json',
  });
  await page.getByRole('link', { name: 'Overview', exact: true }).click();
  await expect(page.locator('canvas')).toHaveCount(2);
  await page.screenshot({
    path: testInfo.outputPath('real-tiny-overview.png'),
    fullPage: true,
  });
  await resize.hold();
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(page.getByRole('button', { name: /Navigation/ })).toBeVisible();
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  const heldLayout = await page.evaluate(inspectLayout);
  await testInfo.attach('held-chart-resize', {
    body: JSON.stringify(heldLayout, null, 2),
    contentType: 'application/json',
  });
  expect(overflow).toBe(false);
  for (const chart of heldLayout.charts)
    expect(chart.canvas.width).toBeLessThanOrEqual(chart.parent?.width ?? 0);
  await resize.release();
  await expectChartsResized(page);
  await page.getByRole('button', { name: /Navigation/ }).click();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: /Navigation/ })).toBeFocused();
  await page.getByRole('button', { name: /Navigation/ }).click();
  await page.getByRole('link', { name: 'History', exact: true }).click();
  await expect(
    page.getByRole('button', { name: /browser-test/ }).first(),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath('real-tiny-mobile-history.png'),
    fullPage: true,
  });
  await checkResponsiveViews(page, testInfo);
});
test('reports real read-only endpoint status from API Diagnostics', async ({
  page,
}) => {
  await page.goto('/#api');
  await expect(
    page.getByRole('heading', { name: 'API Diagnostics' }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Check endpoints' }).click();
  const table = page.getByRole('table', {
    name: 'Local HTTP endpoint diagnostics',
  });
  await expect(
    table.getByRole('row', { name: /Process liveness/ }),
  ).toContainText('Status: ok');
  await expect(
    table.getByRole('row', { name: /Dataset registry/ }),
  ).toContainText('registered');
  await expect(
    table.getByRole('row', { name: /Operational snapshots/ }),
  ).toContainText('live snapshots retained');
  await expect(
    table.getByRole('cell', { name: '200', exact: true }),
  ).toHaveCount(3);
});
