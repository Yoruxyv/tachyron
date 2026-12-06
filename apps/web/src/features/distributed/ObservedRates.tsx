import { useEffect, useRef } from 'react';
import {
  CategoryScale,
  Chart,
  Legend,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Tooltip,
} from 'chart.js';

import type { DistributedSummary as Snapshot } from '@/api/distributed';
import ChartBoundary from '@/components/ChartBoundary';
import { measured } from './formatMeasurement';
import { processingRates } from './processingRates';

Chart.register(
  CategoryScale,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Legend,
  Tooltip,
);

function RateChart({
  rows,
  stream,
}: {
  readonly rows: readonly {
    time: number;
    outputs: number | null;
    ingress: number | null;
  }[];
  readonly stream: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    if (!canvas.current) return;
    const color = getComputedStyle(canvas.current).color;
    const datasets = [
      {
        label: 'Committed outputs/s',
        data: rows.map((row) => row.outputs),
        borderColor: '#6abce6',
      },
    ];
    if (stream)
      datasets.push({
        label: 'API-confirmed events/s',
        data: rows.map((row) => row.ingress),
        borderColor: '#dc9d70',
      });
    const chart = new Chart(canvas.current, {
      type: 'line',
      data: { labels: rows.map((row) => `${row.time} s`), datasets },
      options: {
        color,
        animation: false,
        spanGaps: false,
        maintainAspectRatio: false,
        scales: {
          x: { ticks: { color } },
          y: { beginAtZero: true, ticks: { color } },
        },
        elements: { point: { radius: 1 } },
      },
    });
    return () => chart.destroy();
  }, [rows, stream]);
  return (
    <div className="distributed-chart" aria-hidden="true">
      <canvas ref={canvas} />
    </div>
  );
}

export function ObservedRates({ snapshot }: { readonly snapshot: Snapshot }) {
  const values = processingRates(snapshot.samples);
  return (
    <section className="card distributed-panel">
      <h2>Observed processing rates</h2>
      <p>
        Per-second changes in this observation window. Gaps break the series.
      </p>
      {values.some(
        (item) =>
          item.outputs !== null ||
          (snapshot.mode === 'stream' && item.ingress !== null),
      ) ? (
        <ChartBoundary>
          <RateChart rows={values} stream={snapshot.mode === 'stream'} />
        </ChartBoundary>
      ) : (
        <p>No comparable samples yet.</p>
      )}
      <details>
        <summary>Rate samples</summary>
        <section className="distributed-table" aria-label="Rate samples table">
          <table>
            <thead>
              <tr>
                <th>Observer seconds</th>
                <th>Outputs/s</th>
                <th>Terminal tasks/s</th>
                {snapshot.mode === 'stream' && (
                  <>
                    <th>API ingress/s</th>
                    <th>Broker pending</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {values.map((item, index) => (
                <tr key={`${item.time}-${index}`}>
                  <td>{item.time}</td>
                  <td>{measured(item.outputs)}</td>
                  <td>{measured(item.terminal)}</td>
                  {snapshot.mode === 'stream' && (
                    <>
                      <td>{measured(item.ingress)}</td>
                      <td>{measured(item.pending)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </details>
    </section>
  );
}
