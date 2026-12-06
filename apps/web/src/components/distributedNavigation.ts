export const diagnosticIds = [
  'overview',
  'infrastructure',
  'workers',
  'storage',
  'stream',
  'recovery',
  'performance',
] as const;
export type DiagnosticView = (typeof diagnosticIds)[number];

export const diagnosticViews: Record<DiagnosticView, string> = {
  overview: 'Overview',
  infrastructure: 'Infrastructure',
  workers: 'Workers & RPC',
  storage: 'Cassandra',
  stream: 'Stream',
  recovery: 'Recovery',
  performance: 'Performance',
};

export function diagnosticView(path: string): DiagnosticView | null {
  if (path === 'distributed') return 'overview';
  if (!path.startsWith('cluster/')) return null;
  const view = path.slice('cluster/'.length);
  if (view === 'cassandra') return 'storage';
  return diagnosticIds.find((key) => key === view) ?? null;
}

export const diagnosticHref = (view: DiagnosticView) => `#cluster/${view}`;
