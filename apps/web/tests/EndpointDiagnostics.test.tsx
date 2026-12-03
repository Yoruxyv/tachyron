import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
  render(<EndpointDiagnostics />);
  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: 'Check endpoints' }));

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
  expect(within(snapshots).getAllByRole('cell', { name: '—' })).toHaveLength(2);
  expect(screen.queryByText(/Private (error|network)/)).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([
    '/health',
    '/api/datasets',
    '/api/operations',
  ]);
});
