import { useLayoutEffect, useRef, type KeyboardEvent } from 'react';

import { workspaceScrollPane } from '@/components/workspaceScroll';

import type { useQuickStart } from './useQuickStart';

const inset = 12;

/** Keep a coach card beside its target when space permits, or dock it near the target. */
function position(
  card: HTMLElement,
  spotlight: HTMLElement,
  target?: HTMLElement,
) {
  const width = document.documentElement.clientWidth;
  const height = window.innerHeight;
  const rect = target?.getBoundingClientRect();
  const left = Math.max(inset, (rect?.left ?? 0) - 6);
  const top = Math.max(inset, (rect?.top ?? 0) - 6);
  const right = Math.min(width - inset, (rect?.right ?? 0) + 6);
  const bottom = Math.min(height - inset, (rect?.bottom ?? 0) + 6);
  const visible = Boolean(rect && right > left && bottom > top);
  spotlight.hidden = !visible;
  const cardWidth = card.offsetWidth;
  const cardHeight = card.offsetHeight;
  let x = (width - cardWidth) / 2;
  let y = (height - cardHeight) / 2;
  if (visible) {
    Object.assign(spotlight.style, {
      left: `${left}px`,
      top: `${top}px`,
      width: `${right - left}px`,
      height: `${bottom - top}px`,
    });
    const centered = Math.min(left, width - cardWidth - inset);
    if (right + inset + cardWidth <= width) {
      x = right + inset;
      y = top;
    } else if (left >= cardWidth + inset * 2) {
      x = left - cardWidth - inset;
      y = top;
    } else if (bottom + inset + cardHeight <= height) {
      x = centered;
      y = bottom + inset;
    } else if (top >= cardHeight + inset * 2) {
      x = centered;
      y = top - cardHeight - inset;
    } else {
      y = height - cardHeight - inset;
    }
  }
  card.style.left = `${Math.max(inset, x)}px`;
  card.style.top = `${Math.max(inset, Math.min(y, height - cardHeight - inset))}px`;
}

/** Trap Tab within the native modal, including at the browser-chrome boundary. */
function wrapTab(event: KeyboardEvent<HTMLDialogElement>) {
  if (event.key !== 'Tab') return;
  const controls = event.currentTarget.querySelectorAll<HTMLElement>(
    'a[href], button:not(:disabled)',
  );
  const start = controls[0];
  const end = controls[controls.length - 1];
  const focused = document.activeElement;
  if (
    event.shiftKey &&
    (focused?.isSameNode(start ?? null) || focused?.tagName === 'H2')
  ) {
    event.preventDefault();
    end?.focus();
  } else if (!event.shiftKey && focused?.isSameNode(end ?? null)) {
    event.preventDefault();
    start?.focus();
  }
}

/** Present a modal tour without allowing the highlighted controls to submit work. */
export default function QuickStart({
  tour,
}: {
  readonly tour: ReturnType<typeof useQuickStart>;
}) {
  const { index, step, stepCount } = tour;
  const dialog = useRef<HTMLDialogElement>(null);
  const card = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const spotlight = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const modal = dialog.current;
    if (!modal) return;
    const previous = document.activeElement;
    const pane = workspaceScrollPane();
    const scroll = pane?.scrollTop ?? 0;
    modal.showModal();
    return () => {
      modal.close();
      // After the workspace restores its original view, return the user to their opener.
      requestAnimationFrame(() => {
        if (document.querySelector('dialog[open]')) return;
        const fallback = document.getElementById('main-content');
        const restore =
          previous instanceof HTMLElement &&
          previous !== document.body &&
          previous.getClientRects().length > 0
            ? previous
            : fallback;
        restore?.focus({ preventScroll: true });
        pane?.scrollTo({ top: scroll, behavior: 'instant' });
      });
    };
  }, []);

  useLayoutEffect(() => {
    const panel = card.current;
    const highlight = spotlight.current;
    if (!panel || !highlight) return;
    heading.current?.focus({ preventScroll: true });
    const page = document.querySelector('[data-workspace-view]:not([hidden])');
    const target = step?.targets
      ?.map((id) =>
        page?.querySelector<HTMLElement>(`[data-tour-target="${id}"]`),
      )
      .find((element) => Boolean(element?.getClientRects().length));
    const update = () => position(panel, highlight, target ?? undefined);
    const pane = workspaceScrollPane();
    update();
    function reveal() {
      if (target) {
        const bounds = target.getBoundingClientRect();
        if (
          bounds.top < (pane?.getBoundingClientRect().top ?? 0) + inset ||
          bounds.bottom > window.innerHeight - inset
        ) {
          target.scrollIntoView({ block: 'start', behavior: 'instant' });
        }
      }
      update();
    }
    const frame = requestAnimationFrame(reveal);
    const observer = new ResizeObserver(update);
    observer.observe(panel);
    if (target) observer.observe(target);
    const workspace = document.getElementById('main-content');
    if (workspace) observer.observe(workspace);
    window.addEventListener('resize', reveal);
    pane?.addEventListener('scroll', update, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener('resize', reveal);
      pane?.removeEventListener('scroll', update);
    };
  }, [step]);

  const final = index === stepCount - 1;
  let advance = step ? 'Next' : 'Start Quick Start';
  if (final) advance = 'Finish';
  return (
    <dialog
      ref={dialog}
      className="quick-start"
      aria-labelledby="quick-start-title"
      aria-describedby="quick-start-body"
      onCancel={(event) => {
        event.preventDefault();
        tour.close('dismissed');
      }}
      onKeyDown={wrapTab}
    >
      <div
        className="quick-start-spotlight"
        ref={spotlight}
        hidden
        aria-hidden="true"
      />
      <section ref={card} className="card quick-start-card">
        <h2 id="quick-start-title" ref={heading} tabIndex={-1}>
          {step?.title ?? tour.title}
        </h2>
        <div id="quick-start-body" className="quick-start-body">
          {step ? (
            step.notes.map((note) => <p key={note}>{note}</p>)
          ) : (
            <p aria-live="polite">
              {tour.loading ? 'Checking deployment mode…' : tour.intro}
            </p>
          )}
          {tour.guide && (
            <a
              className="justify-self-start underline underline-offset-4"
              href={tour.guide.href}
              target="_blank"
              rel="noreferrer"
            >
              {tour.guide.label}
            </a>
          )}
        </div>
        {step && index !== null && (
          <div className="quick-start-progress">
            <span>
              Step {index + 1} of {stepCount}
            </span>
            <progress
              aria-label="Quick Start progress"
              value={index + 1}
              max={stepCount}
            />
          </div>
        )}
        <div className="quick-start-actions">
          <button type="button" onClick={() => tour.close('dismissed')}>
            {step ? 'Skip' : 'Skip for now'}
          </button>
          <div>
            {step && (
              <button type="button" onClick={tour.back}>
                Back
              </button>
            )}
            <button
              type="button"
              className="primary"
              disabled={tour.loading}
              onClick={final ? () => tour.close('completed') : tour.next}
            >
              {advance}
            </button>
          </div>
        </div>
      </section>
    </dialog>
  );
}
