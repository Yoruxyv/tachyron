import { describe, expect, it, vi } from 'vitest';

import {
  ApiError,
  getDatasets,
  getDetail,
  getJob,
  startJob,
} from '@/api/benchmarks';
import {
  parseHistoryDetail,
  parseHistoryItem,
  parseJob,
  parseMetrics,
  parseWorkerCounts,
} from '@/api/decode';

import { dataset, detail, job, metrics, request, summaries } from './fixtures';

describe('benchmark API boundary', () => {
  it.each([
    'resize-grayscale-v1',
    'resize-rgb-v1',
    'resize-gaussian-blur-v1',
    'resize-edge-detection-v1',
  ])('reads saved operation identity %s in list and detail', (operation) => {
    const saved = { ...job(), request: { ...request, operation } };
    expect(
      parseHistoryItem({ job: saved, summaries: null }).job.request.operation,
    ).toBe(operation);
    expect(
      parseHistoryDetail({ ...detail, job: saved }).job.request.operation,
    ).toBe(operation);
  });

  it.each([
    undefined,
    null,
    1,
    'toString',
    'resize-rgb-v2',
    'resize-edge-detection-v2',
  ])('refuses invalid benchmark operation metadata (%s)', (operation) => {
    expect(() =>
      parseHistoryItem({
        job: { ...job(), request: { ...request, operation } },
        summaries: null,
      }),
    ).toThrow('invalid response');
  });

  it('reads typed datasets and preserves the server-owned workload metadata', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(Response.json([dataset])),
    );
    await expect(getDatasets(new AbortController().signal)).resolves.toEqual([
      dataset,
    ]);
  });

  it('submits the exact backend contract and a stable idempotency key', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(job(), { status: 202 }));
    vi.stubGlobal('fetch', fetchMock);
    await expect(
      startJob(request, 'key-1', new AbortController().signal),
    ).resolves.toEqual(job());
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify(request),
        headers: expect.objectContaining({ 'Idempotency-Key': 'key-1' }),
      }),
    );
  });

  it('keeps a benchmark acknowledgement with a different pipeline unverified', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn<typeof fetch>()
        .mockResolvedValue(Response.json(job(), { status: 202 })),
    );
    await expect(
      startJob(
        { ...request, operation: 'resize-rgb-v1' },
        'key-1',
        new AbortController().signal,
      ),
    ).rejects.toMatchObject({ status: 0 });
  });

  it.each([404, 409, 422, 429, 503, 500])(
    'sanitizes HTTP %i and retains bounded retry timing',
    async (status) => {
      vi.stubGlobal(
        'fetch',
        vi.fn<typeof fetch>().mockResolvedValue(
          new Response('private traceback and secret path', {
            status,
            headers: { 'Retry-After': '3' },
          }),
        ),
      );
      await expect(
        getJob(job().id, new AbortController().signal),
      ).rejects.toMatchObject({ status, retryAfter: 3000 });
      await expect(
        getJob(job().id, new AbortController().signal),
      ).rejects.not.toThrow('private');
    },
  );

  it('passes unmount cancellation and bounds requests to ten seconds', async () => {
    const timeout = vi.spyOn(AbortSignal, 'timeout');
    const controller = new AbortController();
    controller.abort();
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockImplementation((_url, options) => {
        expect(options?.signal?.aborted).toBe(true);
        return Promise.reject(new DOMException('Aborted', 'AbortError'));
      }),
    );
    await expect(getDatasets(controller.signal)).rejects.toThrow('Aborted');
    expect(timeout).toHaveBeenCalledWith(10000);
  });

  it('rejects invalid response shapes instead of fabricating metrics', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(Response.json({ job: null })),
    );
    await expect(
      getDetail(job().id, new AbortController().signal),
    ).rejects.toBeInstanceOf(ApiError);
    expect(() => parseJob({ ...job(), state: 'SUCCESS' })).toThrow();
    expect(() => parseJob({ ...job(), completed_batches: 25 })).toThrow();
    expect(() => parseMetrics({ ...metrics, summaries: [] })).toThrow();
    expect(() =>
      parseMetrics({
        ...metrics,
        summaries: [metrics.summaries[0], ...metrics.summaries.slice(0, 3)],
      }),
    ).toThrow();
    expect(() => parseMetrics({ ...metrics, schema_version: 2 })).toThrow();
  });

  it('preserves explicit missing observations and accepts CPU above one core', () => {
    const parsed = parseMetrics({
      ...metrics,
      summaries: metrics.summaries.map((summary) => ({
        ...summary,
        cpu_mean_core_percent: null,
        rss_peak_mib: null,
      })),
    });
    expect(parsed.summaries[0]?.cpu_mean_core_percent).toBeNull();
    expect(parseMetrics(metrics).summaries[3]?.cpu_mean_core_percent).toBe(560);
  });

  it('checks custom evidence against the saved schedule and requires a measured baseline for ratios', () => {
    const target = {
      ...job('COMPLETED'),
      request: { ...request, worker_counts: [3, 9] },
      total_batches: 12,
      completed_batches: 12,
    };
    const result = {
      ...metrics,
      schema_version: 2,
      experiment: {
        ...metrics.experiment,
        experiment_id: target.id,
        config: { worker_counts: [3, 9] },
      },
      summaries: summaries.slice(0, 2).map((row, index) => ({
        ...row,
        workers: index ? 9 : 3,
        speedup: null,
        efficiency_percent: null,
      })),
    };
    expect(
      parseHistoryDetail({ job: target, result }).result?.summaries.map(
        (row) => row.workers,
      ),
    ).toEqual([3, 9]);
    expect(() =>
      parseHistoryDetail({
        job: { ...target, request: { ...request, worker_counts: [1, 9] } },
        result,
      }),
    ).toThrow();
    expect(() =>
      parseMetrics({
        ...result,
        summaries: result.summaries.map((row) => ({ ...row, speedup: 1 })),
      }),
    ).toThrow();
    expect(() =>
      parseHistoryDetail({
        job: target,
        result: {
          ...result,
          summaries: result.summaries.map((row) => ({
            ...row,
            measured_count: 4,
          })),
        },
      }),
    ).toThrow();
  });

  it.each(
    [[], [1, 1], [17], [0], [1.5], [true], ['9']].map((counts) => ({ counts })),
  )('rejects invalid worker-count list $counts', ({ counts }) => {
    expect(() => parseWorkerCounts(counts)).toThrow();
  });

  it('normalizes unordered valid counts', () => {
    expect(parseWorkerCounts([9, 1, 3])).toEqual([1, 3, 9]);
  });

  it('rejects a valid result for a different saved benchmark', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(Response.json(detail)),
    );
    await expect(
      getDetail(
        '00000000-0000-4000-8000-000000000002',
        new AbortController().signal,
      ),
    ).rejects.toBeInstanceOf(ApiError);
  });

  it('reads saved evidence without changing its comparison context', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(Response.json(detail)),
    );
    await expect(
      getDetail(job().id, new AbortController().signal),
    ).resolves.toEqual(detail);
  });
});
