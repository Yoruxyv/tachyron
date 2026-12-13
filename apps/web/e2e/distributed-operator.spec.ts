import { createHmac } from 'node:crypto';

import { expect, test } from '@playwright/test';

const batchSummary = {
  version: 1,
  mode: 'batch',
  clock_scope: 'browser-fixture',
  state: 'running',
  ledger_status: 'observed',
  ledger_coverage: 'bounded_roster',
  ledger_age_seconds: 1,
  storage_nodes_configured: 3,
  attempts: 0,
  retries: 0,
  states: { active: 0 },
  enrolled: [],
  workers: [],
  rows: [],
  samples: [],
  broker_status: 'unavailable',
  broker: null,
  stream_inputs: [],
};

test('an older grant response returns to recovery on refresh', async ({
  page,
}) => {
  const grant = 'a'.repeat(43);
  const token = 'synthetic-browser-fixture-token'.repeat(2);
  let exchanges = 0;
  await page.route(
    '**/api/distributed/v1/dashboard-grant/redeem',
    async (route) => {
      exchanges += 1;
      expect(route.request().method()).toBe('POST');
      expect(route.request().headers().authorization).toBe(`Bearer ${grant}`);
      expect(route.request().headers()['x-tachyron-request']).toBe('1');
      await expect(page).toHaveURL(/#distributed$/u);
      await route.fulfill({ json: { token } });
    },
  );
  await page.route('**/api/distributed/v1/summary', async (route) => {
    if (route.request().headers().authorization === `Bearer ${token}`) {
      await route.fulfill({ json: batchSummary });
    } else {
      await route.fulfill({ status: 401, json: {} });
    }
  });

  await page.goto(`/open-dashboard#distributed?grant=${grant}`);
  const controls = page.getByRole('heading', { name: 'Workload controls' });
  const quickStart = page.getByRole('button', {
    name: 'Quick Start',
    exact: true,
  });
  const dialog = page.getByRole('dialog');
  const batchStep = dialog.getByRole('heading', {
    name: 'Start the configured batch',
  });

  await expect(controls).toBeVisible();
  await quickStart.click();
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  await expect(batchStep).toBeFocused();
  await expect(dialog.getByText('Step 1 of 2')).toBeVisible();
  await expect(dialog.getByText(/open-dashboard|operator token/u)).toHaveCount(
    0,
  );
  await dialog.getByRole('button', { name: 'Next' }).click();
  await expect(
    dialog.getByRole('heading', { name: 'Verify a committed result' }),
  ).toBeFocused();
  await dialog.getByRole('button', { name: 'Finish' }).click();
  await expect(quickStart).toBeFocused();
  await expect(controls).toBeVisible();

  await page.reload();
  await expect(dialog).toHaveCount(0);
  await expect(
    page.getByText('python -m scripts.compose_launch quick'),
  ).toBeVisible();
  await expect(page.getByLabel('Operator token')).toBeHidden();
  await page.getByText('Advanced: enter an operator token').click();
  await expect(page.getByLabel('Operator token')).toBeVisible();
  await expect(page.getByText('open-dashboard', { exact: true })).toBeVisible();

  await page.getByLabel('Operator token').fill(token);
  await page.getByRole('button', { name: 'Unlock workspace' }).click();
  await expect(controls).toBeVisible();
  await quickStart.click();
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  await expect(batchStep).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(quickStart).toBeFocused();
  await expect(controls).toBeVisible();
  expect(exchanges).toBe(1);
});

test('removes a refused grant from the address bar and shows how to reopen', async ({
  page,
}) => {
  await page.route('**/api/distributed/v1/dashboard-grant/redeem', (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route('**/api/distributed/v1/summary', (route) =>
    route.fulfill({ status: 401, json: {} }),
  );

  await page.goto(`/open-dashboard#distributed?grant=${'a'.repeat(43)}`);
  await expect(page).toHaveURL('/#distributed');
  await expect(page.getByText('open-dashboard', { exact: true })).toBeVisible();
});

test('keeps keyboard focus in the current route across operator access changes', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const fixtureToken = 'local-browser-fixture-token'.repeat(2);
  let permitted = true;
  await page.route('**/api/distributed/v1/summary', async (route) => {
    const credential = route.request().headers().authorization;
    if (permitted && credential === `Bearer ${fixtureToken}`) {
      await route.fulfill({ json: batchSummary });
    } else {
      await route.fulfill({ status: 401, json: {} });
    }
  });

  await page.goto('/#cluster/workers');
  const heading = page.getByRole('heading', {
    level: 1,
    name: 'Workers & RPC',
  });
  const input = page.getByLabel('Operator token');
  const submit = page.getByRole('button', { name: 'Unlock workspace' });
  const scope = page.getByRole('region', { name: 'Evidence scope' });

  await page.getByText('Advanced: enter an operator token').click();
  await input.fill('rejected-browser-fixture-token'.repeat(2));
  await submit.press('Enter');
  await expect(
    page.getByText('The server refused the operator token.'),
  ).toBeVisible();
  await expect(heading).toBeFocused();

  await page.getByText('Advanced: enter an operator token').click();
  await input.fill(fixtureToken);
  await submit.press('Enter');
  await expect(scope).toBeVisible();
  await expect(heading).toBeFocused();

  const details = scope.getByText('Evidence identity and capture time');
  await details.focus();
  permitted = false;
  await expect(
    page.getByRole('button', { name: 'Copy command' }),
  ).toBeVisible();
  await expect(input).toBeHidden();
  await expect(scope).toHaveCount(0);
  await expect(heading).toBeFocused();
  await expect(page).toHaveURL(/#cluster\/workers$/u);
});

test('restores a managed tab with a non-extractable key and recovers after expiry', async ({
  page,
  baseURL,
}) => {
  const origin = 'http://127.0.0.1:8000';
  const identifier = '1'.repeat(32);
  const nonce = '2'.repeat(64);
  const grant = 'a'.repeat(43);
  const initial = 'b'.repeat(43);
  const resumed = 'c'.repeat(43);
  let key = '';
  let registrations = 0;
  let accepted = initial;
  let restores = 0;
  let expired = false;

  // Route every request to the managed origin through the test fixture.
  await page.route(origin + '/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const headers = request.headers();
    if (path.endsWith('/dashboard-grant/redeem')) {
      registrations += 1;
      expect(headers.authorization).toBe('Bearer ' + grant);
      key = headers['x-tachyron-session-key'] ?? '';
      expect(key).toMatch(/^[0-9a-f]{64}$/);
      await route.fulfill({ json: { token: initial, session: identifier } });
    } else if (path.endsWith('/dashboard-session/challenge')) {
      expect(headers['x-tachyron-session']).toBe(identifier);
      if (expired) await route.fulfill({ status: 401, json: {} });
      else await route.fulfill({ json: { nonce } });
    } else if (path.endsWith('/dashboard-session/restore')) {
      expect(headers['x-tachyron-session-proof']).toBe(
        createHmac('sha256', Buffer.from(key, 'hex'))
          .update(
            ['tachyron-dashboard-restore-v1', identifier, nonce].join(':'),
          )
          .digest('hex'),
      );
      restores += 1;
      accepted = resumed;
      await route.fulfill({ json: { token: resumed } });
    } else if (path.endsWith('/distributed/v1/summary')) {
      if (headers.authorization === 'Bearer ' + accepted)
        await route.fulfill({ json: batchSummary });
      else await route.fulfill({ status: 401, json: {} });
    } else {
      const upstream = new URL(path, baseURL);
      const response = await route.fetch({ url: upstream.href });
      await route.fulfill({ response });
    }
  });

  await page.goto(origin + '/open-dashboard#distributed?grant=' + grant);
  const controls = page.getByRole('heading', { name: 'Workload controls' });
  await expect(controls).toBeVisible();
  await expect(page).toHaveURL(origin + '/#distributed');
  expect(
    await page.evaluate(() =>
      sessionStorage.getItem('tachyron.dashboard-session.v1'),
    ),
  ).toBe(identifier);
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain(initial);
  await expect(
    page.getByRole('button', { name: /lock distributed/i }),
  ).toHaveCount(0);

  await page.reload();
  await expect(controls).toBeVisible();
  expect(restores).toBe(1);
  await page.goto(origin + '/#cluster/workers');
  await expect(
    page.getByRole('region', { name: 'Evidence scope' }),
  ).toBeVisible();
  expect(restores).toBe(1);
  expired = true;
  await page.reload();
  await expect(
    page.getByRole('heading', { name: 'Distributed access unavailable' }),
  ).toBeVisible();
  await expect(
    page.getByRole('button', { name: 'Copy command' }),
  ).toBeVisible();
  await expect(page.getByLabel('Operator token')).toBeHidden();
  expect(restores).toBe(1);

  await page.addInitScript(() => {
    Object.defineProperty(window.crypto, 'subtle', { value: undefined });
  });
  await page.goto(origin + '/open-dashboard#distributed?grant=' + grant);
  await expect(
    page.getByRole('heading', { name: 'Distributed access unavailable' }),
  ).toBeVisible();
  expect(registrations).toBe(1);
});
