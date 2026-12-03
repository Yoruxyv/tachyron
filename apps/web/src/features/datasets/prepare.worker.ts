/** Hash one bounded original at a time without blocking the dashboard. */
import type { Preparation } from './prepareImport';

/**
 * Encode digest bytes as the lowercase hexadecimal text used by import metadata.
 *
 * @param bytes - Raw digest bytes to encode as hexadecimal.
 * @returns Lowercase hexadecimal text with two digits per byte.
 */
const hex = (bytes: ArrayBuffer) =>
  [...new Uint8Array(bytes)]
    .map((value) => value.toString(16).padStart(2, '0'))
    .join('');
/** Hash each file in manifest order, then hash the exact metadata sent to upload. */
self.onmessage = async (event: MessageEvent<Preparation>) => {
  try {
    const { files, paths, displayName, excluded } = event.data;
    const entries = [];
    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      if (!file) throw new Error('Missing file');
      const sha256 = hex(
        await crypto.subtle.digest('SHA-256', await file.arrayBuffer()),
      );
      entries.push({
        part: `file-${index}`,
        relative_path: paths[index],
        size_bytes: file.size,
        sha256,
      });
      self.postMessage({ kind: 'progress', count: index + 1 });
    }
    const metadata = JSON.stringify({
      schema_version: 1,
      display_name: displayName,
      selection: {
        mode: excluded ? 'explicit-subset' : 'whole-folder',
        excluded_count: excluded,
      },
      files: entries,
    });
    const digest = hex(
      await crypto.subtle.digest('SHA-256', new TextEncoder().encode(metadata)),
    );
    self.postMessage({ kind: 'complete', metadata, digest });
  } catch {
    self.postMessage({ kind: 'error' });
  }
};
