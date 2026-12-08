import { useEffect, useState } from 'react';

import { deploymentGuide, distributedGuides, standaloneSteps } from './steps';

/** Persist only the user's decision to finish or dismiss this version of the tour. */
export const quickStartKey = 'tachyron.quick-start.v1';

/** Own the welcome screen, step navigation, replay, and optional local persistence. */
export function useQuickStart() {
  const [index, setIndex] = useState<number | null>(() => {
    try {
      const outcome = localStorage.getItem(quickStartKey);
      return outcome === 'dismissed' || outcome === 'completed' ? null : -1;
    } catch {
      return -1;
    }
  });

  const [mode, setMode] = useState<
    'batch' | 'stream' | 'standalone' | 'unavailable' | null
  >(null);
  const open = index !== null;
  useEffect(() => {
    if (!open) return;
    const owner = new AbortController();

    async function identify() {
      try {
        const { getQuickStartMode } = await import('@/api/distributed');
        if (owner.signal.aborted) return;
        const detected = await getQuickStartMode(owner.signal);
        if (!owner.signal.aborted) setMode(detected);
      } catch {
        if (!owner.signal.aborted) setMode('unavailable');
      }
    }

    void identify();
    return () => owner.abort();
  }, [open]);

  const distributed =
    mode === 'batch' || mode === 'stream' ? distributedGuides[mode] : null;
  const steps = distributed?.steps ?? standaloneSteps;
  const step = index === null ? undefined : steps[index];

  function close(outcome: 'dismissed' | 'completed') {
    try {
      localStorage.setItem(quickStartKey, outcome);
    } catch {
      // Storage restrictions must leave dismissal and replay usable in this tab.
    }
    setIndex(null);
    setMode(null);
  }

  return {
    index,
    step,
    previewView: mode === 'standalone' ? step?.view : undefined,
    stepCount: steps.length,
    loading: mode === null,
    title: distributed?.title ?? 'Welcome to Tachyron',
    intro:
      distributed?.intro ??
      (mode === 'unavailable'
        ? 'The deployment mode is unavailable. Use the setup guide or continue with the standalone tour.'
        : 'Take a guided look at configuring workloads, reading benchmark results, and checking worker activity. You can replay Quick Start from the sidebar anytime.'),
    guide:
      distributed?.guide ?? (mode === 'unavailable' ? deploymentGuide : null),
    replay: () => {
      setMode(null);
      setIndex(-1);
    },
    next: () =>
      setIndex((current) =>
        current === null || mode === null
          ? current
          : Math.min(current + 1, steps.length - 1),
      ),
    back: () =>
      setIndex((current) =>
        current === null ? null : Math.max(current - 1, -1),
      ),
    close,
  };
}
