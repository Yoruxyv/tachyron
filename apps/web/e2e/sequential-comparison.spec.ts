import { expect, test } from '@playwright/test';

import { parseHistoryDetail } from '../src/api/decode';

test('compares direct sequential and process-pool execution with verified outputs', async ({
  page,
  request,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/#experiments');
  await expect(page.getByLabel('Dataset', { exact: true })).toHaveJSProperty(
    'value',
    'browser-test',
  );
  await page.getByText('1 / 2', { exact: true }).click();
  await page.getByLabel('Width (px)').fill('16');
  await page.getByLabel('Height (px)').fill('12');
  await page.getByLabel('Quick test').check();
  await page.getByLabel('Measured repetitions per configuration').fill('1');
  await page.getByLabel('Compare with sequential execution').check();
  await expect(
    page.getByRole('region', { name: 'Run plan' }).locator('dd'),
  ).toHaveText(['8', '16 × 12 px', 'Sequential · 1W · 2W', '3', '3']);

  const responsePromise = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/jobs') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: /Run experiment/ }).click();
  const accepted = await responsePromise;
  expect(accepted.status()).toBe(202);
  expect(accepted.request().postDataJSON()).toMatchObject({
    include_sequential: true,
    worker_counts: [1, 2],
  });
  const { id } = (await accepted.json()) as { id: string };
  await expect(page.getByText('COMPLETED', { exact: true })).toBeVisible({
    timeout: 90000,
  });
  const saved = await request.get(`/api/benchmarks/${id}`, {
    headers: { 'X-Tachyron-Request': '1' },
  });
  expect(saved.ok()).toBe(true);
  const { job, result } = parseHistoryDetail(await saved.json());
  expect(job.total_batches).toBe(6);
  expect(result?.speedup_baseline).toBe('sequential');
  expect(result?.experiment.verification).toHaveLength(6);
  expect(
    result?.experiment.verification?.every(
      ({ parity }) =>
        parity?.verified === job.input_count && parity.issues.length === 0,
    ),
  ).toBe(true);

  await page.getByRole('link', { name: 'Compare', exact: true }).click();
  await expect(
    page.getByText(/Speedup uses the measured direct sequential mean/),
  ).toBeVisible();
  const table = page.getByRole('table', { name: /Measured metrics/ });
  await expect(table.getByRole('rowheader')).toHaveText([
    'Sequential',
    '1W',
    '2W',
  ]);
  const coverage = page.getByRole('region', { name: 'Output verification' });
  await expect(coverage).toContainText(
    'Sequential reference: 8 / 8 outputs checked.',
  );
  await expect(coverage).toContainText('40 / 40 planned comparisons matched.');
  const serial = table.getByRole('button', { name: 'Sequential' });
  await serial.click();
  await expect(serial).toHaveAttribute('aria-pressed', 'true');
  await expect(
    page
      .getByRole('group', { name: 'Inspect worker count' })
      .getByRole('button', { name: 'Seq. (Sequential)' }),
  ).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('canvas')).toHaveCount(6);
  await page.screenshot({
    path: testInfo.outputPath('sequential-compare.png'),
  });

  await page.getByRole('link', { name: /View all worker results/ }).click();
  await expect(
    page.getByRole('heading', { name: 'All worker results', level: 1 }),
  ).toBeVisible();
  await expect(page.getByText('Sequential comparison v3')).toBeVisible();
  await expect(table.getByRole('rowheader')).toHaveText([
    'Sequential',
    '1W',
    '2W',
  ]);
  await expect(page.locator('canvas')).toHaveCount(1);
  await coverage.getByText('Verification by batch').click();
  await expect(coverage.getByRole('row')).toHaveCount(7);
  await expect(coverage.getByText('Reference warm-up')).toBeVisible();
  const rawEvidence = page.getByRole('link', {
    name: /Open raw API evidence/u,
  });
  await page.screenshot({
    path: testInfo.outputPath('sequential-all-results.png'),
    fullPage: true,
  });

  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await expect
      .poll(async () => (await rawEvidence.boundingBox())?.height ?? 0)
      .toBeGreaterThanOrEqual(24);
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(width);
    await expect
      .poll(() =>
        coverage.getByRole('table').evaluate((table) => {
          const wrapper = table.parentElement;
          return wrapper ? wrapper.scrollWidth - wrapper.clientWidth : -1;
        }),
      )
      .toBe(0);
  }
  await page.screenshot({
    path: testInfo.outputPath('sequential-all-results-mobile.png'),
    fullPage: true,
  });
});
