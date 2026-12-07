import { workers } from '@/api/contracts';

/**
 * Select the configuration to inspect without changing the measured comparison.
 *
 * @param props - Inputs for this view or operation.
 * @param props.value - Raw value or current selection supplied to this operation.
 * @param props.onChange - Callback that receives a committed control value.
 * @param props.counts - Observed or requested counts used by this comparison.
 * @returns The rendered view for the current inputs.
 */
export default function WorkerSelector({
  value,
  onChange,
  counts = workers,
}: {
  readonly value: number;
  readonly onChange: (count: number) => void;
  readonly counts?: readonly number[];
}) {
  return (
    <fieldset className="worker-selector">
      <legend>Inspect worker count</legend>
      <div
        style={{
          gridTemplateColumns: `repeat(${Math.min(counts.length, 5)}, minmax(0, 1fr))`,
        }}
      >
        {counts.map((count) => (
          <button
            key={count}
            type="button"
            aria-label={count === 0 ? 'Seq. (Sequential)' : undefined}
            aria-pressed={value === count}
            onClick={() => onChange(count)}
          >
            {count === 0 ? (
              <abbr title="Sequential">Seq.</abbr>
            ) : (
              <>
                {count}
                <span className="sr-only"> workers</span>
              </>
            )}
          </button>
        ))}
      </div>
    </fieldset>
  );
}
