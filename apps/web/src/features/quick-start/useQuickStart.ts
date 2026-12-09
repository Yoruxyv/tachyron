import { useEffect, useState } from 'react';

import type { getQuickStartDeployment } from '@/api/distributed';

import { deploymentGuide, distributedGuides, standaloneSteps } from './steps';

/** Persist only the user's decision to finish or dismiss this version of the tour. */
export const quickStartKey = 'tachyron.quick-start.v1';

/** Own the welcome screen, step navigation, replay, and optional local persistence. */
export function useQuickStart(operatorToken: string) {
  const [index, setIndex] = useState<number | null>(() => {
    try {
      const outcome = localStorage.getItem(quickStartKey);
      return outcome === 'dismissed' || outcome === 'completed' ? null : -1;
    } catch {
      return -1;
    }
  });

  const [deployment, setDeployment] = useState<Awaited<
    ReturnType<typeof getQuickStartDeployment>
  > | null>(null);
  const open = index !== null;
  useEffect(() => {
    if (!open) return;
    const owner = new AbortController();

    async function identify() {
      try {
        const { getQuickStartDeployment } = await import('@/api/distributed');
        if (owner.signal.aborted) return;
        const signal = AbortSignal.any([
          owner.signal,
          AbortSignal.timeout(5000),
        ]);
        const detected = await getQuickStartDeployment(operatorToken, signal);
        if (!owner.signal.aborted) setDeployment(detected);
      } catch {
        if (!owner.signal.aborted)
          setDeployment({ mode: 'unavailable', unlocked: false });
      }
    }

    void identify();
    return () => owner.abort();
  }, [open, operatorToken]);

  const mode = deployment?.mode;
  const distributed =
    mode === 'batch' || mode === 'stream' ? distributedGuides[mode] : null;
  const guidance = distributed?.steps ?? standaloneSteps;
  const steps = deployment?.unlocked ? guidance.slice(1) : guidance;
  const stepCount = steps.length;
  const visibleIndex = index === null ? null : Math.min(index, stepCount - 1);
  const step = visibleIndex === null ? undefined : steps[visibleIndex];

  function close(outcome: 'dismissed' | 'completed') {
    try {
      localStorage.setItem(quickStartKey, outcome);
    } catch {
      // Storage restrictions must leave dismissal and replay usable in this tab.
    }
    setIndex(null);
    setDeployment(null);
  }

  return {
    index: visibleIndex,
    step,
    previewView: mode === 'standalone' ? step?.view : undefined,
    stepCount,
    loading: deployment === null,
    title: distributed?.title ?? 'Welcome to Tachyron',
    intro:
      distributed?.intro ??
      (mode === 'unavailable'
        ? 'The deployment mode is unavailable. Use the setup guide or continue with the standalone tour.'
        : 'Take a guided look at configuring workloads, reading benchmark results, and checking worker activity. You can replay Quick Start from the sidebar anytime.'),
    guide:
      distributed?.guide ?? (mode === 'unavailable' ? deploymentGuide : null),
    replay: () => {
      setDeployment(null);
      setIndex(-1);
    },
    next: () =>
      setIndex((current) =>
        current === null || deployment === null
          ? current
          : Math.min(current + 1, stepCount - 1),
      ),
    back: () =>
      setIndex(visibleIndex === null ? null : Math.max(visibleIndex - 1, -1)),
    close,
  };
}
