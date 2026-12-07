import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  type ReactNode,
} from 'react';

import type { Dataset } from '@/api/contracts';
import DatasetSelect from '@/features/datasets/components/DatasetSelect';

import Icon from './Icon';
import { diagnosticViews, type DiagnosticView } from './distributedNavigation';
import { views, type View } from './useNavigation';
import WorkspaceNavigation from './WorkspaceNavigation';

/** Navigation, workspace content, and availability passed to the dashboard shell. */
interface Props {
  readonly view: View;
  readonly workerResults?: boolean;
  readonly diagnostic?: DiagnosticView | null;
  readonly routeView: View;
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
/** Render the shared dashboard frame and keep feature owners outside navigation. */
export default function Shell({
  view,
  workerResults = false,
  diagnostic,
  routeView,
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
  const pane = useRef<HTMLElement>(null);
  const main = useRef<HTMLElement>(null);
  let screen: string = routeView;
  if (workerResults) screen = 'worker-results';
  if (diagnostic && routeView === 'distributed')
    screen = `cluster/${diagnostic}`;
  const previous = useRef(screen);
  const positions = useRef(new Map<typeof screen, number>());
  const heading = useRef<HTMLHeadingElement>(null);
  const search = useRef(false);

  useLayoutEffect(() => {
    const workspace = pane.current;
    if (!workspace) return;
    if (
      previous.current !== screen &&
      !document.querySelector('dialog[open]')
    ) {
      const top = search.current ? 0 : (positions.current.get(screen) ?? 0);
      let target: HTMLElement | null = top > 0 ? workspace : heading.current;
      if (search.current)
        target = document.getElementById('history-search') ?? target;
      target?.focus({ preventScroll: true });
      workspace.scrollTop = top;
    }
    previous.current = screen;
    search.current = false;
    const remember = () => {
      // Quick Start temporarily displays other views inside this route.
      if (!document.querySelector('.quick-start[open]')) {
        positions.current.set(screen, workspace.scrollTop);
      }
    };
    workspace.addEventListener('scroll', remember, { passive: true });
    return () => workspace.removeEventListener('scroll', remember);
  }, [screen]);

  const searchHistory = useCallback(() => {
    if (routeView === 'history') {
      document.getElementById('history-search')?.focus();
    } else {
      search.current = true;
      navigate('history');
    }
  }, [navigate, routeView]);

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (document.querySelector('dialog[open]')) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        searchHistory();
      }
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [searchHistory]);
  const meta = views.find((item) => item.id === view);
  const diagnosticTitle =
    view === 'distributed' && diagnostic && diagnostic !== 'overview'
      ? diagnosticViews[diagnostic]
      : null;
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
          aria-label="Tachyron. Performance Lab overview"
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
        <WorkspaceNavigation
          view={view}
          active={active}
          openQuickStart={openQuickStart}
        />
        {workspaceStatus}
      </aside>
      <section
        className="main-wrapper"
        id="workspace-scroll"
        ref={pane}
        tabIndex={-1}
        aria-labelledby="workspace-heading"
      >
        <header
          className={
            view === 'api' || view === 'history' || view === 'experiments'
              ? 'top-header top-header--compact'
              : 'top-header'
          }
        >
          <div className="header-title">
            <h1 ref={heading} id="workspace-heading" tabIndex={-1}>
              {workerResults
                ? 'All worker results'
                : (diagnosticTitle ?? meta?.title)}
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
                    onClick={(event) => {
                      if (
                        event.altKey ||
                        event.ctrlKey ||
                        event.metaKey ||
                        event.shiftKey
                      )
                        return;
                      event.preventDefault();
                      searchHistory();
                    }}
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
      </section>
    </div>
  );
}
