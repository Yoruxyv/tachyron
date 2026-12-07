import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';

import { expect, test, type Locator, type Page } from '@playwright/test';

import {
  defaultOperation,
  operationLabels,
  type ProcessingOperation,
} from '@/api/contracts';
import { array, object, parseHistoryDetail, parseJob } from '@/api/decode';
import { parseOperation } from '@/api/operations';

const headers = { 'X-Tachyron-Request': '1' };
const rgb = 'resize-rgb-v1';
const input = { dataset_id: 'browser-test', width: 13, height: 9 };

/**
 * Return the operation control in the current configuration.
 * @param page - Browser page showing the experiment form.
 */
const selector = (page: Page) =>
  page.getByRole('combobox', { name: 'Processing operation' });

/**
 * Change modes using the existing labeled control.
 * @param page - Browser page showing the experiment form.
 * @param mode - Visible name of the target execution mode.
 */
async function selectMode(page: Page, mode: string) {
  const control = page.getByRole('combobox', { name: 'Execution mode' });
  await page.mouse.move(0, 0);
  await control.focus();
  await expect(control).toBeInViewport();
  await control.press('Home');
  const options = page
    .getByRole('listbox', { name: 'Execution mode' })
    .getByRole('option');
  const position = (await options.allTextContents()).indexOf(mode);
  expect(position).toBeGreaterThanOrEqual(0);
  for (let index = 0; index < position; index += 1) {
    await control.press('ArrowDown');
  }
  await expect(options.nth(position)).toHaveAttribute(
    'data-highlighted',
    'true',
  );
  await control.press('Enter');
  await expect(control).toContainText(mode);
}

/**
 * Submit from the browser and capture the real acknowledgement.
 * @param page - Browser that owns the request.
 * @param path - Submission route.
 * @param button - Control that starts the workload.
 */
async function submit(page: Page, path: string, button: Locator) {
  const response = page.waitForResponse(
    (result) =>
      result.url().endsWith(path) && result.request().method() === 'POST',
  );
  await button.click();
  const accepted = await response;
  expect(accepted.status()).toBe(202);
  return accepted;
}

/**
 * Recompute the digest from known fixture colors and requested dimensions.
 * @param operation - Pipeline whose decoded bytes are expected.
 */
function expectedDigest(operation: ProcessingOperation) {
  const individual = Array.from({ length: 8 }, (_, index) => {
    const red = index * 25;
    // Fixtures are solid colors, so Lanczos leaves each pixel unchanged.
    const bytes =
      operation === rgb
        ? [red, 60, 90]
        : [Math.round((299 * red + 587 * 60 + 114 * 90) / 1000)];
    const pixels = Buffer.alloc(
      input.width * input.height * bytes.length,
      Buffer.from(bytes),
    );
    return createHash('sha256').update(pixels).digest('hex');
  });
  return createHash('sha256')
    .update(individual.join(''), 'ascii')
    .digest('hex');
}

test('submits both benchmark operations and recovers the same RGB request after a lost response', async ({
  page,
  request,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 950 });
  await page.goto('/#experiments');
  await expect(selector(page)).toHaveJSProperty('value', defaultOperation);
  await page.getByText('1 / 2', { exact: true }).click();
  await page.getByLabel('Width (px)').fill(String(input.width));
  await page.getByLabel('Height (px)').fill(String(input.height));
  await page.getByLabel('Quick test').check();
  await page.getByLabel('Measured repetitions per configuration').fill('1');
  await page.getByLabel('Compare with sequential execution').check();

  const start = page.getByRole('button', { name: /Run experiment/ });
  const job = page.getByRole('region', { name: 'Job execution' });
  const gray = await submit(page, '/api/jobs', start);
  expect(gray.request().postDataJSON()).toMatchObject({
    ...input,
    operation: defaultOperation,
  });
  const grayId = parseJob(await gray.json()).id;
  await expect(job).toContainText('Resize + Grayscale');
  await expect(job.getByText('COMPLETED', { exact: true })).toBeVisible({
    timeout: 60000,
  });

  await page.setViewportSize({ width: 390, height: 844 });
  const operation = selector(page);
  await operation.scrollIntoViewIfNeeded();
  await operation.focus();
  await page.keyboard.press('Enter');
  const options = page.getByRole('listbox', { name: 'Processing operation' });
  await expect(options.getByRole('option')).toHaveText([
    'Resize + Grayscale',
    'Resize + RGB',
    'Resize + Gaussian Blur',
    'Resize + Edge Detection',
  ]);
  await page.screenshot({
    path: testInfo.outputPath('benchmark-selector-mobile.png'),
  });
  await page.keyboard.press('ArrowDown');
  const rgbOption = options.getByRole('option', { name: 'Resize + RGB' });
  await expect(rgbOption).toHaveAttribute('data-highlighted', 'true');
  await page.evaluate(() => window.dispatchEvent(new Event('resize')));
  await page.keyboard.press('Enter');
  await expect(operation).toBeFocused();
  await expect(operation).toHaveJSProperty('value', rgb);

  let original:
    { id: string; key: string | undefined; body: unknown } | undefined;
  await page.route(
    '**/api/jobs',
    async (route) => {
      const accepted = await route.fetch();
      expect(accepted.status()).toBe(202);
      const submitted = route.request();
      original = {
        id: parseJob(await accepted.json()).id,
        key: submitted.headers()['idempotency-key'],
        body: submitted.postDataJSON() as unknown,
      };
      await route.abort('connectionreset');
    },
    { times: 1 },
  );
  await start.click();
  const retry = page.getByRole('button', { name: 'Retry same submission' });
  await expect(retry).toBeEnabled();
  expect(original?.key).toBeTruthy();
  expect(original?.body).toMatchObject({ ...input, operation: rgb });

  await page.reload();
  await expect(selector(page)).toHaveJSProperty('value', rgb);
  await expect(selector(page)).toBeDisabled();
  const recovered = await submit(page, '/api/jobs', retry);
  const rgbId = parseJob(await recovered.json()).id;
  expect(rgbId).toBe(original?.id);
  expect(recovered.request().headers()['idempotency-key']).toBe(original?.key);
  expect(recovered.request().postDataJSON()).toEqual(original?.body);
  await expect(job.getByText('COMPLETED', { exact: true })).toBeVisible({
    timeout: 60000,
  });
  await expect(job).toContainText('Resize + RGB');
  await expect(selector(page)).toHaveJSProperty('value', defaultOperation);

  const savedRuns = [
    [grayId, defaultOperation],
    [rgbId, rgb],
  ] as const;
  for (const [id, operation] of savedRuns) {
    const response = await request.get(`/api/benchmarks/${id}`);
    expect(response.ok()).toBe(true);
    const raw: unknown = await response.json();
    const saved = parseHistoryDetail(raw);
    expect(saved.job.request.operation).toBe(operation);
    const experiment = object(object(object(raw).result).experiment);
    expect(experiment.context).toMatchObject({
      pipeline: operation,
      transform: {
        width: input.width,
        height: input.height,
        output_format: 'PNG',
      },
    });
    const records = array(experiment.records, object);
    expect(records).toHaveLength(6);
    const pixelDigest = expectedDigest(operation);
    for (const record of records) {
      expect(record.parity).toMatchObject({
        verified: 8,
        issues: [],
        unexpected_output: false,
        pixels_sha256: pixelDigest,
      });
    }
    await writeFile(
      testInfo.outputPath(`${operation}-benchmark.json`),
      await response.body(),
    );
  }

  await page.goto('/');
  for (const [id, operation] of savedRuns) {
    await expect(
      page.getByRole('row').filter({ hasText: id.slice(0, 8) }),
    ).toContainText(operationLabels[operation]);
  }
  await expect(page.locator('.overview-chart.elapsed .badge')).toHaveText(
    operationLabels[rgb],
  );
  await page.goto('/#history');
  for (const [id, operation] of savedRuns) {
    await page
      .getByRole('button', { name: new RegExp(id.slice(0, 8), 'u') })
      .click();
    await expect(page.locator('.history-inspector')).toContainText(
      operationLabels[operation],
    );
  }
  await expect(
    page.getByRole('link', { name: /Open raw API evidence JSON/ }),
  ).toHaveAttribute('href', `/api/benchmarks/${rgbId}`);
  for (const [id, operation] of savedRuns) {
    await page.goto(`/#compare?experiment=${id}`);
    await expect(page.locator('.results-toolbar')).toContainText(
      operationLabels[operation],
    );
  }
  await page.goto(`/#compare/workers?experiment=${rgbId}`);
  await expect(page.locator('.worker-results-source')).toContainText(
    operationLabels[rgb],
  );
  await expect(
    page.getByRole('region', { name: 'Output verification' }),
  ).toContainText('40 / 40 planned comparisons matched.');
  await page.screenshot({
    path: testInfo.outputPath('rgb-comparison-mobile.png'),
  });
});

test('executes both Manual pipelines and shows the retained RGB identity after reload and reattachment', async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto('/#experiments');
  await selectMode(page, 'Manual');
  await expect(selector(page)).toHaveJSProperty('value', defaultOperation);
  await page.getByLabel('Width (px)').fill(String(input.width));
  await page.getByLabel('Height (px)').fill(String(input.height));
  const start = page.getByRole('button', { name: 'Start manual run' });
  const monitor = page.getByRole('region', { name: 'Live Worker Monitor' });
  const gray = await submit(page, '/api/operations', start);
  expect(gray.request().postDataJSON()).toMatchObject({
    ...input,
    mode: 'manual',
    operation: defaultOperation,
  });
  await expect(monitor).toContainText('Terminal snapshot · Completed');
  await expect(monitor).toContainText(operationLabels[defaultOperation]);

  await selector(page).click();
  await page.getByRole('option', { name: operationLabels[rgb] }).click();
  await selectMode(page, 'Adaptive (experimental)');
  await expect(selector(page)).toBeDisabled();
  await expect(selector(page)).toHaveJSProperty('value', defaultOperation);
  await selectMode(page, 'Reuse calibration');
  await expect(selector(page)).toHaveCount(0);
  await expect(
    page.getByRole('button', { name: 'Start with reused calibration' }),
  ).toBeDisabled();
  await selectMode(page, 'Manual');
  await expect(selector(page)).toHaveJSProperty('value', rgb);
  await expect(monitor).toContainText(operationLabels[defaultOperation]);

  for (const width of [320, 820, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(width);
  }
  await page.screenshot({
    path: testInfo.outputPath('manual-selector-desktop.png'),
  });

  const accepted = await submit(page, '/api/operations', start);
  expect(accepted.request().postDataJSON()).toEqual({
    ...input,
    mode: 'manual',
    workers: 1,
    operation: rgb,
  });
  const runId = accepted.headers().location?.split('/').at(-1);
  if (!runId) throw new Error('The admitted operation is missing its run ID.');
  expect(parseOperation(await accepted.json(), runId, null).operation).toBe(
    rgb,
  );
  await expect(monitor).toContainText(operationLabels[rgb]);
  await expect(monitor).toContainText('Terminal snapshot · Completed');

  await page.reload();
  await expect(selector(page)).toHaveJSProperty('value', defaultOperation);
  await expect(monitor).toContainText(operationLabels[rgb]);
  await monitor.getByRole('button', { name: 'Detach' }).click();
  await monitor.getByRole('button', { name: 'Browse retained runs' }).click();
  await monitor
    .getByRole('combobox', { name: 'Retained operational run' })
    .click();
  await monitor
    .getByRole('option', { name: new RegExp(runId.slice(0, 8), 'u') })
    .click();
  await expect(monitor).toContainText(operationLabels[rgb]);
  await expect(monitor).toContainText('Terminal snapshot · Completed');

  const downloaded = page.waitForEvent('download');
  await monitor.getByRole('button', { name: 'Download diagnostics' }).click();
  const file = await downloaded;
  expect(file.suggestedFilename()).toBe('tachyron-worker-diagnostics.json');
  const path = testInfo.outputPath(file.suggestedFilename());
  await file.saveAs(path);
  expect(JSON.parse(await readFile(path, 'utf8'))).toMatchObject({
    source: 'live_snapshot',
    state: 'COMPLETED',
    operation: rgb,
    work: { succeeded: 8, failed: 0, unknown: 0 },
  });
  await page.screenshot({
    path: testInfo.outputPath('rgb-manual-reattached.png'),
  });
});

test('rejects unsupported and malformed operations at the real API', async ({
  request,
}) => {
  const invalidRequests = [
    ['/api/jobs', { ...input, operation: 'resize-gaussian-blur-v2' }],
    ['/api/jobs', { ...input, operation: null }],
    [
      '/api/operations',
      {
        ...input,
        mode: 'manual',
        workers: 1,
        operation: 'resize-edge-detection-v2',
      },
    ],
    ['/api/operations', { ...input, mode: 'adaptive', operation: rgb }],
    [
      '/api/operations',
      {
        dataset_id: input.dataset_id,
        mode: 'reuse',
        calibration_id: '00000000-0000-4000-8000-000000000001',
        operation: rgb,
      },
    ],
  ] as const;
  for (const [path, data] of invalidRequests) {
    const response = await request.post(path, { headers, data });
    expect(response.status()).toBe(422);
    expect(await response.json()).toEqual({ detail: 'invalid_request' });
  }
});
