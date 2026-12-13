import { deploymentGuide } from '@/features/quick-start/steps';

import { QuickLaunchCommand } from './QuickLaunchCommand';

/** Explain how to start a distributed deployment from a standalone dashboard. */
export function DistributedSetup() {
  return (
    <section className="card distributed-panel distributed-setup">
      <h2>This dashboard is connected to Standalone</h2>
      <p>
        Standalone runs workloads on this computer. The connected API has no
        distributed coordinator configured. Docker availability is checked in
        the terminal when you launch Batch or Stream.
      </p>
      <h3>Start Distributed Batch or Stream</h3>
      <ol>
        <li>
          Start Docker Desktop in Linux container mode, or use a compatible
          local Linux x86-64 Docker engine with Compose. Have Python 3.11 or
          newer and uv available in your terminal.
        </li>
        <li>
          Stop Standalone to free port 8000. For native startup, stop its API in
          the original terminal. For managed startup, use the launcher stop
          command with the original project options.
        </li>
        <li>Open a terminal in the Tachyron repository folder and run:</li>
      </ol>
      <QuickLaunchCommand />
      <p>
        Choose <strong>Distributed Batch</strong> and select a grayscale image
        folder, or choose <strong>Distributed Stream</strong> and select one
        image up to 1 MiB. The launcher checks prerequisites, prepares private
        credentials and opens the authenticated dashboard when ready.
      </p>
      <h3>If startup stops</h3>
      <ul>
        <li>
          Docker unreachable. Start Docker and select its local Linux engine.
        </li>
        <li>
          Port 8000 occupied. Stop the deployment using that port, then retry.
        </li>
        <li>
          Network capacity unknown. Docker has not confirmed that it can
          allocate the needed networks. If it reports exhausted address pools,
          use a local engine with available capacity or review its network
          allocations with the owner.
        </li>
      </ul>
      <a href={deploymentGuide.href} target="_blank" rel="noreferrer">
        {deploymentGuide.label}
      </a>
    </section>
  );
}
