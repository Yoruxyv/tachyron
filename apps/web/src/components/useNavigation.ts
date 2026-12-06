import { useCallback, useEffect, useState } from 'react';

import { isBenchmarkId } from '@/api/decode';

import { diagnosticView } from './distributedNavigation';

/** Workspace destinations addressable through the URL fragment. */
export type View =
  'overview' | 'experiments' | 'compare' | 'history' | 'api' | 'distributed';

const routeAliases = new Map<string, View>([
  ['local/overview', 'overview'],
  ['local/experiments', 'experiments'],
  ['local/compare', 'compare'],
  ['support/api', 'api'],
  ['local/history', 'history'],
]);
export const views: {
  id: View;
  title: string;
  subtitle: string;
  label: string;
}[] = [
  {
    id: 'overview',
    title: 'Overview',
    subtitle: 'How much faster do images process with more workers?',
    label: 'Overview',
  },
  {
    id: 'experiments',
    title: 'Experiments',
    subtitle: 'Configure a benchmark or process a dataset',
    label: 'Experiments',
  },
  {
    id: 'compare',
    title: 'Scaling comparison',
    subtitle: 'Measured worker efficiency and speedup',
    label: 'Compare',
  },
  {
    id: 'history',
    title: 'Benchmark history',
    subtitle: 'Persisted experiments and their measured evidence',
    label: 'History',
  },
  {
    id: 'api',
    title: 'API Diagnostics',
    subtitle: 'Connection diagnostics for your local benchmark server',
    label: 'API Diagnostics',
  },
  {
    id: 'distributed',
    title: 'Distributed workspace',
    subtitle:
      'Monitor authenticated workers, batch outcomes and stream delivery',
    label: 'Distributed',
  },
];

/**
 * Build a fragment for an experiment and optional worker results drilldown.
 *
 * @param id - Stable identifier of the selected or retained entity.
 * @param drilldown - Whether to link directly to all worker results.
 */
export function comparisonHref(id: string, drilldown = false) {
  const path = drilldown ? 'compare/workers' : 'compare';
  return `#${path}?experiment=${encodeURIComponent(id)}`;
}

/**
 * Decode supported workspace routes and comparison identifiers from a fragment.
 *
 * @param hash - Browser URL fragment containing the workspace route.
 * @returns Validated navigation evidence.
 */
export function parseNavigation(hash: string) {
  const [path = '', query] = hash.slice(1).split('?', 2);
  const workerResults = path === 'compare/workers';
  const diagnostic = diagnosticView(path);
  const destination = diagnostic ? 'distributed' : undefined;
  const view = workerResults
    ? 'compare'
    : (destination ??
      routeAliases.get(path) ??
      views.find((entry) => entry.id === path)?.id ??
      'overview');
  const ids = new URLSearchParams(query).getAll('experiment');
  const id = ids[0];
  const comparisonId =
    view === 'compare' && ids.length === 1 && id && isBenchmarkId(id)
      ? id.toLowerCase()
      : null;
  return { view, workerResults, comparisonId, diagnostic };
}

/** Read navigation state from the current browser fragment. */
const currentRoute = () => parseNavigation(window.location.hash);
/**
 * Keeps hash navigation in sync with browser history and releases its listener.
 * @returns Current hash route and the action to change views.
 */
export function useNavigation() {
  const [route, setRoute] = useState(currentRoute);
  useEffect(() => {
    /** Synchronize route state after browser-driven fragment navigation. */
    const changed = () => setRoute(currentRoute());
    window.addEventListener('hashchange', changed);
    return () => window.removeEventListener('hashchange', changed);
  }, []);
  /**
   * Update the fragment to the selected workspace view.
   *
   * @param next - Destination the caller wants to make active.
   */
  const navigate = useCallback((next: View) => {
    window.location.hash = next;
    setRoute(currentRoute());
  }, []);
  return { ...route, navigate };
}
