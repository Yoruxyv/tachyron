/**
 * Format one measurement while preserving a missing or unavailable value.
 *
 * @param value - Measurement to format, or an unavailable value.
 * @param unit - Measurement unit appended to the formatted value.
 * @param digits - Maximum supported fractional digits for display.
 * @param minimumDigits - Minimum fractional digits to display when applicable.
 * @returns The formatted measurement or the unavailable label.
 */
export function metric(
  value: number | null | undefined,
  unit = '',
  digits = 2,
  minimumDigits = 0,
): string {
  return value === null || value === undefined
    ? 'Unavailable'
    : `${value.toLocaleString('en-US', { maximumFractionDigits: digits, minimumFractionDigits: minimumDigits })}${unit}`;
}

/**
 * Format retained timestamp text for display.
 *
 * @param value - Timestamp text passed to the browser's Date parser.
 * @returns Date and time in the browser's locale and time zone.
 */
export function timestamp(value: string): string {
  return new Date(value).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'medium',
  });
}

/**
 * Label a dataset from the catalog or a stable identifier from saved evidence.
 *
 * @param id - Full dataset identifier retained by the API or receipt.
 * @param name - Human-readable name when the registration still supplies one.
 * @returns A readable label for the registered or historical dataset.
 */
export function datasetLabel(id: string, name?: string | null): string {
  if (name) return name;
  if (/^import-[a-f\d]{32}$/iu.test(id)) {
    return `Imported dataset · ${id.slice(7, 15)}`;
  }
  return id;
}
