import { useEffect, useRef, useState, type ReactNode } from 'react';

import type { Dataset } from '@/api/contracts';
import DatasetSelect from '@/features/datasets/components/DatasetSelect';

import Icon from './Icon';
import { views, type View } from './useNavigation';

/** Navigation, workspace content, and availability passed to the dashboard shell. */
interface Props {
  readonly view: View;
  readonly workerResults?: boolean;
  readonly navigate: (view: View) => void;
  readonly active: boolean;
  readonly children: ReactNode;
  readonly datasets: Dataset[];
  readonly datasetId: string;
  readonly selectDataset: (id: string) => void;
  readonly configurationLocked: boolean;
  readonly workspaceStatus: ReactNode;
  readonly openQuickStart: () => void;
}
/**
 * Render the shared dashboard frame and accessible navigation controls.
 *
 * @param props - Inputs for this view or operation.
 * @param props.view - Current workspace destination selected by routing.
 * @param props.workerResults - Whether the route opens the full worker result view.
 * @param props.navigate - Callback that changes the current workspace route.
 * @param props.active - Whether a benchmark still owns the workspace configuration.
 * @param props.children - Content to render inside this view or boundary.
 * @param props.datasets - Currently available registered datasets.
 * @param props.datasetId - Identifier of the registered dataset.
 * @param props.selectDataset - Callback that changes the selected registered dataset.
 * @param props.configurationLocked - Whether outstanding work prevents editing workload configuration.
 * @param props.workspaceStatus - Current workspace notifications or resource availability.
 * @param props.openQuickStart - Reopens the guided dashboard walkthrough.
 * @returns The rendered view for the current inputs.
 */
export default function Shell({
  view,
  workerResults = false,
  navigate,
  active,
  children,
  datasets,
  datasetId,
  selectDataset,
  configurationLocked,
  workspaceStatus,
  openQuickStart,
}: Props) {
  const main = useRef<HTMLElement>(null);
  const screen = workerResults ? 'worker-results' : view;
  const previous = useRef<View | 'worker-results'>(view);
  const heading = useRef<HTMLHeadingElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  useEffect(() => {
    if (previous.current !== screen) {
      const target = workerResults ? heading.current : main.current;
      target?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
      previous.current = screen;
    }
    setExpanded(false);
  }, [screen, workerResults]);
  useEffect(() => {
    /**
     * Handle the shell's keyboard navigation shortcut.
     *
     * @param event - Lifecycle observation or browser event being handled.
     */
    const shortcut = (event: KeyboardEvent) => {
      if (document.querySelector('dialog[open]')) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (view === 'history')
          document.getElementById('history-search')?.focus();
        else navigate('history');
      }
      if (event.key === 'Escape' && expanded) {
        setExpanded(false);
        menuButton.current?.focus();
      }
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [navigate, expanded, view]);
  const meta = views.find((item) => item.id === view);
  const showActions =
    view !== 'api' && view !== 'experiments' && view !== 'distributed';
  return (
    <div className="app-shell">
      <a
        className="skip-link"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          main.current?.focus();
        }}
      >
        Skip to content
      </a>
      <aside className="sidebar">
        <a
          className="brand-block"
          href="#overview"
          aria-label="Tachyron overview"
        >
          <img
            className="brand-emblem"
            src={`${import.meta.env.BASE_URL}favicon.svg`}
            alt=""
            width="38"
            height="38"
          />
          <span className="brand-copy">
            <strong>
              tachyron<span className="brand-period">.</span>
            </strong>
            <small>PERFORMANCE LAB</small>
          </span>
        </a>
        <button
          ref={menuButton}
          className="mobile-menu"
          type="button"
          aria-controls="dashboard-nav"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          Navigation {expanded ? '−' : '+'}
        </button>
        <nav
          id="dashboard-nav"
          aria-label="Dashboard sections"
          className={expanded ? 'navigation expanded' : 'navigation'}
        >
          <p className="sidebar-label">Navigation</p>
          {views.map((item) => (
            <a
              key={item.id}
              href={`#${item.id}`}
              aria-current={view === item.id ? 'page' : undefined}
            >
              <Icon name={item.id} />
              <span>{item.label}</span>
              {item.id === 'experiments' && active && (
                <span className="activity-dot" aria-label="Active experiment" />
              )}
            </a>
          ))}
        </nav>
        <button
          type="button"
          className="sidebar-quick-start"
          onClick={openQuickStart}
        >
          <Icon name="quickStart" />
          Quick Start
        </button>
        {workspaceStatus}
      </aside>
      <div className="main-wrapper">
        <header
          className={
            view === 'api' || view === 'history' || view === 'experiments'
              ? 'top-header top-header--compact'
              : 'top-header'
          }
        >
          <div className="header-title">
            <h1 ref={heading} tabIndex={workerResults ? -1 : undefined}>
              {workerResults ? 'All worker results' : meta?.title}
            </h1>
            <p>
              {workerResults
                ? 'Measured evidence for one saved benchmark'
                : meta?.subtitle}
            </p>
          </div>
          {showActions && (
            <div className="header-actions">
              {view !== 'history' && (
                <>
                  <a
                    className="history-search-link"
                    href="#history"
                    aria-keyshortcuts="Control+K Meta+K"
                  >
                    <Icon name="history" />
                    <span>Search History</span>
                    <kbd aria-hidden="true">Ctrl K</kbd>
                  </a>
                  <div className="header-selects">
                    <DatasetSelect
                      datasets={datasets}
                      value={datasetId}
                      onChange={selectDataset}
                      label="Select benchmark dataset"
                      disabled={configurationLocked}
                      header
                    />
                  </div>
                </>
              )}
              <button
                type="button"
                className="primary"
                aria-label="New experiment"
                onClick={() => navigate('experiments')}
              >
                <svg
                  viewBox="0 0 24 24"
                  width="15"
                  height="15"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.6"
                  aria-hidden="true"
                >
                  <path d="M12 4v16M4 12h16" />
                </svg>
                <span>New experiment</span>
              </button>
            </div>
          )}
        </header>
        <main id="main-content" ref={main} tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
