export const unavailable = 'Unavailable';
export const measured = (value: number | null | undefined, unit = '') =>
  value === null || value === undefined
    ? unavailable
    : `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}${unit}`;
export const metric = (value: number | null | undefined, divisor: number) =>
  value == null ? null : value / divisor;
