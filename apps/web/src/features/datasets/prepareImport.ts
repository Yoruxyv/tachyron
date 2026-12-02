export interface Preparation {
  readonly files: File[];
  readonly paths: string[];
  readonly displayName: string;
  readonly excluded: number;
}

export const preparationFailed =
  'Unable to prepare files. Choose the folder again.';

export class PreparationError extends Error {}

/** Release the hashing worker before settling the one-shot handoff to upload. */
export function prepareImport(
  input: Preparation,
  signal: AbortSignal,
  onProgress: (count: number) => void,
): Promise<{ metadata: string; digest: string }> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const worker = new Worker(new URL('./prepare.worker.ts', import.meta.url), {
      type: 'module',
    });
    let active = true;
    function close() {
      // A queued callback can still hold a reference to a detached handler.
      active = false;
      signal.removeEventListener('abort', abort);
      worker.onmessage = null;
      worker.onerror = null;
      worker.terminate();
    }
    function abort() {
      close();
      reject(new DOMException('Preparation stopped', 'AbortError'));
    }
    function fail() {
      if (!active) return;
      close();
      reject(new PreparationError(preparationFailed));
    }

    signal.addEventListener('abort', abort, { once: true });
    worker.onerror = fail;
    worker.onmessage = ({ data }: MessageEvent<unknown>) => {
      if (!active || !data || typeof data !== 'object') return;
      if (
        'kind' in data &&
        data.kind === 'progress' &&
        'count' in data &&
        typeof data.count === 'number'
      ) {
        onProgress(data.count);
        return;
      }
      close();
      if (
        'kind' in data &&
        data.kind === 'complete' &&
        'metadata' in data &&
        typeof data.metadata === 'string' &&
        'digest' in data &&
        typeof data.digest === 'string'
      )
        resolve({ metadata: data.metadata, digest: data.digest });
      else reject(new PreparationError('Unable to prepare files.'));
    };
    try {
      worker.postMessage(input);
    } catch {
      fail();
    }
  });
}
