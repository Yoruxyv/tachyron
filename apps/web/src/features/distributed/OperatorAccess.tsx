import { useState } from 'react';

export function OperatorAccess({
  enter,
  rejected,
  replaced,
}: {
  readonly enter: (token: string) => void;
  readonly rejected: boolean;
  readonly replaced: boolean;
}) {
  const [value, setValue] = useState('');
  return (
    <section className="card distributed-panel">
      <h2>Distributed operator access</h2>
      <p>
        Run the launcher’s <code>open-dashboard</code> command with your
        original deployment options to open an unlocked tab. Run it again after
        refreshing the page, or enter the operator token below.
      </p>
      {rejected && <output>The server refused the operator token.</output>}
      {replaced && (
        <output>
          Deployment changed. Unlock the current workspace to continue.
        </output>
      )}
      <form
        className="distributed-controls"
        onSubmit={(event) => {
          event.preventDefault();
          enter(value);
        }}
      >
        <label>
          <span>Operator token</span>
          <input
            type="password"
            autoComplete="off"
            minLength={32}
            maxLength={128}
            required
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        </label>
        <button type="submit" className="primary">
          Unlock workspace
        </button>
      </form>
    </section>
  );
}
