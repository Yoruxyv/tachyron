import { useCallback, useEffect, useRef, useState } from 'react';

import { getHealth } from '@/api/health';

/**
 * Share validated connection evidence without implying full service readiness.
 * @param verifiedResponseAt - Monotonic time of the latest verified API response.
 * @returns Verified connection state, timestamps, and a check action.
 */
export function useApiHealth(verifiedResponseAt = 0) {
  const [status, setStatus] = useState('Not checked');
  const [checking, setChecking] = useState(false);
  const [failedAt, setFailedAt] = useState(0);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    if (verifiedResponseAt > failedAt) setStatus('API online');
  }, [verifiedResponseAt, failedAt]);
  useEffect(
    () => () => {
      request.current?.abort();
      request.current = null;
    },
    [],
  );
  const report = useCallback((online: boolean) => {
    if (online) {
      setStatus('API online');
    } else {
      setFailedAt(performance.now());
      setStatus(
        'API unavailable. Check that the local server is running, then retry.',
      );
    }
  }, []);
  const check = useCallback(async () => {
    if (request.current) return false;
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    try {
      await getHealth(controller.signal);
      if (!controller.signal.aborted) report(true);
      return !controller.signal.aborted;
    } catch {
      if (!controller.signal.aborted) report(false);
      return false;
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setChecking(false);
    }
  }, [report]);
  return { status, checking, failedAt, check, report };
}
