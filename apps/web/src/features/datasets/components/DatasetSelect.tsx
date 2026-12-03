import type { Dataset } from '@/api/contracts';
import Select from '@/components/Select';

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
  return (
    <Select
      id={id}
      label={label ?? 'Dataset'}
      value={value}
      disabled={disabled || datasets.length === 0}
      onChange={onChange}
      header={header}
      placeholder="Choose a registered dataset"
      options={datasets.map((dataset) => ({
        value: dataset.dataset_id,
        label:
          (header
            ? dataset.dataset_id
            : (dataset.display_name ?? dataset.dataset_id) +
              ' · ' +
              (dataset.input_count ?? 'unavailable') +
              ' images') + (dataset.error_code ? ' · unavailable' : ''),
        disabled: dataset.error_code !== null || !dataset.input_count,
      }))}
    />
  );
}
