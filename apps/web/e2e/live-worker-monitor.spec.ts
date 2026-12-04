import { readFile } from 'node:fs/promises';

import {
  expect,
  test,
  type APIRequestContext,
  type Locator,
  type Page,
} from '@playwright/test';

import { isOperationTerminal, parseOperation } from '@/api/operations';

const headers = { 'X-Tachyron-Request': '1' };

/**
 * Submit a test operation through the real test API and retain its identifier.
 *
 * @param request - Current request and its options.
 * @param dataset_id - Dataset id supplied by the owning caller.
 * @param mode - Selected benchmark or operational execution mode.
 */
async function admit(
  request: APIRequestContext,
  dataset_id: string,
  mode: 'manual' | 'adaptive',
) {
  const response = await request.post('/api/operations', {
    headers,
    data: {
      dataset_id,
      mode,
      width: 16,
      height: 12,
      ...(mode === 'manual' && { workers: 2 }),
    },
  });
  expect(response.status()).toBe(202);
  const path = response.headers().location;
  expect(path).toMatch(/^\/api\/operations\/[\da-f-]{36}$/u);
  if (!path) throw new Error('Admission did not return a run location');
  return path;
}

/**
 * Read and decode the operation's retained status for browser assertions.
 *
 * @param request - Current request and its options.
 * @param path - Selected URL fragment or file path, as defined by this boundary.
 */
async function read(request: APIRequestContext, path: string) {
  const response = await request.get(path, { headers });
  expect(response.ok()).toBe(true);
  return parseOperation(
    await response.json(),
    path.slice(path.lastIndexOf('/') + 1),
    null,
  );
}

/**
 * Attach the dashboard monitor to the current test run.
 *
 * @param page - Playwright page used to operate or inspect the dashboard.
 * @param path - Selected URL fragment or file path, as defined by this boundary.
 */
async function attach(page: Page, path: string) {
  const monitor = page.getByRole('region', { name: 'Live Worker Monitor' });
  if (!(await monitor.isVisible()))
    await page.getByText('Operational runs', { exact: true }).click();
  const shortId = path.slice(path.lastIndexOf('/') + 1).slice(0, 8);
  await monitor
    .getByRole('button', { name: /^(Browse|Refresh) retained runs$/u })
    .click();
  const picker = monitor.getByRole('combobox', {
    name: 'Retained operational run',
  });
  // Scroll to the picker before opening its popup, which dismisses on page scroll.
  await picker.scrollIntoViewIfNeeded();
  await picker.click();
  await monitor
    .getByRole('option', { name: new RegExp(shortId + '$', 'u') })
    .click();
  return monitor;
}

/**
 * Wait for the monitor to confirm active processing.
 *
 * @param monitor - Monitor supplied by the owning caller.
 */
async function expectRunning(monitor: Locator) {
  await expect(
    monitor.getByText('Live · Running', { exact: true }),
  ).toBeVisible();
  await expect(
    monitor.getByRole('list', { name: 'Confirmed worker instances' }),
  ).toBeVisible();
}

/**
 * Check that worker monitoring content fits the selected test viewport.
 *
 * @param page - Playwright page used to operate or inspect the dashboard.
 * @param monitor - Monitor supplied by the owning caller.
 */
async function checkWidths(page: Page, monitor: Locator) {
  for (const width of [320, 375, 390, 768, 1280, 1440]) {
    await page.setViewportSize({ width, height: 950 });
    expect(
      await monitor.evaluate((element) => {
        const bounds = element.getBoundingClientRect();
        return (
          document.documentElement.scrollWidth <= window.innerWidth &&
          bounds.left >= 0 &&
          bounds.right <= window.innerWidth &&
          element.scrollWidth <= element.clientWidth
        );
      }),
      `monitor and page fit at ${width}px`,
    ).toBe(true);
  }
}

test('observes a manual run and reconnects after the real event window rolls over', async ({
  page,
  request,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/#experiments');
  const path = await admit(request, 'monitor-manual', 'manual');
  const monitor = await attach(page, path);
  await expectRunning(monitor);
  const placement = await monitor.evaluate((element) => {
    const workspace = element.closest('.experiment-workspace');
    const job = workspace?.querySelector('.job-progress');
    const configuration = workspace?.querySelector('#experiment-configuration');
    const bounds = element.getBoundingClientRect();
    return (
      Boolean(job && bounds.top >= job.getBoundingClientRect().bottom) &&
      Boolean(
        configuration &&
        bounds.top >= configuration.getBoundingClientRect().bottom &&
        Math.abs(bounds.width - configuration.getBoundingClientRect().width) <
          1,
      )
    );
  });
  expect(placement).toBe(true);
  await expect(
    monitor.getByText(/Last task observation/).first(),
  ).toBeVisible();
  const running = await read(request, path);
  expect(
    running.events.some(
      (event) => event.type === 'task_started' && event.origin === 'child',
    ),
  ).toBe(true);
  expect(running.pool?.observed_workers.length).toBeGreaterThan(0);
  const flow = monitor.getByRole('region', { name: 'Execution flow' });
  await expect(flow.getByText('Start observed').first()).toBeVisible();
  const pulse = monitor.locator('.monitor-worker-pulse').first();
  const taskPulse = flow.locator('.monitor-task-pulse').first();
  await expect(taskPulse).toHaveCSS('animation-name', 'monitor-observation');
  await expect(pulse).toHaveCSS('animation-name', 'monitor-observation');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(pulse).toHaveCSS('animation-name', 'none');
  await expect(taskPulse).toHaveCSS('animation-name', 'none');
  await monitor.screenshot({
    path: testInfo.outputPath('manual-running-desktop.png'),
  });
  await flow.screenshot({
    path: testInfo.outputPath('manual-execution-flow.png'),
  });

  await page.route(`**${path}**`, (route) =>
    route.abort('internetdisconnected'),
  );
  try {
    await expect(
      monitor.getByText('Reconnecting · Running', { exact: true }),
    ).toBeVisible();
    await expect(
      flow.getByText(/Last verified task observations/),
    ).toBeVisible();
    await expect(flow.locator('.monitor-task-pulse')).toHaveCount(0);
    await expect
      .poll(async () => (await read(request, path)).state)
      .toBe('COMPLETED');
  } finally {
    await page.unroute(`**${path}**`);
  }

  await expect(
    monitor.getByText('Terminal snapshot · Completed', { exact: true }),
  ).toBeVisible();
  await expect(monitor.getByText(/Event window refreshed/)).toBeVisible();
  await expect(
    monitor.getByText(/earlier events left the server window/),
  ).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveAttribute(
    'value',
    '224',
  );
  await expect(monitor.getByText(/Exit code 0/).first()).toBeVisible();
  await expect(flow.getByText('Success acknowledged').first()).toBeVisible();
  await expect(flow.getByRole('listitem')).toHaveCount(4);
  await expect(flow.locator('.monitor-task-pulse')).toHaveCount(0);
  const terminal = await read(request, path);
  expect(terminal.progress.succeeded).toBe(224);
  expect(terminal.event_window_evictions).toBeGreaterThan(0);
  expect(terminal.events).toHaveLength(256);
  await checkWidths(page, monitor);
  await page.setViewportSize({ width: 390, height: 950 });
  await monitor.screenshot({
    path: testInfo.outputPath('manual-reconnected-mobile.png'),
  });
  await testInfo.attach('manual-terminal-snapshot', {
    body: JSON.stringify(terminal),
    contentType: 'application/json',
  });
});

test('shows adaptive trial receipts separately from final processing', async ({
  page,
  request,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/#experiments');
  const path = await admit(request, 'monitor-adaptive', 'adaptive');
  const monitor = await attach(page, path);
  await expect(monitor.getByText(/^[1-9]\d* trials? finished$/u)).toBeVisible({
    timeout: 20000,
  });
  await expect(monitor.getByText(/Latest trial #/)).toBeVisible();
  const flow = monitor.getByRole('region', { name: 'Execution flow' });
  await expect(flow.getByText(/^Calibration trial #/u)).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveAttribute('value', '0');
  await expect(monitor.getByRole('progressbar')).toHaveAttribute('max', '640');
  await monitor.screenshot({
    path: testInfo.outputPath('adaptive-calibration.png'),
  });
  await expect(
    monitor.getByText('Terminal snapshot · Completed', { exact: true }),
  ).toBeVisible({ timeout: 95000 });
  await expect(
    monitor.getByText(/^(Selected|Fallback) · \d+ workers?$/u),
  ).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveAttribute(
    'value',
    '640',
  );
  const terminal = await read(request, path);
  expect(terminal.calibration_trials_finished).toBeGreaterThan(0);
  expect(terminal.selection).not.toBeNull();
  expect(terminal.final_execution_id).toBe(terminal.pool?.execution_id);
  expect(terminal.pool?.trial).toBeNull();
  expect(terminal.progress.succeeded).toBe(640);
  await expect(flow.getByText('Final processing pool')).toBeVisible();
  await expect(flow.getByText('Success acknowledged').first()).toBeVisible();
  await monitor.screenshot({
    path: testInfo.outputPath('adaptive-completed.png'),
  });
  await testInfo.attach('adaptive-terminal-snapshot', {
    body: JSON.stringify(terminal),
    contentType: 'application/json',
  });
});

test('shows an actual child exit, unknown outcomes and an unavailable run', async ({
  page,
  request,
}, testInfo) => {
  await page.goto('/#experiments');
  const path = await admit(request, 'monitor-worker-exit', 'manual');
  const monitor = await attach(page, path);
  await expect(
    monitor.getByText('Terminal snapshot · Failed', { exact: true }),
  ).toBeVisible();
  const terminal = await read(request, path);
  expect(terminal.progress.unknown).toBeGreaterThan(0);
  expect(terminal.error_code).toBe('worker_failure');
  await expect(
    monitor.locator('.monitor-worker[data-abnormal-exit="true"]').first(),
  ).toBeVisible();
  await expect(
    monitor.getByText('Outcome unknown', { exact: true }).first(),
  ).toBeVisible();
  await expect(monitor.getByText(/Exit code 23/).first()).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveAttribute('value', '0');
  const downloadEvent = page.waitForEvent('download');
  await monitor.getByRole('button', { name: 'Download diagnostics' }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe('tachyron-worker-diagnostics.json');
  const downloaded = testInfo.outputPath(download.suggestedFilename());
  await download.saveAs(downloaded);
  const content = await readFile(downloaded, 'utf8');
  expect(content).not.toContain(path.slice(path.lastIndexOf('/') + 1));
  expect(content).not.toContain('monitor-worker-exit');
  expect(content).not.toContain('"manifest_sha256"');
  expect(JSON.parse(content)).toMatchObject({
    schema_version: 1,
    state: 'FAILED',
    controller_exit: 'not_established',
    failure_kinds: ['worker_failure'],
    work: { unknown: terminal.progress.unknown },
    telemetry: {
      observed_worker_exits: expect.arrayContaining([
        expect.objectContaining({ scope: 'execution', exit_code: 23 }),
      ]),
    },
  });
  await monitor.screenshot({ path: testInfo.outputPath('worker-failure.png') });
  await testInfo.attach('worker-failure-snapshot', {
    body: JSON.stringify(terminal),
    contentType: 'application/json',
  });

  await page.route(
    (url) => url.pathname === path,
    (route) => route.fulfill({ status: 404 }),
  );
  await monitor.getByRole('button', { name: 'Detach' }).click();
  await attach(page, path);
  await expect(monitor.getByText(/Run unavailable/)).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveCount(0);
});

test('reconciles cooperative cancellation and can attach after a fast run ends', async ({
  page,
  request,
}, testInfo) => {
  await page.goto('/#experiments');
  const path = await admit(request, 'monitor-manual', 'manual');
  const monitor = await attach(page, path);
  await expectRunning(monitor);
  const cancellation = await request.post(`${path}/cancel`, { headers });
  expect(cancellation.status()).toBe(202);
  await expect(
    monitor.getByText('Terminal snapshot · Cancelled', { exact: true }),
  ).toBeVisible();
  await expect(
    monitor.getByText('Cancellation requested.', { exact: true }),
  ).toBeVisible();
  const terminal = await read(request, path);
  expect(terminal.progress.not_started).toBeGreaterThan(0);
  expect(terminal.progress.pending).toBe(0);
  expect(terminal.cancel_requested).toBe(true);
  const finalProgress = monitor.getByRole('region', {
    name: 'Final processing',
  });
  await expect(
    finalProgress
      .locator('.monitor-outcomes > div')
      .filter({ hasText: 'Not started' }),
  ).toHaveText(
    `Not started${terminal.progress.not_started.toLocaleString('en-US')}`,
  );
  await monitor.screenshot({
    path: testInfo.outputPath('cooperative-cancellation.png'),
  });
  await testInfo.attach('cancelled-terminal-snapshot', {
    body: JSON.stringify(terminal),
    contentType: 'application/json',
  });

  const fast = await admit(request, 'browser-test', 'manual');
  await expect
    .poll(async () => isOperationTerminal((await read(request, fast)).state))
    .toBe(true);
  await attach(page, fast);
  await expect(
    monitor.getByText('Terminal snapshot · Completed', { exact: true }),
  ).toBeVisible();
  await expect(monitor.getByRole('progressbar')).toHaveAttribute('value', '8');
});
