import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach, vi } from 'vitest';

beforeEach(() => {
  localStorage.setItem('tachyron.quick-start.v1', 'dismissed');
  // jsdom has no layout or scrolling; the real browser test exercises navigation.
  vi.stubGlobal('scrollTo', vi.fn());
  // jsdom lacks dialog methods; real browser tests verify top-layer/focus behavior.
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: {
      configurable: true,
      value: vi.fn(function (this: HTMLDialogElement) {
        this.open = true;
      }),
    },
    close: {
      configurable: true,
      value: vi.fn(function (this: HTMLDialogElement) {
        this.open = false;
      }),
    },
  });
});

afterEach(() => {
  cleanup();
  localStorage.removeItem('tachyron.quick-start.v1');
  vi.unstubAllGlobals();
  vi.useRealTimers();
  Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  Reflect.deleteProperty(HTMLDialogElement.prototype, 'close');
});
