import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import App from '@/App';
import * as api from '@/api/benchmarks';
import * as diagnostics from '@/api/diagnostics';
import * as healthApi from '@/api/health';
import JobForm from '@/features/benchmarks/experiments/JobForm';
import JobProgress from '@/features/benchmarks/experiments/JobProgress';
import Results, { Kpis } from '@/features/benchmarks/results/Results';
import WorkspaceStatus from '@/features/diagnostics/WorkspaceStatus';
import { useApiHealth } from '@/features/diagnostics/hooks/useApiHealth';
import { quickStartKey } from '@/features/quick-start/useQuickStart';

import { dataset, detail, job, request } from './fixtures';

vi.mock('@/features/benchmarks/results/Charts', () => ({
  default: () => <p>Charts loaded</p>,
}));

beforeEach(() => {
  localStorage.setItem(quickStartKey, 'dismissed');
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
  vi.spyOn(api, 'getDatasets').mockResolvedValue([dataset]);
  vi.spyOn(api, 'getHistory').mockResolvedValue([]);
  vi.spyOn(healthApi, 'getHealth').mockResolvedValue({ status: 'ok' });
});

/**
 * Expose API status transitions to the component test renderer.
 *
 * @returns The rendered view for the current inputs.
 */
function WorkspaceStatusHarness() {
  const health = useApiHealth();
  return <WorkspaceStatus health={health} />;
}

describe('dashboard behavior', () => {
  it.each([
    [0, 'Mean of 0 measured runs'],
    [1, 'Mean of 1 measured run'],
    [5, 'Mean of 5 measured runs'],
  ])('formats the time KPI for %i measured runs', (count, label) => {
    render(
      <Kpis
        detail={
          detail.result
            ? {
                ...detail,
                result: {
                  ...detail.result,
                  summaries: detail.result.summaries.map((row) => ({
                    ...row,
                    measured_count: count,
                  })),
                },
              }
            : null
        }
        selected={1}
      />,
    );
    expect(screen.getByText(label)).toBeVisible();
  });

  it('keeps measured timings visible when a custom comparison omits the baseline', () => {
    const result = detail.result;
    if (!result) throw new Error('Expected measured fixture data');
    render(
      <Kpis
        detail={{
          ...detail,
          result: {
            ...result,
            schema_version: 2,
            summaries: result.summaries
              .filter((row) => row.workers !== 1)
              .map((row) => ({
                ...row,
                speedup: null,
                efficiency_percent: null,
              })),
          },
        }}
        selected={2}
      />,
    );
    expect(
      within(screen.getByRole('region', { name: 'Execution time' })).getByText(
        '4',
      ),
    ).toBeVisible();
    for (const name of ['Parallel speedup', 'Scaling efficiency']) {
      const card = within(screen.getByRole('region', { name }));
      expect(card.getByText('Unavailable')).toBeVisible();
      expect(card.getByText('One-worker baseline unavailable')).toBeVisible();
    }
  });
  it('consolidates identical history and evidence errors while retaining separate failures', async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, '', '/#history');
    vi.mocked(api.getHistory).mockResolvedValue([
      { job: detail.job, summaries: detail.result?.summaries ?? null },
    ]);
    vi.spyOn(api, 'getDetail').mockResolvedValue(detail);
    render(<App />);
    await waitFor(() =>
      expect(
        within(
          screen.getByRole('region', { name: 'Recorded experiments' }),
        ).getByRole('button', { name: /test-images/ }),
      ).toHaveAttribute('aria-pressed', 'true'),
    );
    vi.mocked(api.getHistory).mockRejectedValue(
      new api.ApiError('History connection unavailable'),
    );
    vi.mocked(api.getDetail).mockRejectedValue(
      new api.ApiError('History connection unavailable'),
    );
    await user.click(screen.getByRole('button', { name: 'Refresh history' }));
    expect(
      await screen.findAllByText('History connection unavailable'),
    ).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Retry history' })).toBeVisible();
    expect(
      screen.queryByRole('button', { name: 'Retry evidence' }),
    ).not.toBeInTheDocument();
    vi.mocked(api.getDetail).mockRejectedValue(
      new api.ApiError('Evidence record unavailable'),
    );
    await user.click(screen.getByRole('button', { name: 'Retry history' }));
    expect(
      await screen.findByText('Evidence record unavailable'),
    ).toBeVisible();
    expect(
      screen.getByRole('button', { name: 'Retry evidence' }),
    ).toBeVisible();
    expect(screen.getByText('History connection unavailable')).toBeVisible();
  });
  it.each([false, true])(
    'returns focus to the top and honors reduced motion (%s)',
    async (reduced) => {
      vi.stubGlobal(
        'matchMedia',
        vi.fn(() => ({ matches: reduced })),
      );
      const user = userEvent.setup();
      render(<App />);
      const pane = screen.getByRole('region', {
        name: 'Overview',
      });
      const scrollTo = vi.fn();
      Object.defineProperty(pane, 'scrollTo', { value: scrollTo });
      expect(
        screen.queryByRole('button', { name: 'Back to top ↑' }),
      ).not.toBeInTheDocument();
      pane.scrollTop = 400;
      fireEvent.scroll(pane);
      await user.click(screen.getByRole('button', { name: 'Back to top ↑' }));
      expect(scrollTo).toHaveBeenCalledExactlyOnceWith({
        top: 0,
        behavior: reduced ? 'auto' : 'smooth',
      });
      expect(screen.getByRole('main')).toHaveFocus();
    },
  );
  it('uses shared liveness, registry and recovered job state in the compact sidebar', async () => {
    const user = userEvent.setup();
    const probe = vi.spyOn(diagnostics, 'diagnoseEndpoint').mockResolvedValue({
      status: 200,
      headersMs: 1.5,
      detail: 'Status: ok',
      verified: true,
    });
    sessionStorage.setItem(
      'tachyron.active.v1',
      JSON.stringify({ id: job().id }),
    );
    vi.spyOn(api, 'getJob').mockResolvedValue(job('RUNNING'));
    render(<App />);
    const sidebar = screen.getByRole('complementary');
    expect(await within(sidebar).findByText('API online')).toBeVisible();
    expect(
      within(sidebar).queryByText('Liveness only'),
    ).not.toBeInTheDocument();
    expect(
      within(sidebar).queryByText(/registered dataset/),
    ).not.toBeInTheDocument();
    expect(healthApi.getHealth).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('link', { name: 'API Diagnostics' }));
    await screen.findByText('Diagnostics finished');
    expect(healthApi.getHealth).toHaveBeenCalledTimes(1);
    expect(probe).toHaveBeenCalledTimes(3);
    expect(
      screen.queryByText(/Single-host process-pool measurements/),
    ).not.toBeInTheDocument();
    probe.mockResolvedValue({
      status: null,
      headersMs: null,
      detail: 'No HTTP response',
      verified: false,
    });
    await user.click(
      screen.getByRole('button', { name: 'Refresh diagnostics' }),
    );
    expect(await within(sidebar).findByText('API offline')).toBeVisible();
    expect(
      within(sidebar).queryByText(/registered dataset/),
    ).not.toBeInTheDocument();
    expect(screen.getAllByText('No HTTP response')).toHaveLength(3);
  });

  it('distinguishes an unavailable registry from an empty registered dataset list', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getDatasets).mockRejectedValueOnce(
      new api.ApiError('Registry unavailable', 503),
    );
    render(<App />);
    await screen.findByText('Registry unavailable');
    expect(
      within(screen.getByRole('complementary')).queryByText(
        /registered dataset/,
      ),
    ).not.toBeInTheDocument();

    vi.mocked(api.getDatasets).mockResolvedValue([]);
    await user.click(screen.getByRole('button', { name: 'Retry datasets' }));
    expect(await screen.findByText(/No datasets registered/)).toBeVisible();
  });
  it('shares registered dataset selection between header, quick form and experiment navigation', async () => {
    const user = userEvent.setup();
    const second = { ...dataset, dataset_id: 'second-images' };
    vi.mocked(api.getDatasets).mockResolvedValue([dataset, second]);
    render(<App />);
    const header = await screen.findByRole('combobox', {
      name: 'Select benchmark dataset',
    });
    await waitFor(() => expect(header).toHaveValue(dataset.dataset_id));
    await user.click(header);
    await user.click(screen.getByRole('option', { name: second.dataset_id }));
    expect(screen.getByRole('combobox', { name: 'Dataset' })).toHaveValue(
      second.dataset_id,
    );
    await user.click(screen.getByRole('button', { name: 'New experiment' }));
    const form = screen.getByRole('combobox', { name: 'Dataset' });
    expect(form).toHaveValue(second.dataset_id);
    await user.click(form);
    await user.click(
      screen.getByRole('option', { name: new RegExp(dataset.dataset_id) }),
    );
    expect(form).toHaveValue(dataset.dataset_id);
    expect(header).not.toBeInTheDocument();
    const operation = within(
      screen.getByRole('region', { name: 'Experiment Configuration' }),
    ).getByRole('combobox', { name: 'Processing operation' });
    await user.click(operation);
    const choices = screen.getAllByRole('option');
    expect(choices.map((choice) => choice.textContent)).toEqual([
      'Resize + Grayscale',
      'Resize + RGB',
      'Resize + Gaussian Blur',
      'Resize + Edge Detection',
    ]);
    await user.keyboard('{ArrowDown}{Enter}');
    expect(operation).toHaveValue('resize-rgb-v1');
    await user.click(screen.getByRole('link', { name: 'Overview' }));
    expect(
      screen.getByRole('combobox', { name: 'Select benchmark dataset' }),
    ).toHaveValue(dataset.dataset_id);
    await user.click(screen.getByText('Benchmark settings'));
    expect(
      within(
        screen.getByRole('region', { name: 'Quick experiment' }),
      ).getByRole('combobox', { name: 'Processing operation' }),
    ).toHaveValue('resize-grayscale-v1');
  });

  it('distinguishes same-name, same-size registrations and keeps their full IDs', async () => {
    const user = userEvent.setup();
    const first = 'import-000000000000000000000001cafefeed';
    const second = 'import-000000000000000000000002cafefeed';
    vi.mocked(api.getDatasets).mockResolvedValue([
      {
        ...dataset,
        dataset_id: first,
        display_name: 'Flowers',
        input_count: 8,
      },
      {
        ...dataset,
        dataset_id: second,
        display_name: 'Flowers',
        input_count: 8,
      },
    ]);
    render(<App />);
    const header = screen.getByRole('combobox', {
      name: 'Select benchmark dataset',
    });
    await waitFor(() => expect(header).toHaveValue(first));
    await user.click(header);
    expect(
      screen.getAllByRole('option').map((option) => option.textContent),
    ).toEqual([
      'Flowers · 8 images · ID 1cafefeed',
      'Flowers · 8 images · ID 2cafefeed',
    ]);
    await user.click(screen.getByRole('option', { name: /2cafefeed/ }));
    const configuration = screen.getByRole('combobox', {
      name: 'Dataset',
    });
    expect(header).toHaveValue(second);
    expect(configuration).toHaveValue(second);
    await user.click(configuration);
    await user.click(screen.getByRole('option', { name: /1cafefeed/ }));
    expect(configuration).toHaveValue(first);
    expect(header).toHaveValue(first);
  });

  it('locks both dataset controls to an unconfirmed recovered submission', async () => {
    sessionStorage.setItem(
      'tachyron.active.v1',
      JSON.stringify({ key: 'recover-parity', request }),
    );
    render(<App />);
    const header = await screen.findByRole('combobox', {
      name: 'Select benchmark dataset',
    });
    await waitFor(() => expect(header).toHaveValue(request.dataset_id));
    expect(header).toBeDisabled();
    expect(screen.getByRole('combobox', { name: 'Dataset' })).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Retry same submission' }),
    ).toBeEnabled();
  });

  it('reopens compact benchmark settings after invalid hidden dimensions without submitting', async () => {
    const user = userEvent.setup();
    const submit = vi.spyOn(api, 'startJob');
    render(<App />);
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Dataset' })).toHaveValue(
        dataset.dataset_id,
      ),
    );
    const disclosure = screen.getByText('Benchmark settings');
    await user.click(disclosure);
    await user.clear(screen.getByLabelText('Width (px)'));
    await user.type(screen.getByLabelText('Width (px)'), '4097');
    await user.click(disclosure);
    expect(screen.getByLabelText('Width (px)')).not.toBeVisible();
    await user.click(screen.getByRole('button', { name: /Run experiment/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'dimensions from 1 to 4096',
    );
    expect(screen.getByLabelText('Width (px)')).toBeVisible();
    expect(submit).not.toHaveBeenCalled();
  });

  it('shows the overview history as a selectable table and never presents failed metrics as success', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHistory).mockResolvedValue([
      { job: job('FAILED'), summaries: detail.result?.summaries ?? null },
    ]);
    vi.spyOn(api, 'getDetail').mockResolvedValue({
      ...detail,
      job: job('FAILED'),
    });
    render(<App />);
    const table = await screen.findByRole('table');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((el) => el.textContent),
    ).toEqual(['Run', 'Operation', 'Workers', 'Time', 'Speedup', 'Status']);
    expect(within(table).getAllByText('Unavailable')).toHaveLength(2);
    expect(within(table).getByText('failed')).toBeVisible();
    await user.click(
      within(table).getByRole('button', { name: /test-images/ }),
    );
    expect(
      await screen.findByRole('heading', {
        level: 1,
        name: 'Scaling comparison',
      }),
    ).toBeVisible();
    expect(screen.queryByText('Measured results')).not.toBeInTheDocument();
  });
  it('retains saved evidence and worker inspection across view changes and focuses history search', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHistory).mockResolvedValue([
      { job: detail.job, summaries: detail.result?.summaries ?? null },
    ]);
    vi.spyOn(api, 'getDetail').mockResolvedValue(detail);
    render(<App />);
    await user.click(
      await screen.findByRole('button', { name: /test-images/ }),
    );
    expect(
      await screen.findByRole('heading', {
        level: 1,
        name: 'Scaling comparison',
      }),
    ).toBeVisible();
    expect(
      await screen.findByRole('link', { name: /Open raw API evidence/ }),
    ).toHaveAttribute('href', `/api/benchmarks/${detail.job.id}`);
    await user.click(screen.getByRole('button', { name: /^8\s*workers$/ }));
    await user.click(screen.getByRole('link', { name: 'Search History' }));
    await waitFor(() =>
      expect(
        screen.getByRole('searchbox', { name: 'Search runs' }),
      ).toHaveFocus(),
    );
    expect(
      screen.queryByRole('combobox', { name: 'Saved comparison' }),
    ).not.toBeInTheDocument();
    expect(
      within(
        screen.getByRole('region', { name: 'Recorded experiments' }),
      ).getByRole('button', { name: /test-images/ }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(
      screen.getByRole('button', { name: /^8\s*workers$/ }),
    ).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('link', { name: 'Overview' }));
    expect(
      screen.getByRole('button', { name: /^8\s*workers$/ }),
    ).toHaveAttribute('aria-pressed', 'true');
    await user.keyboard('{Control>}k{/Control}');
    await waitFor(() =>
      expect(
        screen.getByRole('searchbox', { name: 'Search runs' }),
      ).toHaveFocus(),
    );
  });

  it('searches named and imported datasets and only matches meaningful identifier queries', async () => {
    const id = 'import-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
    const named = { ...dataset, dataset_id: id, display_name: 'Camera sample' };
    const record = {
      ...detail.job,
      request: { ...detail.job.request, dataset_id: id },
    };
    const registered = {
      ...detail.job,
      id: 'f2822406-b29f-4cfd-a770-eca838bda0d1',
      request: { ...detail.job.request, dataset_id: 'import-test-images' },
    };
    const oldId = 'import-cdefabcd12345678abcdef9876543210';
    const unregistered = {
      ...detail.job,
      id: '89c61e82-a92a-44b9-95d1-46625fcda2a8',
      request: { ...detail.job.request, dataset_id: oldId },
    };
    vi.mocked(api.getDatasets).mockResolvedValue([
      named,
      { ...dataset, dataset_id: registered.request.dataset_id },
    ]);
    vi.mocked(api.getHistory).mockResolvedValue([
      { job: record, summaries: detail.result?.summaries ?? null },
      { job: registered, summaries: detail.result?.summaries ?? null },
      { job: unregistered, summaries: null },
    ]);
    vi.spyOn(api, 'getDetail').mockResolvedValue({ ...detail, job: record });
    window.history.replaceState(null, '', '/#history');
    const user = userEvent.setup();
    render(<App />);
    const list = screen.getByRole('region', { name: 'Recorded experiments' });
    const row = await within(list).findByRole('button', {
      name: /Camera sample/,
    });
    expect(within(row).getByText('Camera sample')).toHaveAttribute('title', id);
    const inspectorId = await within(
      screen.getByRole('region', { name: 'Selected run' }),
    ).findByText(id, { selector: 'code' });
    expect(inspectorId).toBeVisible();
    const provenance = screen.getByText(
      'Recorded environment and evidence IDs',
    );
    const provenanceId = screen
      .getAllByText(id, { selector: 'code' })
      .find((identifier) => identifier.closest('details'));
    expect(provenanceId).toBeDefined();
    expect(provenanceId).not.toBeVisible();
    await user.click(provenance);
    expect(provenanceId).toBeVisible();
    const search = screen.getByRole('searchbox', { name: 'Search runs' });
    expect(search).toHaveAttribute(
      'placeholder',
      'Search dataset name or run ID',
    );
    for (const query of [
      'AmErA',
      id,
      record.id,
      record.id.slice(0, 8).toUpperCase(),
    ]) {
      await user.clear(search);
      await user.type(search, query);
      expect(
        within(list).getByRole('button', { name: /Camera sample/ }),
      ).toBeVisible();
      expect(
        within(list).queryByRole('button', { name: /test-images/ }),
      ).not.toBeInTheDocument();
    }
    await user.clear(search);
    await user.type(search, 'IMAGES');
    expect(
      within(list).getByRole('button', { name: /test-images/ }),
    ).toBeVisible();
    for (const query of ['aaaaaaaaaaaaaa', '-b29f-4cfd-', 'missing']) {
      await user.clear(search);
      await user.type(search, query);
      expect(within(list).getByText(/No runs match/)).toBeVisible();
    }
    await user.clear(search);
    await user.type(search, oldId);
    expect(
      within(list).getByRole('button', { name: /Imported dataset · cdefabcd/ }),
    ).toBeVisible();
    await user.click(screen.getByRole('link', { name: /^Compare$/ }));
    await user.click(
      screen.getByRole('combobox', { name: 'Saved comparison' }),
    );
    expect(screen.getByRole('option', { name: /Camera sample/ })).toBeVisible();
    expect(
      screen.getByRole('option', { name: /Imported dataset · cdefabcd/ }),
    ).toBeVisible();
  });

  it('keeps dataset and history retries independent and exposes the empty registry', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getDatasets).mockRejectedValueOnce(
      new api.ApiError('Datasets unavailable', 503),
    );
    vi.mocked(api.getHistory).mockRejectedValueOnce(
      new api.ApiError('History unavailable', 503),
    );
    render(<App />);
    await screen.findByText('Datasets unavailable');
    expect(screen.getByText('Datasets unavailable')).toBeVisible();
    expect(screen.getByText('History unavailable')).toBeVisible();
    expect(
      await screen.findByRole('heading', {
        name: 'API requests need attention',
      }),
    ).toBeVisible();
    expect(screen.queryAllByRole('alert')).toHaveLength(0);
    expect(
      screen.getByText(
        'An API request failed. Recovery actions are available.',
      ),
    ).toHaveAttribute('aria-live', 'polite');
    vi.mocked(api.getDatasets).mockResolvedValue([]);
    await user.click(screen.getByRole('button', { name: 'Retry datasets' }));
    expect(await screen.findByText(/No datasets registered/)).toBeVisible();
    expect(screen.getByText('History unavailable')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Retry history' }));
    await waitFor(() =>
      expect(screen.queryByText('History unavailable')).not.toBeInTheDocument(),
    );
    expect(
      screen.getByRole('button', { name: /Run experiment/ }),
    ).toBeDisabled();
  });

  it('recovers an active job without restarting polling on navigation and preserves cancellation announcements', async () => {
    const user = userEvent.setup();
    sessionStorage.setItem(
      'tachyron.active.v1',
      JSON.stringify({ id: job().id }),
    );
    const getJob = vi.spyOn(api, 'getJob').mockResolvedValue(job('RUNNING'));
    const startJob = vi.spyOn(api, 'startJob');
    vi.spyOn(api, 'cancelJob').mockResolvedValue(job('CANCELLED'));
    render(<App />);
    expect(
      await screen.findByRole('link', { name: 'View job progress' }),
    ).toBeVisible();
    const pollingSignal = getJob.mock.calls[0]?.[1];
    expect(pollingSignal).toBeDefined();
    await user.click(screen.getByRole('link', { name: /^Experiments/ }));
    expect(pollingSignal?.aborted).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Cancel experiment' }));
    expect(await screen.findByText(/CANCELLED ·/)).toBeVisible();
    expect(
      screen.queryByRole('link', { name: 'View job progress' }),
    ).not.toBeInTheDocument();
    expect(startJob).not.toHaveBeenCalled();
    expect(pollingSignal?.aborted).toBe(true);
  });

  it('shows honest empty metrics and registered controls with no synthetic results', async () => {
    render(<App />);
    expect(
      screen.getByRole('heading', { level: 1, name: 'Overview' }),
    ).toBeVisible();
    expect(await screen.findByText(/No benchmark runs yet/)).toBeVisible();
    expect(screen.getAllByText('Unavailable')).toHaveLength(4);
    expect(screen.getByRole('combobox', { name: 'Dataset' })).toHaveValue(
      dataset.dataset_id,
    );
    expect(screen.getByText('1 · 2 · 4 · 8 workers')).toBeVisible();
  });

  it.each([
    undefined,
    {
      ...request,
      width: 17,
      height: 19,
      operation: 'resize-rgb-v1' as const,
      seed: 7,
      sampling_interval: 0.25,
      tiny: true,
      repetitions: 1,
    },
  ])('submits defaults or the exact retained request (%j)', async (pending) => {
    const user = userEvent.setup();
    const submit = vi.fn().mockResolvedValue(undefined);
    render(
      <JobForm
        datasets={[dataset]}
        datasetId={dataset.dataset_id}
        selectDataset={vi.fn()}
        disabled={false}
        pending={pending}
        submit={submit}
      />,
    );
    const expected = pending ?? request;
    expect(
      screen.getByRole('combobox', { name: 'Processing operation' }),
    ).toHaveValue(expected.operation);
    expect(screen.getByLabelText('Width (px)')).toHaveValue(expected.width);
    expect(screen.getByLabelText('Height (px)')).toHaveValue(expected.height);
    expect(
      screen.getByLabelText('Measured repetitions per configuration'),
    ).toHaveValue(expected.repetitions);
    await user.click(screen.getByText('Benchmark methodology'));
    expect(
      screen.getByText(
        new RegExp(
          `seed ${expected.seed} · resource sampling every ${expected.sampling_interval} s`,
          'u',
        ),
      ),
    ).toBeVisible();
    await user.click(
      screen.getByRole('button', {
        name: pending ? 'Retry same submission' : /Run experiment/,
      }),
    );
    expect(submit).toHaveBeenCalledExactlyOnceWith(expected);
  });

  it('validates controls before submission and does not invent a worker request field', async () => {
    const user = userEvent.setup();
    const submit = vi
      .fn<(request: Parameters<typeof api.startJob>[0]) => Promise<void>>()
      .mockResolvedValue(undefined);
    render(
      <JobForm
        datasets={[dataset]}
        datasetId={dataset.dataset_id}
        selectDataset={vi.fn()}
        disabled={false}
        pending={undefined}
        submit={submit}
      />,
    );
    await user.clear(screen.getByLabelText('Width (px)'));
    await user.type(screen.getByLabelText('Width (px)'), '4097');
    await user.click(screen.getByRole('button', { name: /Run experiment/ }));
    expect(screen.getByRole('alert')).toHaveTextContent(
      'dimensions from 1 to 4096',
    );
    expect(submit).not.toHaveBeenCalled();
    await user.clear(screen.getByLabelText('Width (px)'));
    await user.type(screen.getByLabelText('Width (px)'), '4');
    await user.click(screen.getByRole('button', { name: /Run experiment/ }));
    expect(submit).toHaveBeenCalledWith(
      expect.objectContaining({ width: 4, dataset_id: dataset.dataset_id }),
    );
    expect(submit.mock.calls[0]?.[0]).not.toHaveProperty('workers');
  });

  it('disables unavailable datasets and distinguishes failed job evidence', async () => {
    render(
      <JobForm
        datasets={[
          { ...dataset, error_code: 'dataset_unavailable', input_count: null },
        ]}
        datasetId=""
        selectDataset={vi.fn()}
        disabled={false}
        pending={undefined}
        submit={vi.fn()}
      />,
    );
    expect(
      screen.getByRole('button', { name: /Run experiment/ }),
    ).toBeDisabled();
    const user = userEvent.setup();
    await user.click(screen.getByRole('combobox', { name: 'Dataset' }));
    expect(screen.getByRole('option', { name: /unavailable/ })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });

  it('supports keyboard navigation, focus transfer, and real job acceptance', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'startJob').mockResolvedValue(job());
    vi.spyOn(api, 'getJob').mockResolvedValue(job('RUNNING'));
    render(<App />);
    await user.tab();
    expect(screen.getByRole('link', { name: 'Skip to content' })).toHaveFocus();
    const pane = screen.getByRole('region', { name: 'Overview' });
    pane.scrollTop = 120;
    fireEvent.scroll(pane);
    await user.click(screen.getByRole('link', { name: 'Experiments' }));
    const heading = await screen.findByRole('heading', {
      level: 1,
      name: 'Experiments',
    });
    expect(heading).toHaveFocus();
    expect(pane.scrollTop).toBe(0);
    await user.click(screen.getByRole('link', { name: 'Skip to content' }));
    expect(
      screen.getByRole('heading', { level: 1, name: 'Experiments' }),
    ).toBeVisible();
    expect(screen.getByRole('main')).toHaveFocus();
    await user.click(screen.getByRole('button', { name: /Run experiment/ }));
    expect(await screen.findByText(/RUNNING · 0 \/ 24/)).toBeVisible();
    expect(screen.getByRole('progressbar')).toHaveAttribute('value', '0');
    expect(
      screen.getByRole('button', { name: /Run experiment/ }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Cancel experiment' }),
    ).toBeEnabled();
  });

  it('shows complete persisted results with units, spread and theoretical baseline labels', async () => {
    render(<Results detail={detail} selected={4} select={vi.fn()} />);
    expect(screen.getByRole('table')).toBeVisible();
    expect(screen.getByText('CPU (% of 1 core)')).toBeVisible();
    expect(screen.getByText('Peak RSS (MiB)')).toBeVisible();
    expect(screen.getByText('Time mean ± SD (s)')).toBeVisible();
    expect(screen.getByText('Speedup / ideal')).toBeVisible();
    expect(await screen.findByText('Charts loaded')).toBeVisible();
  });

  it('keeps incomplete evidence unavailable and announces terminal failures', () => {
    render(
      <>
        <Results
          detail={{ ...detail, job: job('FAILED') }}
          selected={4}
          select={vi.fn()}
        />
        <JobProgress job={job('FAILED')} busy={false} cancel={vi.fn()} />
      </>,
    );
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'The experiment failed',
    );
    expect(
      screen.queryByRole('button', { name: 'Cancel experiment' }),
    ).not.toBeInTheDocument();
  });

  it('keeps the overview compact while exposing its measured table by keyboard-accessible disclosure', async () => {
    const user = userEvent.setup();
    render(<Results detail={detail} selected={4} select={vi.fn()} overview />);
    expect(screen.getByText('Measured results')).not.toBeVisible();
    await user.click(screen.getByText('Measured values and sample spread'));
    expect(screen.getByRole('table')).toBeVisible();
  });

  it('keeps health errors safe, permits retries, and aborts on unmount', async () => {
    vi.mocked(healthApi.getHealth).mockRestore();
    const user = userEvent.setup();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response('secret traceback', { status: 500 }))
      .mockResolvedValueOnce(Response.json({ status: 'ok' }));
    vi.stubGlobal('fetch', fetchMock);
    const { unmount } = render(<WorkspaceStatusHarness />);
    await user.click(
      screen.getByRole('button', {
        name: /^API .*\. Recheck API connection$/u,
      }),
    );
    expect(await screen.findByText('API offline')).toBeVisible();
    expect(screen.queryByText(/secret traceback/)).not.toBeInTheDocument();
    await user.click(
      screen.getByRole('button', {
        name: /^API .*\. Recheck API connection$/u,
      }),
    );
    expect(await screen.findByText('API online')).toBeVisible();
    let signal: AbortSignal | null | undefined;
    fetchMock.mockImplementation((_url, options) => {
      signal = options?.signal;
      return new Promise(() => {});
    });
    await user.click(
      screen.getByRole('button', {
        name: /^API .*\. Recheck API connection$/u,
      }),
    );
    unmount();
    expect(signal?.aborted).toBe(true);
  });
});
