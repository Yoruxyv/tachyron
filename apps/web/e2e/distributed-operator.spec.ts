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

  await input.fill('rejected-browser-fixture-token'.repeat(2));
  await submit.press('Enter');
  await expect(
    page.getByText('The server refused the operator token.'),
  ).toBeVisible();
  await expect(heading).toBeFocused();

  await input.fill(fixtureToken);
  await submit.press('Enter');
  await expect(lock).toBeVisible();
  await expect(heading).toBeFocused();

  await lock.press('Enter');
  await expect(input).toBeVisible();
  await expect(heading).toBeFocused();
  await expect(input).toHaveValue('');

  await input.fill(fixtureToken);
  await submit.press('Enter');
  await lock.focus();
  permitted = false;
  await expect(input).toBeVisible();
  await expect(lock).toHaveCount(0);
  await expect(heading).toBeFocused();
  await expect(page).toHaveURL(/#cluster\/workers$/u);
});
