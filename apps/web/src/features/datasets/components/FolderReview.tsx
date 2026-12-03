import { useEffect, useRef, useState } from 'react';
import type { useDatasetImport } from '../hooks/useDatasetImport';
import type { ReviewFile } from '../reviewFile';

/** Narrow the import hook contract to fields consumed by folder review. */
type Importer = ReturnType<typeof useDatasetImport>;

/**
 * Unsupported entries block the whole folder; only supported images may be excluded.
 * @param props - Inputs for this view or operation.
 * @param props.importer - Folder review and upload state and actions owned by the import hook.
 * @param props.disabled - Whether the caller has blocked this interaction.
 * @returns The rendered view for the current inputs.
 */
export default function FolderReview({
  importer,
  disabled,
}: {
  readonly importer: Importer;
  readonly disabled: boolean;
}) {
  const { files, name } = importer;
  const { unsupported, included, bytes, problems, overLimit } =
    importer.selection;
  const excluded = files.length - included.length;
  const fileNoun = included.length === 1 ? 'file' : 'files';
  const confirmed = useRef<HTMLInputElement>(null);
  const [acknowledgementError, setAcknowledgementError] = useState(false);
  useEffect(() => {
    if (confirmed.current) confirmed.current.checked = false;
    setAcknowledgementError(false);
  }, [files, name]);
  if (unsupported.length)
    return (
      <section aria-labelledby="unsupported-title" className="stack">
        <h3 id="unsupported-title">Unsupported files detected</h3>
        <p>
          Please include only PNG, JPG, or JPEG images in your dataset folder.
        </p>
        <p>
          {unsupported.length.toLocaleString()} unsupported{' '}
          {unsupported.length === 1 ? 'file' : 'files'} found:
        </p>
        <FilePages files={unsupported} />
        <p>
          Remove the unsupported files and select the folder again. No files
          were uploaded.
        </p>
      </section>
    );
  return (
    <>
      <label>
        <span>Dataset name</span>
        <input
          maxLength={80}
          value={name}
          onChange={(event) => importer.setName(event.target.value)}
        />
      </label>
      <p>
        {included.length} included · {bytes.toLocaleString()} original bytes ·{' '}
        {excluded} explicitly excluded
      </p>
      <FilePages files={files} toggle={importer.toggle} />
      {problems.length > 0 && (
        <p className="request-error">
          {problems.length}{' '}
          {problems.length === 1
            ? 'included image exceeds'
            : 'included images exceed'}{' '}
          a file limit. Exclude them explicitly or choose another folder.
        </p>
      )}
      {overLimit && (
        <p className="request-error">
          Review the import policy and total file/byte limits before confirming.
        </p>
      )}
      <label className="checkbox-label import-confirmation">
        <input
          ref={confirmed}
          type="checkbox"
          aria-invalid={acknowledgementError || undefined}
          aria-describedby={
            acknowledgementError ? 'import-confirmation-error' : undefined
          }
          onChange={() => setAcknowledgementError(false)}
        />
        <span>
          I confirm {included.length} included {fileNoun} and {excluded}{' '}
          {excluded === 1 ? 'exclusion' : 'exclusions'} for this benchmark
          workload.
        </span>
      </label>
      {acknowledgementError && (
        <p id="import-confirmation-error" className="request-error">
          Acknowledge the included images and exclusions before importing.
        </p>
      )}
      <button
        className="primary"
        type="button"
        disabled={
          disabled || overLimit || !included.length || problems.length > 0
        }
        onClick={() => {
          if (confirmed.current?.checked) importer.start();
          else {
            if (!acknowledgementError) importer.requireConfirmation();
            setAcknowledgementError(true);
            confirmed.current?.focus();
          }
        }}
      >
        Confirm and import {included.length} {fileNoun}
      </button>
    </>
  );
}

/**
 * Present a bounded page of reviewed file entries.
 *
 * @param props - Inputs for this view or operation.
 * @param props.files - Files included in the reviewed folder selection.
 * @param props.toggle - Callback that changes the current visibility or control state.
 * @returns The rendered view for the current inputs.
 */
function FilePages({
  files,
  toggle,
}: {
  readonly files: ReviewFile[];
  readonly toggle?: (index: number) => void;
}) {
  const [page, setPage] = useState(0);
  return (
    <>
      <section
        className="import-files"
        aria-label={
          toggle ? 'Selected folder files' : 'Unsupported folder files'
        }
      >
        <ul>
          {files.slice(page * 50, page * 50 + 50).map((entry, local) => (
            <li key={entry.path}>
              {toggle ? (
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={entry.included}
                    onChange={() => toggle(page * 50 + local)}
                  />
                  <FileDescription entry={entry} />
                </label>
              ) : (
                <FileDescription entry={entry} />
              )}
            </li>
          ))}
        </ul>
      </section>
      {files.length > 50 && (
        <div className="import-actions">
          <button
            type="button"
            disabled={page === 0}
            onClick={() => setPage((value) => value - 1)}
          >
            Previous files
          </button>
          <span>
            Page {page + 1} of {Math.ceil(files.length / 50)}
          </span>
          <button
            type="button"
            disabled={(page + 1) * 50 >= files.length}
            onClick={() => setPage((value) => value + 1)}
          >
            Next files
          </button>
        </div>
      )}
    </>
  );
}

/**
 * Describe one reviewed file and its acceptance or exclusion status.
 *
 * @param props - Inputs for this view or operation.
 * @param props.entry - One reviewed file or retained evidence entry.
 * @returns The rendered view for the current inputs.
 */
function FileDescription({ entry }: { readonly entry: ReviewFile }) {
  return (
    <span>
      {entry.path}
      <small>
        {entry.file.size.toLocaleString()} bytes
        {entry.problem && ` · ${entry.problem}`}
      </small>
    </span>
  );
}
