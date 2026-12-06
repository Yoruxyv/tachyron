import { useEffect, useRef, useState } from 'react';

import { getMatchedPerformance } from '@/api/distributed';
import type { MatchedPerformance } from '@/api/matchedPerformance';
import { EvidenceTable } from './EvidenceTable';

type Dataset = MatchedPerformance['datasets'][number];
type Mode = Dataset['modes'][number];

const names: Record<string, string> = {
  sequential: 'Direct sequential',
  local1: 'Local pool · 1 slot',
  local2: 'Local pool · 2 slots',
  distributed1: 'Distributed · 1 slot',
  distributed2: 'Distributed · 2 slots',
};

const boundaries: Record<string, string> = {
  received_outputs: 'Request to all result bytes received',
  local_publication: 'Manifest start to local outputs prepared',
  http_terminal_roster: 'HTTP submission to readable terminal roster',
};

function format(value: number | null, decimals = 2) {
  return value === null ? 'Unavailable' : value.toFixed(decimals);
}

function paired(value: Mode['sequential']) {
  return value === null
    ? 'Withheld'
    : `${value.speedup.toFixed(2)}× · ${value.blocks} pairs · Δ ${value.delta.toFixed(2)} ms`;
}

function phase(value: Mode['startup']) {
  return value.median === null
    ? 'Unavailable'
    : `${format(value.median)} ms · n=${value.samples}`;
}

function TimingDetails({ dataset }: { readonly dataset: Dataset }) {
  return (
    <details>
      <summary>Timing phases and percentile coverage</summary>
      <p>
        Startup is measured before submission. Local engine time and distributed
        scheduler time have separate clocks and boundaries. Download time covers
        the distributed result fetches.
      </p>
      <div className="distributed-table">
        <table aria-label={`${dataset.name} timing phases`}>
          <thead>
            <tr>
              <th>Mode</th>
              <th>Service startup</th>
              <th>Execution window</th>
              <th>Result download</th>
              <th>p50 / p95 / p99 (ms)</th>
              <th>vs fastest matched local pool</th>
            </tr>
          </thead>
          <tbody>
            {dataset.modes.map((row) => (
              <tr key={row.name}>
                <th scope="row">{names[row.name]}</th>
                <td>{phase(row.startup)}</td>
                <td>{phase(row.execution)}</td>
                <td>{phase(row.download)}</td>
                <td>
                  {[row.p50, row.p95, row.p99]
                    .map((value) => format(value))
                    .join(' / ')}
                </td>
                <td>
                  {row.fastestLocal
                    ? `${names[row.fastestLocal.mode]} · ${paired(row.fastestLocal)}`
                    : 'Withheld'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

function DatasetComparison({ dataset }: { readonly dataset: Dataset }) {
  return (
    <section aria-label={`${dataset.name} workload`}>
      <h3>{dataset.name}</h3>
      <p>
        {dataset.items} images · {dataset.bytes.toLocaleString()} compressed
        input bytes
      </p>
      <DurationBars dataset={dataset} />
      <details>
        <summary>
          Measured timings, participation and paired comparisons
        </summary>
        <EvidenceTable label={`${dataset.name} measurement details`}>
          <table aria-label={`${dataset.name} matched performance`}>
            <thead>
              <tr>
                <th>Mode and timing boundary</th>
                <th>Slots / observed workers</th>
                <th>Measured / censored</th>
                <th>Mean / median / sample SD (ms)</th>
                <th>Images/s</th>
                <th>vs sequential</th>
                <th>vs same-slot local pool</th>
              </tr>
            </thead>
            <tbody>
              {dataset.modes.map((row) => (
                <tr key={row.name}>
                  <th scope="row">
                    {names[row.name]}
                    <small>{boundaries[row.boundary]}</small>
                  </th>
                  <td>
                    {row.slots} / {row.participants.join('–') || 'Unavailable'}
                    <small>{row.participantSamples} observed trials</small>
                  </td>
                  <td>
                    {row.samples} / {row.censored}
                    <small>
                      {row.warmup ? 'Warm-up verified' : 'Warm-up unavailable'}
                    </small>
                  </td>
                  <td>
                    {[row.mean, row.median, row.sd]
                      .map((value) => format(value))
                      .join(' / ')}
                  </td>
                  <td>{format(row.rate)}</td>
                  <td>{paired(row.sequential)}</td>
                  <td>{paired(row.equalSlots)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </EvidenceTable>
      </details>
      <TimingDetails dataset={dataset} />
      <details className="distributed-evidence-id">
        <summary>Input and decoded output digests</summary>
        <p>
          Ordered input · <code>{dataset.input}</code>
        </p>
        <p>
          Expected decoded output set · <code>{dataset.decoded}</code>
        </p>
      </details>
    </section>
  );
}

function DurationBars({ dataset }: { readonly dataset: Dataset }) {
  const envelope = dataset.modes.filter(
    (row) => row.boundary === 'received_outputs',
  );
  if (!envelope.length)
    return <p>Comparable received-output durations are unavailable.</p>;
  const max = Math.max(1, ...envelope.map(({ median }) => median ?? 0));
  return (
    <figure className="diagnostic-figure">
      <figcaption>Median time from request to all result bytes</figcaption>
      <ul className="diagnostic-bars">
        {envelope.map((row) => (
          <li key={row.name}>
            <span>
              <strong>{names[row.name]}</strong>
              <small>
                {row.samples} measured · {row.censored} censored
              </small>
            </span>
            <span className="diagnostic-bar-track" aria-hidden="true">
              {row.median !== null && (
                <span style={{ inlineSize: (100 * row.median) / max + '%' }} />
              )}
            </span>
            <span>
              {row.median === null ? 'Unavailable' : `${format(row.median)} ms`}
            </span>
          </li>
        ))}
      </ul>
      <p>
        Shorter durations use shorter bars. Other timing boundaries are
        available in the detailed measurements.
      </p>
    </figure>
  );
}

export function MatchedPerformancePanel({
  token,
  lost,
}: {
  readonly token: string;
  readonly lost: boolean;
}) {
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [study, setStudy] = useState<MatchedPerformance | null>();
  useEffect(() => () => request.current?.abort(), []);

  async function load() {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setFailed(false);
    try {
      const result = await getMatchedPerformance(token, controller.signal);
      if (!controller.signal.aborted) setStudy(result);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <section
      className="card distributed-panel"
      aria-label="Matched performance evidence"
    >
      <h2>Matched performance evidence</h2>
      <p>
        Historical experiments. Speedup requires five verified pairs, verified
        warm-ups, and a shared timing boundary. p95 and p99 require 20 and 100
        samples.
      </p>
      <button type="button" disabled={busy || lost} onClick={() => void load()}>
        {study ? 'Refresh performance evidence' : 'Load performance evidence'}
      </button>
      {busy && <output>Loading performance evidence…</output>}
      {failed && <output>Performance evidence could not be loaded.</output>}
      {study === null && <p>No compatible study is installed.</p>}
      {study && (
        <>
          <p>
            {study.host} · {study.conditions}
          </p>
          <details className="distributed-evidence-id">
            <summary>Historical study identity</summary>
            <p>
              {study.pipeline} · <code>{study.revision}</code>
            </p>
          </details>
          {study.coldStorageReady !== null && (
            <p>
              Separate storage startup through readiness ·{' '}
              {format(study.coldStorageReady / 1e9)} s · n=1
            </p>
          )}
          {study.datasets.map((dataset) => (
            <DatasetComparison key={dataset.input} dataset={dataset} />
          ))}
        </>
      )}
    </section>
  );
}
