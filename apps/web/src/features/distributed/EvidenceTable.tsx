import type { ReactNode } from 'react';

/** Keep wide evidence tables reachable by keyboard and give the scroll region a name. */
export function EvidenceTable({
  label,
  children,
}: {
  readonly label: string;
  readonly children: ReactNode;
}) {
  return (
    // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex -- Keyboard users need to scroll this named overflow region horizontally.
    <section className="distributed-table" aria-label={label} tabIndex={0}>
      {children}
    </section>
  );
}
