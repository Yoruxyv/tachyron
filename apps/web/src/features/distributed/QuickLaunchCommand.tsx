import { useState } from 'react';

const command = 'python -m scripts.compose_launch quick';

/** Show the exact launcher entry point without exposing deployment credentials. */
export function QuickLaunchCommand() {
  const [copyStatus, setCopyStatus] = useState('');

  async function copyCommand() {
    try {
      await navigator.clipboard.writeText(command);
      setCopyStatus('Command copied.');
    } catch {
      setCopyStatus(
        'Clipboard unavailable. Select and copy the command above.',
      );
    }
  }

  return (
    <>
      <div className="distributed-controls">
        <code className="distributed-evidence-id">{command}</code>
        <button type="button" onClick={() => void copyCommand()}>
          Copy command
        </button>
      </div>
      <output aria-live="polite">{copyStatus}</output>
    </>
  );
}
