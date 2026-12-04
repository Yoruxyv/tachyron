import { useState } from 'react';

import { steps } from './steps';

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

  function close(outcome: 'dismissed' | 'completed') {
    try {
      localStorage.setItem(quickStartKey, outcome);
    } catch {
      // Storage restrictions must leave dismissal and replay usable in this tab.
    }
    setIndex(null);
  }

  return {
    index,
    step: index === null ? undefined : steps[index],
    replay: () => setIndex(-1),
    next: () =>
      setIndex((current) =>
        current === null ? null : Math.min(current + 1, steps.length - 1),
      ),
    back: () =>
      setIndex((current) =>
        current === null ? null : Math.max(current - 1, -1),
      ),
    close,
  };
}
