import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { StrictMode } from 'react';
import { expect, it, vi } from 'vitest';

import EndpointDiagnostics from '@/features/diagnostics/EndpointDiagnostics';

it('distinguishes verified liveness, an HTTP rejection, and an endpoint with no response', async () => {
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json({ status: 'ok' }))
    .mockResolvedValueOnce(
      new Response('Private error details', { status: 503 }),
    )
    .mockRejectedValueOnce(new Error('Private network details'));
  vi.stubGlobal('fetch', fetch);
  const user = userEvent.setup();
  const reportConnection = vi.fn();
  render(
    <StrictMode>
      <EndpointDiagnostics reportConnection={reportConnection} />
    </StrictMode>,
  );

  const live = await screen.findByRole('row', {
    name: /Process liveness.*Status: ok/,
  });
  expect(within(live).getByRole('cell', { name: '200' })).toBeVisible();
  expect(
    within(live).getByRole('cell', { name: /^\d+\.\d ms$/ }),
  ).toBeVisible();
  const registry = screen.getByRole('row', { name: /Dataset registry/ });
  expect(registry).toHaveTextContent('503');
  expect(registry).toHaveTextContent('Request rejected');
  const snapshots = screen.getByRole('row', { name: /Operational snapshots/ });
  expect(snapshots).toHaveTextContent('No HTTP response');
  expect(
    within(snapshots).getAllByRole('cell', { name: 'Unavailable' }),
  ).toHaveLength(2);
  expect(screen.queryByText(/Private (error|network)/)).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([
    '/health',
    '/api/datasets',
    '/api/operations',
  ]);
  expect(reportConnection).toHaveBeenCalledExactlyOnceWith(true);

  fetch.mockResolvedValueOnce(Response.json({ status: 'invalid' }));
  fetch.mockResolvedValueOnce(Response.json([]));
  fetch.mockResolvedValueOnce(Response.json([]));
  await user.click(screen.getByRole('button', { name: 'Refresh diagnostics' }));
  expect(await screen.findByText('Invalid response body')).toBeVisible();
  expect(reportConnection).toHaveBeenLastCalledWith(false);
  expect(fetch).toHaveBeenCalledTimes(6);
});

it('aborts a diagnostic sweep when leaving the page', async () => {
  const signals: AbortSignal[] = [];
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockImplementation((_url, options) => {
      if (options?.signal) signals.push(options.signal);
      return new Promise(() => {});
    });
  vi.stubGlobal('fetch', fetch);
  const { unmount } = render(
    <EndpointDiagnostics reportConnection={vi.fn()} />,
  );
  await screen.findByText('Checking endpoints', { selector: 'output' });
  unmount();
  expect(signals).toHaveLength(3);
  expect(signals.every((signal) => signal.aborted)).toBe(true);
});
