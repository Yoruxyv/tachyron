import { useState, type SubmitEvent } from 'react';
import {
  controlDistributed,
  type DistributedSummary as Snapshot,
  type StreamOffer,
} from '@/api/distributed';
import { useRequestOwner } from './useRequestOwner';

function StreamControls({
  inputs,
  busy,
  offer,
}: {
  readonly inputs: readonly string[];
  readonly busy: boolean;
  readonly offer: (data: StreamOffer) => void;
}) {
  const [input, setInput] = useState('');
  const [id, setId] = useState('');
  const [generation, setGeneration] = useState('0');
  const version = Number(generation);
  const validGeneration =
    generation !== '' &&
    Number.isInteger(version) &&
    version >= 0 &&
    version <= 2147483647;
  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const identity = id || crypto.randomUUID();
    setId(identity);
    offer({
      event_id: identity,
      generation: version,
      ...(input ? { input_id: input } : {}),
    });
  }
  return (
    <form className="distributed-controls" onSubmit={submit}>
      <label>
        <span>Approved stream input</span>
        <select
          value={input}
          onChange={(event) => setInput(event.target.value)}
          disabled={busy}
        >
          <option value="">Use staged bytes</option>
          {inputs.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
      </label>
      <label>
        <span>Event generation</span>
        <input
          type="number"
          min={0}
          max={2147483647}
          required
          value={generation}
          onChange={(event) => setGeneration(event.currentTarget.value)}
          disabled={busy}
        />
      </label>
      <label>
        <span>Event UUID</span>
        <input
          value={id}
          onChange={(event) => setId(event.target.value)}
          placeholder="Generated for a new input"
          minLength={32}
          maxLength={36}
          disabled={busy}
        />
      </label>
      <button
        type="submit"
        className="primary"
        disabled={busy || !validGeneration || (!input && !id)}
      >
        Offer event
      </button>
      <button
        type="button"
        disabled={!id || busy || !validGeneration}
        onClick={() =>
          offer({ event_id: id, generation: version, replay: true })
        }
      >
        Replay staged event
      </button>
    </form>
  );
}

export function ClusterControls({
  snapshot,
  canControl,
  token,
}: {
  readonly snapshot: Snapshot;
  readonly canControl: boolean;
  readonly token: string;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const owner = useRequestOwner();
  const running = snapshot.state === 'running' || snapshot.state === 'starting';
  const paused = snapshot.state === 'stopping';
  async function act(
    action: 'start' | 'stop' | 'publish' | 'backlog-audit',
    data?: StreamOffer,
  ) {
    const controller = owner.current;
    if (!controller) return;
    setBusy(true);
    try {
      setMessage(
        await controlDistributed(action, token, controller.signal, data),
      );
    } catch {
      if (!controller.signal.aborted)
        setMessage(
          'Request could not be confirmed. Check workload status before retrying.',
        );
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <section className="card distributed-panel">
      <h2>Workload controls</h2>
      <p>Resize to 256 × 256 grayscale · {snapshot.state}</p>
      <div className="distributed-controls">
        <button
          type="button"
          className="primary"
          disabled={
            !canControl ||
            busy ||
            running ||
            paused ||
            snapshot.backlog?.status === 'running'
          }
          onClick={() => void act('start')}
        >
          {snapshot.mode === 'stream'
            ? 'Start consumer'
            : 'Start or resume batch'}
        </button>
        <button
          type="button"
          disabled={!canControl || busy || !running}
          onClick={() => void act('stop')}
        >
          {snapshot.mode === 'stream' ? 'Pause consumer' : 'Cancel batch'}
        </button>
        {snapshot.mode === 'stream' && (
          <button
            type="button"
            disabled={
              !canControl ||
              busy ||
              running ||
              paused ||
              snapshot.backlog?.status === 'running'
            }
            onClick={() => void act('backlog-audit')}
          >
            Audit retained backlog
          </button>
        )}
      </div>
      {snapshot.mode === 'stream' && (
        <StreamControls
          inputs={snapshot.inputs}
          busy={busy || !canControl}
          offer={(data) => void act('publish', data)}
        />
      )}
      {message && <output aria-live="polite">{message}</output>}
    </section>
  );
}
