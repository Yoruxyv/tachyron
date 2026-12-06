import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { getMatchedPerformance } from '@/api/distributed';
import { parseMatchedPerformance } from '@/api/matchedPerformance';
import { MatchedPerformancePanel } from '@/features/distributed/MatchedPerformancePanel';

vi.mock('@/api/distributed', () => ({ getMatchedPerformance: vi.fn() }));

const emptyPhase = { samples: 0, median_ms: null };
const study = {
  version: 1,
  study: {
    revision: 'a'.repeat(40),
    host: 'Shared Linux host',
    conditions: 'Five paired blocks',
    pipeline: 'resize-grayscale-v1-256x256-lanczos-png',
    cold_storage_ready_ns: null,
    datasets: [
      {
        name: 'Small',
        input_sha256: 'b'.repeat(64),
        decoded_sha256: 'c'.repeat(64),
        items: 10,
        input_bytes: 245580,
        modes: [
          {
            mode: 'distributed2',
            boundary: 'http_terminal_roster',
            slots: 2,
            participants: [1],
            participant_samples: 3,
            samples: 5,
            censored: 1,
            warmup_verified: true,
            mean_ms: 200,
            median_ms: 190,
            sd_ms: 10,
            images_per_second: 50,
            p50_ms: 190,
            p95_ms: null,
            p99_ms: null,
            sequential: null,
            equal_slots: null,
            fastest_local: null,
            startup: emptyPhase,
            execution: emptyPhase,
            download: emptyPhase,
          },
        ],
      },
    ],
  },
};

describe('matched performance evidence', () => {
  it('loads historical evidence on demand and displays withheld comparisons and coverage', async () => {
    vi.mocked(getMatchedPerformance).mockResolvedValueOnce(
      parseMatchedPerformance(study),
    );
    render(<MatchedPerformancePanel token="operator" lost={false} />);
    await userEvent.click(
      screen.getByRole('button', { name: 'Load performance evidence' }),
    );
    expect(
      await screen.findByText(
        'Comparable received-output durations are unavailable.',
      ),
    ).toBeVisible();
    await userEvent.click(
      await screen.findByText(
        'Measured timings, participation and paired comparisons',
      ),
    );
    const table = await screen.findByRole('table', {
      name: 'Small matched performance',
    });
    expect(
      within(table).getByText('HTTP submission to readable terminal roster'),
    ).toBeVisible();
    expect(within(table).getAllByText('Withheld')).toHaveLength(2);
    expect(within(table).getByText('3 observed trials')).toBeVisible();
    await userEvent.click(
      screen.getByText('Timing phases and percentile coverage'),
    );
    expect(
      screen.getByText('190.00 / Unavailable / Unavailable'),
    ).toBeVisible();
  });

  it('makes unavailable evidence explicit', async () => {
    vi.mocked(getMatchedPerformance).mockResolvedValueOnce(null);
    render(<MatchedPerformancePanel token="operator" lost={false} />);
    await userEvent.click(
      screen.getByRole('button', { name: 'Load performance evidence' }),
    );
    expect(
      await screen.findByText('No compatible study is installed.'),
    ).toBeVisible();
  });
});
