import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/benchmarks';
import * as api from '@/api/operations';
import LiveWorkerMonitor from '@/features/operations/LiveWorkerMonitor';

import {
  instanceId,
  observation,
  operation,
  otherRunId,
  poolId,
  runId,
} from './operation-fixtures';

const retainedRuns = [
  {
    run_id: runId,
    mode: 'adaptive',
    state: 'RUNNING',
    dataset_id: 'browser-test',
    admitted_at: '2026-01-01T00:00:00Z',
  },
  {
    run_id: otherRunId,
    mode: 'adaptive',
    state: 'UNCONFIRMED',
    dataset_id: 'second-dataset',
    admitted_at: '2026-01-01T00:01:00Z',
  },
] as const;

describe('live worker monitor presentation', () => {
  it('attaches to a retained run without an ID and explains when its snapshot has expired', async () => {
    const user = userEvent.setup();
    const browse = vi.spyOn(api, 'getRetainedOperations').mockResolvedValue([
      {
        run_id: runId,
        mode: 'adaptive',
        state: 'COMPLETED',
        dataset_id: 'browser-test',
        admitted_at: '2026-01-01T00:00:00Z',
      },
    ]);
    const poll = vi
      .spyOn(api, 'getOperation')
      .mockRejectedValue(new ApiError('Private storage details', 404));
    render(<LiveWorkerMonitor />);
    expect(browse).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole('button', { name: 'Browse retained runs' }),
    );
    await user.click(
      await screen.findByRole('combobox', { name: 'Retained operational run' }),
    );
    await user.click(
      screen.getByRole('option', {
        name: /Adaptive · Completed · browser-test/,
      }),
    );
    expect(poll).toHaveBeenCalledWith(runId, null, expect.any(AbortSignal));
    expect(
      await screen.findByText(/no longer retains this live snapshot/),
    ).toHaveTextContent('if an execution receipt was saved');
    expect(
      screen.queryByText('Private storage details'),
    ).not.toBeInTheDocument();

    browse.mockResolvedValue([]);
    await user.click(
      screen.getByRole('button', { name: 'Refresh retained runs' }),
    );
    expect(
      await screen.findByText('No retained live snapshots.'),
    ).toBeVisible();
    expect(screen.getByText(runId)).toBeVisible();
  });

  it.each([true, false])(
    'offers reuse only for a measured selection (fallback %s)',
    async (fallback) => {
      const user = userEvent.setup();
      const onReuse = vi.fn();
      const snapshot = api.parseOperation(
        operation({
          mode: 'adaptive',
          state: 'COMPLETED',
          selection: {
            fallback,
            status: fallback ? 'INCONCLUSIVE' : 'SELECTED',
            workers: fallback ? 1 : 2,
            reason: fallback
              ? 'calibration_work_budget_bypass'
              : 'measured_execution_gain',
            profiled_inputs: 8,
          },
        }),
        runId,
        null,
      );
      vi.spyOn(api, 'getOperation').mockResolvedValue(snapshot);
      const view = render(
        <LiveWorkerMonitor
          acceptedRunId={runId}
          onReuse={onReuse}
          reuseDisabled
        />,
      );
      await screen.findByText('Terminal snapshot · Completed');
      const button = screen.queryByRole('button', {
        name: 'Reuse this selection',
      });
      if (fallback) {
        expect(button).not.toBeInTheDocument();
        return;
      }
      expect(button).toBeDisabled();
      view.rerender(
        <LiveWorkerMonitor acceptedRunId={runId} onReuse={onReuse} />,
      );
      await user.click(
        screen.getByRole('button', { name: 'Reuse this selection' }),
      );
      expect(onReuse).toHaveBeenCalledWith(runId, 'browser-test');
    },
  );

  it('copies the monitored identity and keeps it selectable if clipboard access fails', async () => {
    const user = userEvent.setup();
    const copy = vi
      .spyOn(navigator.clipboard, 'writeText')
      .mockResolvedValueOnce()
      .mockRejectedValueOnce(new Error('Private browser detail'));
    vi.spyOn(api, 'getOperation').mockResolvedValue(
      api.parseOperation(operation(), runId, null),
    );
    render(<LiveWorkerMonitor acceptedRunId={runId} />);
    expect(
      screen.queryByLabelText('Operational run ID'),
    ).not.toBeInTheDocument();
    const button = screen.getByRole('button', { name: 'Copy run ID' });
    await user.click(button);
    expect(copy).toHaveBeenCalledWith(runId);
    expect(screen.getByText('Run ID copied.')).toBeVisible();
    await user.click(button);
    expect(screen.getByText(/Clipboard unavailable/)).toBeVisible();
    expect(
      screen.queryByText('Private browser detail'),
    ).not.toBeInTheDocument();
    expect(screen.getByText(runId)).toBeVisible();
  });

  it('renders observed trial activity independently of final progress and uses honest readiness language', async () => {
    const snapshot = api.parseOperation(
      operation({
        mode: 'adaptive',
        requested_workers: null,
        phase: 'calibration',
        pool: {
          execution_id: poolId,
          requested_workers: 2,
          state: 'RUNNING',
          trial: { index: 0, repetition: 1 },
          progress: {
            total: 16,
            pending: 12,
            succeeded: 4,
            failed: 0,
            unknown: 0,
            not_started: 0,
          },
          observed_workers: [
            { instance_id: instanceId, pid: 12, state: 'READY' },
          ],
        },
        snapshot_sequence: 3,
        events: [
          observation(1),
          observation(2, {
            type: 'task_submitted',
            phase: 'calibration',
            execution_id: poolId,
            index: 1,
            trial_index: 0,
          }),
          observation(3, {
            type: 'worker_ready',
            origin: 'child',
            phase: 'calibration',
            execution_id: poolId,
            instance_id: instanceId,
            pid: 12,
            trial_index: 0,
          }),
        ],
      }),
      runId,
      null,
    );
    const get = vi
      .spyOn(api, 'getOperation')
      .mockImplementation(async (_id, after) =>
        after === null ? snapshot : { ...snapshot, events: [] },
      );
    const user = userEvent.setup();
    vi.spyOn(api, 'getRetainedOperations').mockResolvedValue([...retainedRuns]);
    render(<LiveWorkerMonitor />);
    expect(get).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole('button', { name: 'Browse retained runs' }),
    );
    await user.click(
      await screen.findByRole('combobox', { name: 'Retained operational run' }),
    );
    expect(get).not.toHaveBeenCalled();
    await user.click(screen.getByRole('option', { name: /browser-test/ }));
    const pool = await screen.findByRole('region', { name: 'Worker pool' });
    expect(pool).toHaveTextContent('1 confirmed · 2 requested');
    expect(pool).toHaveTextContent('PID 12 Ready');
    const lifecycle = within(pool).getByRole('list', {
      name: 'Retained lifecycle observations',
    });
    expect(lifecycle).toHaveTextContent('Startup event unavailable');
    expect(lifecycle).toHaveTextContent('Readiness observed');
    expect(lifecycle).toHaveTextContent('Exit event unavailable');
    expect(pool).not.toHaveTextContent('Last task observation');
    expect(pool).toHaveTextContent('Current assignment may be unknown');
    expect(
      screen.getByText(/4 \/ 16 trial outcomes acknowledged/),
    ).toBeVisible();
    expect(screen.getByRole('progressbar')).toHaveAttribute('value', '0');
    expect(screen.getByRole('progressbar')).toHaveAttribute('max', '8');
    const events = screen.getByRole('list', {
      name: 'Recent execution events',
    });
    expect(within(events).getByText('Task submitted')).toBeVisible();
    await user.click(screen.getByRole('combobox', { name: 'Show' }));
    await user.click(screen.getByRole('option', { name: 'Worker lifecycle' }));
    expect(within(events).getByText('Worker readiness observed')).toBeVisible();
    expect(
      within(events).queryByText('Task submitted'),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('combobox', { name: 'Show' }));
    await user.click(screen.getByRole('option', { name: 'Task observations' }));
    expect(within(events).getByText('Task submitted')).toBeVisible();
    expect(
      within(events).queryByText('Worker readiness observed'),
    ).not.toBeInTheDocument();
  });

  it('reports an expired diagnostics snapshot without exposing transport details', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'getOperation').mockResolvedValue(
      api.parseOperation(operation({ state: 'COMPLETED' }), runId, null),
    );
    const diagnostics = vi
      .spyOn(api, 'getOperationDiagnostics')
      .mockRejectedValue(new ApiError('Private response detail', 404));
    render(<LiveWorkerMonitor acceptedRunId={runId} />);
    await user.click(
      await screen.findByRole('button', { name: 'Download diagnostics' }),
    );
    expect(diagnostics).toHaveBeenCalledWith(runId, expect.any(AbortSignal));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The server no longer retains this run. Use the local CLI',
    );
    expect(
      screen.queryByText('Private response detail'),
    ).not.toBeInTheDocument();
  });

  it.each([
    {
      status: 'INCONCLUSIVE',
      fallback: true,
      workers: 1,
      reason: 'budget',
      label: 'Fallback · 1 worker',
    },
    {
      status: 'SELECTED',
      fallback: false,
      workers: 2,
      reason: 'measured',
      label: 'Selected · 2 workers',
    },
  ])(
    'replaces the previous run and shows $label with terminal unknowns',
    async ({ label, ...selection }) => {
      const progress = {
        total: 8,
        pending: 0,
        succeeded: 2,
        failed: 0,
        unknown: 3,
        not_started: 3,
      };
      const terminal = api.parseOperation(
        operation({
          run_id: otherRunId,
          dataset_id: 'second-dataset',
          state: 'UNCONFIRMED',
          mode: 'adaptive',
          phase: 'execution',
          requested_workers: null,
          final_execution_id: poolId,
          cancel_requested: true,
          selection: { ...selection, profiled_inputs: 8 },
          progress,
          pool: {
            execution_id: poolId,
            requested_workers: selection.workers,
            trial: null,
            state: 'UNCONFIRMED',
            progress,
            observed_workers: [],
          },
          coverage: 'best_effort_with_gaps',
          transport_loss_count_unquantified: true,
        }),
        otherRunId,
        null,
      );
      const get = vi
        .spyOn(api, 'getOperation')
        .mockImplementation((id, after) => {
          if (id === otherRunId) return Promise.resolve(terminal);
          const body = after === null ? operation() : operation({ events: [] });
          return Promise.resolve(api.parseOperation(body, runId, after));
        });
      const user = userEvent.setup();
      vi.spyOn(api, 'getRetainedOperations').mockResolvedValue([
        ...retainedRuns,
      ]);
      render(<LiveWorkerMonitor />);
      await user.click(
        screen.getByRole('button', { name: 'Browse retained runs' }),
      );
      const picker = await screen.findByRole('combobox', {
        name: 'Retained operational run',
      });
      await user.click(picker);
      await user.click(screen.getByRole('option', { name: /browser-test/ }));
      await screen.findByText(runId);
      const oldSignal = get.mock.calls[0]?.[2];
      await user.click(picker);
      await user.click(screen.getByRole('option', { name: /second-dataset/ }));
      expect(
        await screen.findByText('Terminal snapshot · Outcome unconfirmed'),
      ).toBeVisible();
      expect(oldSignal?.aborted).toBe(true);
      expect(get).toHaveBeenLastCalledWith(
        otherRunId,
        null,
        expect.any(AbortSignal),
      );
      expect(screen.queryByText(/browser-test/)).not.toBeInTheDocument();
      expect(screen.getByText(label)).toBeVisible();
      expect(
        screen.getByText('Cancellation requested.', { exact: true }),
      ).toBeVisible();
      expect(
        screen.getByText('Delivery loss could not be fully counted.'),
      ).toBeVisible();
      expect(screen.getByRole('progressbar')).toHaveAttribute('value', '2');
      await user.click(screen.getByRole('button', { name: 'Detach' }));
      expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Refresh retained runs' }),
      ).toHaveFocus();
    },
  );
});
