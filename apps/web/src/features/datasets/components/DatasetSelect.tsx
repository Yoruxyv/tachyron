import type { Dataset } from '@/api/contracts';
import Select from '@/components/Select';
import { datasetLabel } from '@/lib/format';

/**
 * Keep same-name registrations distinguishable even when ID suffixes collide.
 * @param id - The complete registration ID.
 * @param registrations - IDs that share this display name.
 */
function distinctSuffix(id: string, registrations: readonly string[]) {
  let length = 8;
  while (
    length < id.length &&
    registrations.some(
      (other) => other !== id && other.endsWith(id.slice(-length)),
    )
  ) {
    length++;
  }
  return id.slice(-length);
}

/**
 * Present registered datasets and report selection changes to the workspace.
 *
 * @param props - Inputs for this view or operation.
 * @param props.datasets - Currently available registered datasets.
 * @param props.value - Raw value or current selection supplied to this operation.
 * @param props.onChange - Callback that receives a committed control value.
 * @param props.id - Stable identifier of the selected or retained entity.
 * @param props.label - Accessible display label for the control or metric.
 * @param props.disabled - Whether the caller has blocked this interaction.
 * @param props.header - Header content or metadata shown with the control.
 * @returns The rendered view for the current inputs.
 */
export default function DatasetSelect({
  datasets,
  value,
  onChange,
  id,
  label,
  disabled = false,
  header = false,
}: {
  readonly datasets: readonly Dataset[];
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly id?: string;
  readonly label?: string;
  readonly disabled?: boolean;
  readonly header?: boolean;
}) {
  const labels = datasets.map((dataset) => ({
    dataset,
    name: datasetLabel(dataset.dataset_id, dataset.display_name),
  }));
  const byName = new Map<string, string[]>();
  for (const { dataset, name } of labels) {
    const registrations = byName.get(name) ?? [];
    registrations.push(dataset.dataset_id);
    byName.set(name, registrations);
  }

  return (
    <Select
      id={id}
      label={label ?? 'Dataset'}
      value={value}
      disabled={disabled || datasets.length === 0}
      onChange={onChange}
      header={header}
      placeholder="Choose a registered dataset"
      options={labels.map(({ dataset, name }) => {
        const registrations = byName.get(name) ?? [];
        const sharedName = registrations.length > 1;
        const count =
          (!header || sharedName) && dataset.input_count != null
            ? ` · ${dataset.input_count} images`
            : '';
        const identity = sharedName
          ? ` · ID ${distinctSuffix(dataset.dataset_id, registrations)}`
          : '';
        return {
          value: dataset.dataset_id,
          label:
            name +
            count +
            identity +
            (dataset.error_code ? ' · unavailable' : ''),
          disabled: dataset.error_code !== null || !dataset.input_count,
        };
      })}
    />
  );
}
