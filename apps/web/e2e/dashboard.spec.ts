import { expect, test } from '@playwright/test';

import {
  checkResponsiveViews,
  controlResizeDelivery,
  expectChartsResized,
  inspectLayout,
} from './layout';

test('aligns desktop controls and serves the sidebar mark as the favicon', async ({
  page,
}) => {
  await page.setViewportSize({ width: 981, height: 900 });
  await page.goto('/#experiments');
  const configuration = page.getByRole('region', {
    name: 'Experiment Configuration',
  });
  const dimensions = configuration.getByRole('group', {
    name: 'Output dimensions',
  });
  const operation = configuration.getByRole('combobox', {
    name: 'Processing operation',
  });
  const controls = [
    configuration.getByRole('combobox', { name: 'Execution mode' }),
    configuration.getByRole('combobox', { name: 'Dataset', exact: true }),
    dimensions.getByLabel('Width (px)'),
    dimensions.getByLabel('Height (px)'),
    operation,
  ];
  const boxes = await Promise.all(
    controls.map((control) => control.boundingBox()),
  );
  const reference = boxes[0];
  if (!reference) throw new Error('The execution mode control is missing.');
  for (const box of boxes) {
    expect(box?.y).toBeCloseTo(reference.y);
    expect(box?.height).toBeCloseTo(reference.height);
  }
  expect(
    await operation
      .locator('.select-value')
      .evaluate((label) => label.scrollWidth <= label.clientWidth),
  ).toBe(true);
  await operation.click();
  await expect(page.getByRole('option')).toHaveText([
    'Resize + Grayscale',
    'Resize + RGB',
    'Resize + Gaussian Blur',
    'Resize + Edge Detection',
  ]);
  await page.keyboard.press('Escape');
  const favicon = await page.locator('link[rel="icon"]').getAttribute('href');
  if (!favicon) throw new Error('The favicon link is missing its asset URL.');
  await expect(page.locator('.brand-emblem')).toHaveAttribute('src', favicon);
  const iconResponse = await page.request.get(favicon);
  expect(iconResponse.ok()).toBe(true);
  expect(iconResponse.headers()['content-type']).toContain('image/svg+xml');
});

test('runs the real tiny 1/2/4/8-worker comparison and restores saved evidence', async ({
  page,
}, testInfo) => {
  const resize = await controlResizeDelivery(page);
  await page.goto('/#experiments');
  await expect(page.getByLabel('Dataset', { exact: true })).toHaveJSProperty(
    'value',
    'browser-test',
  );
  const configuration = page.getByRole('region', {
    name: 'Experiment Configuration',
  });
  await expect(
    configuration.getByRole('combobox', { name: 'Processing operation' }),
  ).toHaveJSProperty('value', 'resize-grayscale-v1');
  const plan = configuration.getByRole('region', { name: 'Run plan' });
  await expect(plan.locator('dd')).toHaveText([
    '8',
    '256 × 256 px',
    '1W · 2W · 4W · 8W',
    '20',
    '4',
  ]);
  const defaultPreset = page.getByRole('radio', { name: '1 / 2 / 4 / 8' });
  await expect(defaultPreset).toBeChecked();
  await defaultPreset.press('ArrowRight');
  await expect(
    page.getByRole('radio', { name: '1 / 2', exact: true }),
  ).toBeChecked();
  await expect(plan.locator('dd')).toHaveText([
    '8',
    '256 × 256 px',
    '1W · 2W',
    '10',
    '2',
  ]);
  await page.getByText('Custom', { exact: true }).click();
  await expect(
    page.getByRole('textbox', { name: 'Custom worker counts' }),
  ).toBeVisible();
  await expect(
    page.getByText(/up to 10 distinct counts from 1 to 16/u),
  ).toBeVisible();
  await page.getByText('1 / 2 / 4 / 8', { exact: true }).click();
  await expect(defaultPreset).toBeChecked();
  await expect(page.getByLabel('Width (px)')).toBeVisible();
  await expect(
    page.getByRole('checkbox', { name: /Compare with sequential execution/u }),
  ).toHaveAccessibleDescription(/A one-worker pool starts a separate process/u);
  await page.getByLabel('Width (px)').fill('4');
  await page.getByLabel('Height (px)').fill('3');
  const quick = page.getByRole('checkbox', { name: 'Quick test' });
  await expect(quick).not.toBeChecked();
  await expect(
    page.getByLabel('Measured repetitions per configuration'),
  ).toHaveAttribute('min', '5');
  await quick.check();
  await expect(
    page.getByLabel('Measured repetitions per configuration'),
  ).toHaveAttribute('min', '1');
  await page.getByLabel('Measured repetitions per configuration').fill('1');
  await expect(plan.locator('dd')).toHaveText([
    '8',
    '4 × 3 px',
    '1W · 2W · 4W · 8W',
    '4',
    '4',
  ]);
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
  await expect(page.getByText(/Quick test\. Use these results/)).toBeVisible();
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
  const history = page.getByRole('region', { name: 'Recorded experiments' });
  const search = history.getByPlaceholder('Search dataset name or run ID');
  await search.fill('OWSER-TE');
  await expect(
    history.getByRole('button', { name: /browser-test/ }).first(),
  ).toBeVisible();
  await search.fill('no-such-dataset');
  await expect(history.getByText(/No runs match/)).toBeVisible();
  await search.clear();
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
  await expect(
    page.getByRole('button', { name: 'Refresh diagnostics' }),
  ).toBeVisible();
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
