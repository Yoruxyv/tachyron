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

test('redeems a launcher grant once and locks again on refresh', async ({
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
  const lock = page.getByRole('button', { name: 'Lock distributed workspace' });
  const quickStart = page.getByRole('button', {
    name: 'Quick Start',
    exact: true,
  });
  const dialog = page.getByRole('dialog');
  const batchStep = dialog.getByRole('heading', {
    name: 'Start the configured batch',
  });

  await expect(lock).toBeVisible();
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
  await expect(lock).toBeVisible();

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
  await expect(lock).toBeVisible();
  await quickStart.click();
  await dialog.getByRole('button', { name: 'Start Quick Start' }).click();
  await expect(batchStep).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(quickStart).toBeFocused();
  await expect(lock).toBeVisible();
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
  const lock = page.getByRole('button', {
    name: 'Lock distributed workspace',
  });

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
  await expect(lock).toBeVisible();
  await expect(heading).toBeFocused();

  await lock.press('Enter');
  await expect(
    page.getByRole('button', { name: 'Copy command' }),
  ).toBeVisible();
  await expect(input).toBeHidden();
  await expect(heading).toBeFocused();
  await page.getByText('Advanced: enter an operator token').click();
  await expect(input).toHaveValue('');

  await input.fill(fixtureToken);
  await submit.press('Enter');
  await lock.focus();
  permitted = false;
  await expect(
    page.getByRole('button', { name: 'Copy command' }),
  ).toBeVisible();
  await expect(input).toBeHidden();
  await expect(lock).toHaveCount(0);
  await expect(heading).toBeFocused();
  await expect(page).toHaveURL(/#cluster\/workers$/u);
});
