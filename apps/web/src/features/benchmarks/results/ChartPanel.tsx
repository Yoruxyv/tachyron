import type { ReactNode } from 'react';

import type { WorkerSummary } from '@/api/contracts';

import {
  chartDefinitions,
  chartValues,
  comparisonBaseline,
  configurationLabel,
  fastestCounts,
  highlightCounts,
  measuredCounts,
  type ChartMetric,
} from './chartData';
import { metric } from '@/lib/format';

const selectionPrompts = {
  bar: 'Select a bar to inspect an execution configuration.',
  line: 'Select a point to inspect an execution configuration.',
};

/**
 * Render a selected metric with its chart fallback and interpretation details.
 *
 * @param props - Inputs for this view or operation.
 * @param props.kind - Allowlisted operation or event category.
 * @param props.selected - Current selection held by the owning feature.
 * @param props.summaries - Server-computed measurements by configuration.
 * @param props.overview - Whether the results are rendered in the overview layout.
 * @param props.badge - Label for the saved operation when shown in the overview.
 * @param props.full - Whether the current view shows all retained comparison evidence.
 * @param props.sequentialBaseline - Whether direct sequential execution is the reported baseline.
 * @param props.resultsHref - Link to the retained result or worker drilldown.
 * @param props.children - Content to render inside this view or boundary.
 * @returns The rendered view for the current inputs.
 */
export default function ChartPanel({
  kind,
  selected,
  summaries,
  overview = false,
  badge = 'Measured',
  full = false,
  sequentialBaseline = false,
  resultsHref,
  children,
}: {
  readonly kind: ChartMetric;
  readonly selected: number;
  readonly summaries: readonly WorkerSummary[];
  readonly overview?: boolean;
  readonly badge?: string | undefined;
  readonly full?: boolean;
  readonly sequentialBaseline?: boolean;
  readonly resultsHref?: string | undefined;
  readonly children: ReactNode;
}) {
  const definition = chartDefinitions.find((item) => item.id === kind);
  if (!definition) return null;
  const summary = summaries.find(
    (item) => item.workers === selected && item.complete,
  );
  const baseline = comparisonBaseline(sequentialBaseline);
  const baselineSummary = summaries.find(
    (item) => item.workers === baseline.workers && (item.complete || full),
  );
  const description =
    kind === 'speedup'
      ? `Ratio of means against ${baseline.description}`
      : definition.note;
  const selectionLabel = selected === 0 ? 'Sequential' : `${selected} workers`;
  let note = selectionPrompts[definition.type];
  if (
    chartValues(summaries, kind, measuredCounts(summaries), full).every(
      (value) => value === null,
    )
  )
    note = 'No observations available for this metric.';
  if (kind === 'elapsed')
    note += ` ${baseline.title} baseline · ${metric(baselineSummary?.elapsed?.mean, ' seconds')}.`;
  const total = measuredCounts(summaries).length;
  const highlights =
    kind === 'elapsed' && !full
      ? highlightCounts(summaries, selected).length
      : total;
  const fastest = kind === 'elapsed' ? fastestCounts(summaries) : [];
  const fastestLabel =
    fastest.length > 1 ? 'Tied lowest observed mean' : 'Lowest observed mean';
  return (
    <section
      className={`card chart-card ${kind}${overview ? ' overview-chart' : ''}`}
      aria-labelledby={`chart-${kind}`}
    >
      <div className="panel-heading">
        <div>
          <h2 id={`chart-${kind}`}>{definition.title}</h2>
          <p>{description}</p>
        </div>
        {kind === 'cpu' ? (
          <span className="chart-key">
            <i /> CPU
          </span>
        ) : (
          <span className="badge">{overview ? badge : 'Measured'}</span>
        )}
      </div>
      {overview && kind === 'elapsed' && (
        <div className="chart-legend">
          <span className="chart-key">
            <i className="muted" /> Other workers
          </span>
          <span className="chart-key">
            <i />
            Selected · {configurationLabel(selected)}
          </span>
        </div>
      )}
      {children}
      {overview && kind === 'cpu' ? (
        <div className="cpu-footer">
          <span>Selected: {selectionLabel}</span>
          <strong>
            {metric(summary?.cpu_mean_core_percent, '% CPU')} ·{' '}
            {metric(summary?.rss_peak_mib, ' MiB')}
          </strong>
        </div>
      ) : (
        <div className="chart-caption">
          <p className="chart-note">{note}</p>
          {highlights < total && (
            <p className="chart-note">
              Showing {highlights} of {total} measured configurations.
            </p>
          )}
          {fastest.length > 0 && (
            <p className="chart-note">
              {fastestLabel} · {fastest.map(configurationLabel).join(', ')}.
            </p>
          )}
          {kind === 'elapsed' && resultsHref && !full && (
            <a href={resultsHref} className="worker-results-link">
              View all worker results <span aria-hidden="true">↗</span>
            </a>
          )}
        </div>
      )}
    </section>
  );
}
