import { Component, type ReactNode } from 'react';

/** Isolate chart rendering errors so the surrounding evidence remains accessible. */
export default class ChartBoundary extends Component<
  { readonly children: ReactNode },
  { failed: boolean }
> {
  override state = { failed: false };
  /** Record that a descendant chart failed to render. */
  static getDerivedStateFromError() {
    return { failed: true };
  }
  /** Render the chart children or the fallback after a chart error. */
  override render() {
    return this.state.failed ? (
      <p role="alert" className="notice">
        Charts could not be displayed. Use the measured results table below;
        reload to retry charts.
      </p>
    ) : (
      this.props.children
    );
  }
}
