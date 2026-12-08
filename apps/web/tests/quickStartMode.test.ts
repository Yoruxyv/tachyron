import { afterEach, describe, expect, it, vi } from 'vitest';

import { getQuickStartMode } from '@/api/distributed';

afterEach(() => vi.unstubAllGlobals());

describe('getQuickStartMode', () => {
  it.each([
    [401, 'batch', 'distributed_operator_required', 'batch'],
    [401, 'stream', 'distributed_operator_required', 'stream'],
    [401, 'unexpected', 'distributed_operator_required', 'unavailable'],
    [401, null, 'distributed_operator_required', 'unavailable'],
    [403, 'batch', 'request_forbidden', 'unavailable'],
    [404, null, 'distributed_disabled', 'standalone'],
    [404, null, 'not_found', 'unavailable'],
    [503, null, 'unavailable', 'unavailable'],
  ])(
    'maps HTTP %i with hint %s and detail %s to %s',
    async (status, hint, detail, expected) => {
      const headers = new Headers();
      if (hint !== null) headers.set('X-Tachyron-Deployment-Mode', hint);
      const fetchMock = vi
        .fn<typeof fetch>()
        .mockResolvedValue(Response.json({ detail }, { status, headers }));
      vi.stubGlobal('fetch', fetchMock);

      await expect(
        getQuickStartMode(new AbortController().signal),
      ).resolves.toBe(expected);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      const [request, init] = fetchMock.mock.lastCall ?? [];
      const requestHeaders = new Headers(init?.headers);
      expect(request).toBe('/api/distributed/v1/summary');
      expect(requestHeaders.get('X-Tachyron-Request')).toBe('1');
      expect(requestHeaders.has('Authorization')).toBe(false);
    },
  );
});
