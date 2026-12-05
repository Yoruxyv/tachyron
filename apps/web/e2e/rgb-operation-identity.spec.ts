import { readFile, writeFile } from 'node:fs/promises';

import { expect, test, type APIRequestContext } from '@playwright/test';

import { isTerminal, type ProcessingOperation } from '@/api/contracts';
import { parseHistoryDetail, parseJob } from '@/api/decode';
import { parseOperation } from '@/api/operations';

const headers = { 'X-Tachyron-Request': '1' };
const input = { dataset_id: 'browser-test', width: 16, height: 12 };

/**
 * Run a bounded comparison using the real server and image processing engine.
 *
 * @param request - Browser test's API client.
 * @param operation - Pipeline admitted for this comparison.
 */
async function benchmark(
  request: APIRequestContext,
  operation: ProcessingOperation,
) {
  const accepted = await request.post('/api/jobs', {
    headers,
    data: {
      ...input,
      operation,
      tiny: true,
      repetitions: 1,
      worker_counts: [1],
      include_sequential: true,
    },
  });
  expect(accepted.status()).toBe(202);
  let savedJob = parseJob(await accepted.json());
  const { id } = savedJob;
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/jobs/${id}`);
        savedJob = parseJob(await response.json());
        return isTerminal(savedJob.state);
      },
      { timeout: 60000 },
    )
    .toBe(true);
  expect(savedJob, `${operation} benchmark outcome`).toMatchObject({
    state: 'COMPLETED',
    error_code: null,
  });
  return id;
}

test('labels mixed benchmark history and opens the saved RGB result', async ({
  page,
  request,
}, testInfo) => {
  const gray = await benchmark(request, 'resize-grayscale-v1');
  const rgb = await benchmark(request, 'resize-rgb-v1');

  await page.goto('/');
  await expect(
    page.getByRole('row').filter({ hasText: gray.slice(0, 8) }),
  ).toContainText('Resize + Grayscale');
  await expect(
    page.getByRole('row').filter({ hasText: rgb.slice(0, 8) }),
  ).toContainText('Resize + RGB');
  await expect(page.locator('.overview-chart.elapsed .badge')).toHaveText(
    'Resize + RGB',
  );

  await page.goto('/#history');
  await page
    .getByRole('button', { name: new RegExp(rgb.slice(0, 8), 'u') })
    .click();
  await expect(page.locator('.history-inspector')).toContainText(
    'Resize + RGB',
  );
  const rawLink = page.getByRole('link', {
    name: /Open raw API evidence JSON/,
  });
  await expect(rawLink).toHaveAttribute('href', `/api/benchmarks/${rgb}`);
  const download = await request.get(`/api/benchmarks/${rgb}`);
  expect(download.ok()).toBe(true);
  const saved = parseHistoryDetail(await download.json());
  expect(saved.job.request.operation).toBe('resize-rgb-v1');
  expect(saved.result?.experiment.verification).toHaveLength(4);
  await writeFile(
    testInfo.outputPath('rgb-benchmark.json'),
    await download.body(),
  );
  await page.screenshot({ path: testInfo.outputPath('rgb-history.png') });

  await page.goto(`/#compare/workers?experiment=${rgb}`);
  await expect(page.locator('.worker-results-source')).toContainText(
    'Resize + RGB',
  );
});

test('reattaches to a real RGB Manual run and downloads its diagnostics', async ({
  page,
  request,
}, testInfo) => {
  const accepted = await request.post('/api/operations', {
    headers,
    data: { ...input, mode: 'manual', workers: 1, operation: 'resize-rgb-v1' },
  });
  expect(accepted.status()).toBe(202);
  const runId = accepted.headers().location?.split('/').at(-1);
  if (!runId) throw new Error('The admitted operation is missing its run ID.');
  expect(parseOperation(await accepted.json(), runId, null).operation).toBe(
    'resize-rgb-v1',
  );

  await page.goto('/#experiments');
  await page.getByText('Operational runs', { exact: true }).click();
  const monitor = page.getByRole('region', { name: 'Live Worker Monitor' });
  await monitor.getByRole('button', { name: 'Browse retained runs' }).click();
  await monitor
    .getByRole('combobox', { name: 'Retained operational run' })
    .click();
  await monitor
    .getByRole('option', { name: new RegExp(runId.slice(0, 8), 'u') })
    .click();
  await expect(monitor).toContainText('Resize + RGB');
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
    work: { succeeded: 8, failed: 0, unknown: 0 },
  });
  await page.screenshot({ path: testInfo.outputPath('rgb-manual.png') });
});
