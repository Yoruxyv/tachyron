import { useState } from 'react';

import { QuickLaunchCommand } from './QuickLaunchCommand';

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
      <h2>Distributed access unavailable</h2>
      <p>
        This tab has no valid operator session. It may have expired, or this
        browser could not restore it. In a terminal on the deployment host, open
        the Tachyron repository folder and run:
      </p>
      <QuickLaunchCommand />
      <p>
        Choose <strong>Reopen a managed dashboard</strong> and enter the private
        configuration folder printed at startup. The launcher opens a fresh
        authenticated tab. If you know the original project options, use{' '}
        <code>open-dashboard</code> with those options.
      </p>
      {rejected && <output>The server refused the operator token.</output>}
      {replaced && (
        <output>
          Deployment changed. Unlock the current workspace to continue.
        </output>
      )}
      <details>
        <summary>Advanced: enter an operator token</summary>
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
      </details>
    </section>
  );
}
