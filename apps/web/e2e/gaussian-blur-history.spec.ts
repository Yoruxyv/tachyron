import { expect, test } from '@playwright/test';

import { isTerminal } from '@/api/contracts';
import { parseJob } from '@/api/decode';

test('opens API-created blur history while offering only released selector choices', async ({
  page,
  request,
}, testInfo) => {
  const admitted = await request.post('/api/jobs', {
    headers: { 'X-Tachyron-Request': '1' },
    data: {
      dataset_id: 'browser-test',
      operation: 'resize-gaussian-blur-v1',
      width: 13,
      height: 9,
      tiny: true,
      repetitions: 1,
      worker_counts: [1],
    },
  });
  expect(admitted.status()).toBe(202);
  let job = parseJob(await admitted.json());
  const path = `/api/jobs/${job.id}`;
  await expect
    .poll(
      async () => {
        job = parseJob(await (await request.get(path)).json());
        return isTerminal(job.state);
      },
      { timeout: 45000 },
    )
    .toBe(true);
  expect(job.state).toBe('COMPLETED');

  await page.goto('/#history');
  await page
    .getByRole('button', { name: new RegExp(job.id.slice(0, 8), 'u') })
    .click();
  await expect(page.locator('.history-inspector')).toContainText(
    'Resize + Gaussian Blur',
  );
  await page.screenshot({
    path: testInfo.outputPath('gaussian-blur-history.png'),
  });

  await page.goto('/#experiments');
  await page.getByRole('combobox', { name: 'Processing operation' }).click();
  await expect(page.getByRole('option')).toHaveText([
    'Resize + Grayscale',
    'Resize + RGB',
  ]);
  await page
    .getByRole('region', { name: 'Experiment Configuration' })
    .screenshot({
      path: testInfo.outputPath('operation-dropdown.png'),
    });
});
