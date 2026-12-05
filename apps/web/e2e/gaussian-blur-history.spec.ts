import { createHash } from 'node:crypto';
import { writeFile } from 'node:fs/promises';

import { expect, test, type Page, type Response } from '@playwright/test';

import {
  defaultOperation,
  operationLabels,
  type ProcessingOperation,
} from '@/api/contracts';
import { array, object, parseHistoryDetail, parseJob } from '@/api/decode';
import { parseOperation } from '@/api/operations';

const input = { dataset_id: 'filter-test', width: 5, height: 3 };
const headers = { 'X-Tachyron-Request': '1' };
// The source has red and green impulses on a blue plane. The blur and edge
// references were calculated independently in the backend filter fixtures.
const pixels = {
  'resize-grayscale-v1': '520606060606069b06060606060606',
  'resize-rgb-v1':
    'ff0032000032000032000032000032' +
    '00003200003200ff32000032000032' +
    '000032000032000032000032000032',
  'resize-gaussian-blur-v1':
    '310c32260d32180e320c0d32050c32' +
    '290c32200d32140e320a0d32040c32' +
    '200c321a0d32100e32080d32030c32',
  'resize-edge-detection-v1': '52060606060600ff00060606060606',
} satisfies Record<ProcessingOperation, string>;
const operations = [
  defaultOperation,
  'resize-rgb-v1',
  'resize-gaussian-blur-v1',
  'resize-edge-detection-v1',
] as const;

function selectControl(page: Page, name: string) {
  return page.getByRole('combobox', { name, exact: true });
}

async function selectOption(page: Page, name: string, option: string | RegExp) {
  await selectControl(page, name).click();
  await page.getByRole('option', { name: option, exact: true }).click();
}

async function dimensions(page: Page, width: number, height: number) {
  await page.getByLabel('Width (px)').fill(String(width));
  await page.getByLabel('Height (px)').fill(String(height));
}

function submit(page: Page, path: string, name: string | RegExp, status = 202) {
  return Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().endsWith(path) && response.request().method() === 'POST',
    ),
    page.getByRole('button', { name }).click(),
  ]).then(([response]) => {
    expect(response.status()).toBe(status);
    return response;
  });
}

function digest(operation: ProcessingOperation) {
  const image = createHash('sha256')
    .update(Buffer.from(pixels[operation], 'hex'))
    .digest('hex');
  return createHash('sha256').update(image.repeat(2), 'ascii').digest('hex');
}

async function parseAdmission(response: Response) {
  const runId = response.headers().location?.split('/').at(-1);
  if (!runId) throw new Error('The admitted operation is missing its run ID.');
  return parseOperation(await response.json(), runId, null);
}

function waitForAttachment(page: Page, runId: string) {
  return page.waitForResponse(
    (response) =>
      response.request().method() === 'GET' &&
      new URL(response.url()).pathname === `/api/operations/${runId}`,
  );
}

test('runs all four Benchmark operations and compares persisted exact-pixel evidence', async ({
  page,
  request,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 950 });
  await page.goto('/#experiments');
  const selector = selectControl(page, 'Processing operation');
  await expect(selector).toHaveJSProperty('value', defaultOperation);
  await selectOption(page, 'Dataset', /filter-test/u);
  await dimensions(page, input.width, input.height);
  await page.getByText('1 / 2', { exact: true }).click();
  await page.getByLabel('Quick test').check();
  await page.getByLabel('Measured repetitions per configuration').fill('1');
  await page.getByLabel('Compare with sequential execution').check();

  await selector.press('Enter');
  await expect(page.getByRole('option')).toHaveText(
    operations.map((operation) => operationLabels[operation]),
  );
  await page.screenshot({
    path: testInfo.outputPath('benchmark-dropdown.png'),
  });
  await selector.press('Escape');
  const saved: { id: string; operation: ProcessingOperation }[] = [];
  for (const operation of operations) {
    await selectOption(
      page,
      'Processing operation',
      operationLabels[operation],
    );
    const accepted = await submit(page, '/api/jobs', /Run experiment/u);
    expect(accepted.request().postDataJSON()).toMatchObject({
      ...input,
      operation,
      worker_counts: [1, 2],
    });
    const job = parseJob(await accepted.json());
    const progress = page.getByRole('region', { name: 'Job execution' });
    await expect(progress).toContainText(operationLabels[operation]);
    await expect(progress.getByText('COMPLETED', { exact: true })).toBeVisible({
      timeout: 60000,
    });

    const response = await request.get(`/api/benchmarks/${job.id}`);
    expect(response.ok()).toBe(true);
    const raw: unknown = await response.json();
    expect(parseHistoryDetail(raw).job.request.operation).toBe(operation);
    const experiment = object(object(object(raw).result).experiment);
    expect(experiment.context).toMatchObject({
      pipeline: operation,
      transform: { width: 5, height: 3, output_format: 'PNG' },
    });
    const records = array(experiment.records, object);
    expect(records).toHaveLength(6);
    for (const record of records) {
      expect(record.parity).toMatchObject({
        verified: 2,
        issues: [],
        unexpected_output: false,
        pixels_sha256: digest(operation),
      });
    }
    await writeFile(
      testInfo.outputPath(`${operation}-benchmark.json`),
      await response.body(),
    );
    saved.push({ id: job.id, operation });
  }

  await page.goto('/#history');
  for (const { id, operation } of saved) {
    await page
      .getByRole('button', { name: new RegExp(id.slice(0, 8), 'u') })
      .click();
    await expect(page.locator('.history-inspector')).toContainText(
      operationLabels[operation],
    );
    await expect(
      page.getByRole('link', { name: /Open raw API evidence JSON/u }),
    ).toHaveAttribute('href', `/api/benchmarks/${id}`);
  }
  await page.screenshot({ path: testInfo.outputPath('mixed-history.png') });
  for (const { id, operation } of saved) {
    await page.goto(`/#compare?experiment=${id}`);
    await expect(page.locator('.results-toolbar')).toContainText(
      operationLabels[operation],
    );
  }
  await page.screenshot({ path: testInfo.outputPath('edge-comparison.png') });
});

test('runs all four Manual operations, then reattaches and exports the actual admitted operation', async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/#experiments');
  await selectOption(page, 'Execution mode', 'Manual');
  await selectOption(page, 'Dataset', /filter-test/u);
  await dimensions(page, input.width, input.height);
  await selectOption(page, 'Worker count', '2 workers');
  const selector = selectControl(page, 'Processing operation');
  await expect(selector).toHaveJSProperty('value', defaultOperation);
  await selector.press('Home');
  await selector.press('End');
  await expect(
    page.getByRole('option', {
      name: operationLabels['resize-edge-detection-v1'],
    }),
  ).toHaveAttribute('data-highlighted', 'true');
  await page.screenshot({
    path: testInfo.outputPath('manual-dropdown-mobile.png'),
  });
  await selector.press('Enter');
  await expect(selector).toBeFocused();
  await expect(selector).toHaveAccessibleDescription(/outer border/u);
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);

  const monitor = page.getByRole('region', { name: 'Live Worker Monitor' });
  let runId = '';
  for (const operation of operations) {
    await selectOption(
      page,
      'Processing operation',
      operationLabels[operation],
    );
    const accepted = await submit(page, '/api/operations', 'Start manual run');
    expect(accepted.request().postDataJSON()).toEqual({
      ...input,
      operation,
      workers: 2,
      mode: 'manual',
    });
    const admitted = await parseAdmission(accepted);
    runId = admitted.run_id;
    expect(admitted.operation).toBe(operation);
    await expect(monitor).toContainText(runId.slice(0, 8));
    await expect(monitor).toContainText('Terminal snapshot · Completed');
    await expect(monitor).toContainText(operationLabels[operation]);
    const result = await page.request.get(`/api/operations/${runId}`, {
      headers,
    });
    expect(result.ok()).toBe(true);
    const terminal = parseOperation(await result.json(), runId, null);
    expect(terminal.progress).toMatchObject({ succeeded: 2, failed: 0 });
    await writeFile(
      testInfo.outputPath(`${operation}-manual.json`),
      await result.body(),
    );
  }

  await page.reload();
  await expect(selector).toHaveJSProperty('value', defaultOperation);
  await expect(monitor).toContainText(
    operationLabels['resize-edge-detection-v1'],
  );
  await monitor.getByRole('button', { name: 'Detach' }).click();
  await monitor.getByRole('button', { name: 'Browse retained runs' }).click();
  const retained = selectControl(page, 'Retained operational run');
  await retained.scrollIntoViewIfNeeded();
  await retained.focus();
  const queuedScroll = await page.evaluateHandle(() => new Event('scroll'));
  await page.keyboard.press('Home');
  await expect(
    monitor.getByRole('option', { name: new RegExp(runId.slice(0, 8), 'u') }),
  ).toHaveAttribute('data-highlighted', 'true');
  // Deliver a scroll created before opening after the active option is shown.
  await queuedScroll.evaluate((event) => document.dispatchEvent(event));
  await queuedScroll.dispose();
  await expect(retained).toBeFocused();
  await expect(retained).toHaveAttribute('aria-expanded', 'true');
  const [attachment] = await Promise.all([
    waitForAttachment(page, runId),
    page.keyboard.press('Enter'),
  ]);
  expect(attachment.ok()).toBe(true);
  expect(parseOperation(await attachment.json(), runId, null).operation).toBe(
    'resize-edge-detection-v1',
  );
  await expect(retained).toHaveJSProperty('value', runId);
  await expect(monitor.getByText(runId, { exact: true })).toBeVisible();
  await expect(monitor).toContainText(
    operationLabels['resize-edge-detection-v1'],
  );
  await expect(monitor).toContainText('Terminal snapshot · Completed');
  const download = page.waitForEvent('download');
  await monitor.getByRole('button', { name: 'Download diagnostics' }).click();
  await (
    await download
  ).saveAs(testInfo.outputPath('edge-manual-diagnostics.json'));
  const diagnostics = await page.request.get(
    `/api/operations/${runId}/diagnostics`,
    { headers },
  );
  expect(diagnostics.ok()).toBe(true);
  expect(await diagnostics.json()).toMatchObject({
    operation: 'resize-edge-detection-v1',
    work: { succeeded: 2, failed: 0, unknown: 0 },
  });
  await page.screenshot({
    path: testInfo.outputPath('edge-reattached-mobile.png'),
  });
});

for (const gesture of ['click', 'tap'] as const) {
  test.describe(`mobile retained-run ${gesture}`, () => {
    test.use({
      hasTouch: gesture === 'tap',
      isMobile: gesture === 'tap',
      viewport: { width: 390, height: 844 },
    });

    test('attaches the intended grayscale run', async ({ page, request }) => {
      const admitted = await request.post('/api/operations', {
        headers,
        data: {
          ...input,
          operation: defaultOperation,
          workers: 1,
          mode: 'manual',
        },
      });
      expect(admitted.status()).toBe(202);
      const runId = admitted.headers().location?.split('/').at(-1);
      if (!runId)
        throw new Error('The admitted operation is missing its run ID.');
      await page.goto('/#experiments');
      await selectOption(page, 'Execution mode', 'Manual');
      const monitor = page.getByRole('region', { name: 'Live Worker Monitor' });
      const browse = monitor.getByRole('button', {
        name: 'Browse retained runs',
      });
      await browse[gesture]();
      const retained = selectControl(page, 'Retained operational run');
      await retained.scrollIntoViewIfNeeded();
      await retained[gesture]();
      const option = monitor.getByRole('option', {
        name: new RegExp(runId.slice(0, 8), 'u'),
      });
      await expect(option).toBeInViewport();
      const [attachment] = await Promise.all([
        waitForAttachment(page, runId),
        option[gesture](),
      ]);
      expect(attachment.ok()).toBe(true);
      expect(
        parseOperation(await attachment.json(), runId, null).operation,
      ).toBe(defaultOperation);
      await expect(retained).toHaveJSProperty('value', runId);
      await expect(monitor.getByText(runId, { exact: true })).toBeVisible();
      await expect(monitor).toContainText('Terminal snapshot · Completed');
    });
  });
}

test('explains actual Gaussian Blur output resource refusals in Benchmark and Manual', async ({
  page,
}, testInfo) => {
  await page.goto('/#experiments');
  await selectOption(page, 'Dataset', /monitor-manual/u);
  await selectOption(page, 'Processing operation', 'Resize + Gaussian Blur');
  await dimensions(page, 4096, 4096);
  const benchmark = await submit(page, '/api/jobs', /Run experiment/u, 422);
  expect(await benchmark.json()).toEqual({ detail: 'resource_limit' });
  const guidance = page
    .getByRole('main')
    .getByText('Try a smaller dataset or smaller output dimensions.', {
      exact: false,
    });
  await expect(guidance).toBeVisible();
  await selectOption(page, 'Execution mode', 'Manual');
  const manual = await submit(page, '/api/operations', 'Start manual run', 422);
  expect(await manual.json()).toEqual({ detail: 'resource_limit' });
  await expect(guidance).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath('gaussian-resource-refusal.png'),
  });
});
