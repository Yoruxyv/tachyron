import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from 'react';

import Icon from './Icon';
import { views, type View } from './useNavigation';

interface DestinationsProps {
  readonly view: View;
  readonly active: boolean;
  readonly openQuickStart: () => void;
  readonly dismiss?: () => void;
}

const groups: { label: string; destinations: View[] }[] = [
  {
    label: 'Local lab',
    destinations: ['overview', 'experiments', 'compare', 'history'],
  },
  { label: 'Distributed', destinations: ['distributed'] },
  { label: 'Support', destinations: ['api'] },
];

/** Reuse the same destinations and active indicators in both navigation surfaces. */
function Destinations({
  view,
  active,
  openQuickStart,
  dismiss,
}: DestinationsProps) {
  return (
    <>
      <nav aria-label="Dashboard sections" className="navigation">
        {groups.map(({ label, destinations }) => (
          <div className="navigation-group" key={label}>
            <p className="sidebar-label">{label}</p>
            {views
              .filter(({ id }) => destinations.includes(id))
              .map(({ id, label: destination }) => (
                <a
                  key={id}
                  href={`#${id}`}
                  aria-current={view === id ? 'page' : undefined}
                  onClick={dismiss}
                >
                  <Icon name={id} />
                  <span>{destination}</span>
                  {id === 'experiments' && active && (
                    <span
                      className="activity-dot"
                      aria-label="Active experiment"
                    />
                  )}
                </a>
              ))}
          </div>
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
    </>
  );
}

function wrapMenuTab(event: KeyboardEvent<HTMLDialogElement>) {
  if (event.key !== 'Tab') return;
  const first =
    event.currentTarget.querySelector<HTMLButtonElement>('.navigation-close');
  const last = event.currentTarget.querySelector<HTMLButtonElement>(
    '.sidebar-quick-start',
  );
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last?.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first?.focus();
  }
}

/** Keep the mobile menu in the browser top layer and outside either scroll pane. */
export default function WorkspaceNavigation(
  props: Omit<DestinationsProps, 'dismiss'>,
) {
  const dialog = useRef<HTMLDialogElement>(null);
  const desktop = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);

  function dismiss() {
    dialog.current?.close();
    setExpanded(false);
  }

  useEffect(() => {
    if (!expanded) return;
    const mobile = window.matchMedia('(max-width: 820px)');
    const resize = () => {
      if (mobile.matches) return;
      dismiss();
      desktop.current
        ?.querySelector<HTMLElement>('[aria-current="page"]')
        ?.focus();
    };
    mobile.addEventListener('change', resize);
    window.addEventListener('hashchange', dismiss);
    return () => {
      mobile.removeEventListener('change', resize);
      window.removeEventListener('hashchange', dismiss);
    };
  }, [expanded]);

  useLayoutEffect(() => {
    if (expanded)
      dialog.current
        ?.querySelector<HTMLElement>('[aria-current="page"]')
        ?.focus();
  }, [expanded]);

  function open() {
    const modal = dialog.current;
    if (!modal) return;
    modal.showModal();
    setExpanded(true);
  }

  function replayQuickStart() {
    dismiss();
    props.openQuickStart();
  }

  return (
    <>
      <div className="desktop-navigation" ref={desktop}>
        <Destinations {...props} />
      </div>
      <button
        className="mobile-menu"
        type="button"
        aria-haspopup="dialog"
        aria-controls="mobile-navigation"
        aria-expanded={expanded}
        onClick={open}
      >
        Navigation
      </button>
      <dialog
        id="mobile-navigation"
        className="navigation-drawer"
        aria-labelledby="navigation-title"
        ref={dialog}
        onClose={() => setExpanded(dialog.current?.open ?? false)}
        onKeyDown={wrapMenuTab}
      >
        <header className="navigation-drawer-heading">
          <h2 id="navigation-title">Navigation</h2>
          <button
            className="navigation-close"
            type="button"
            aria-label="Close navigation"
            onClick={dismiss}
          >
            Close
          </button>
        </header>
        {expanded && (
          <Destinations
            {...props}
            dismiss={dismiss}
            openQuickStart={replayQuickStart}
          />
        )}
      </dialog>
    </>
  );
}
