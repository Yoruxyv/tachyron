import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { expect, it, vi } from 'vitest';

import Select from '@/components/Select';

const options = [
  { value: 'a', label: 'Alpha' },
  { value: 'b', label: 'Beta', disabled: true },
  { value: 'c', label: 'Charlie' },
  { value: 'd', label: 'Delta' },
];

/**
 * Render a controlled combobox for selection and accessibility assertions.
 *
 * @returns The rendered view for the current inputs.
 */
function Harness() {
  const [value, setValue] = useState('a');
  return (
    <>
      <Select
        label="Dataset"
        value={value}
        onChange={setValue}
        options={options}
      />
      <button type="button">Next control</button>
    </>
  );
}

it('keeps the highlighted option when a scroll queued before opening arrives late', async () => {
  const user = userEvent.setup();
  const pendingScroll = new Event('scroll');
  vi.spyOn(pendingScroll, 'timeStamp', 'get').mockReturnValue(
    performance.now(),
  );
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('{ArrowDown}{ArrowDown}');
  const intended = screen.getByRole('option', { name: 'Charlie' });
  expect(trigger).toHaveAttribute('aria-activedescendant', intended.id);

  fireEvent(document, pendingScroll);
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute('aria-activedescendant', intended.id);
  await user.keyboard('{Enter}');
  expect(trigger).toHaveValue('c');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
});

it('keeps list scrolling inside the popup and dismisses on a new document scroll', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.click(trigger);
  fireEvent.scroll(screen.getByRole('listbox'));
  expect(trigger).toHaveAttribute('aria-expanded', 'true');

  const newScroll = new Event('scroll');
  vi.spyOn(newScroll, 'timeStamp', 'get').mockReturnValue(performance.now());
  fireEvent(document, newScroll);
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveValue('a');
});

it('keeps the keyboard highlight when a resize notification arrives after placement', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('{ArrowDown}{ArrowDown}');
  const intended = screen.getByRole('option', { name: 'Charlie' });

  fireEvent(window, new Event('resize'));

  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute('aria-activedescendant', intended.id);
  await user.keyboard('{Enter}');
  expect(trigger).toHaveValue('c');
});

it('dismisses without selecting when the viewport actually changes size', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('{ArrowDown}{ArrowDown}');

  vi.stubGlobal('innerWidth', window.innerWidth - 100);
  try {
    fireEvent(window, new Event('resize'));
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveValue('a');
    expect(trigger).toHaveFocus();
  } finally {
    vi.unstubAllGlobals();
  }
});

it('navigates enabled options without changing selection until committed and restores focus', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  expect(trigger).toHaveFocus();
  await user.keyboard('{ArrowDown}{ArrowDown}');
  expect(screen.getByRole('option', { name: 'Charlie' }).id).toBe(
    trigger.getAttribute('aria-activedescendant'),
  );
  expect(screen.getByRole('option', { name: 'Alpha' })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await user.keyboard('{Enter}');
  expect(trigger).toHaveTextContent('Charlie');
  expect(trigger).toHaveFocus();
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  await user.keyboard(' {Home}{Escape}');
  expect(trigger).toHaveTextContent('Charlie');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await user.keyboard('{End} ');
  expect(trigger).toHaveTextContent('Delta');
});

it('supports typeahead, closes on Tab and outside click without stealing focus', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('ch{Enter}');
  expect(trigger).toHaveTextContent('Charlie');
  await user.keyboard('{ArrowUp}{Tab}');
  expect(screen.getByRole('button', { name: 'Next control' })).toHaveFocus();
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  await user.click(trigger);
  await user.click(screen.getByRole('button', { name: 'Next control' }));
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Next control' })).toHaveFocus();
});

it('renders one placeholder and rejects unavailable choices and disabled interactions', async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  const { rerender } = render(
    <Select
      label="Dataset"
      value=""
      placeholder="Choose a registered dataset"
      onChange={change}
      options={options}
    />,
  );
  expect(screen.getAllByText('Choose a registered dataset')).toHaveLength(1);
  await user.click(screen.getByRole('combobox'));
  await user.click(screen.getByRole('option', { name: 'Beta' }));
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByRole('combobox')).toHaveAttribute('aria-expanded', 'true');
  rerender(
    <Select
      label="Dataset"
      value=""
      onChange={change}
      options={options}
      disabled
    />,
  );
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  await user.click(screen.getByRole('combobox'));
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(change).not.toHaveBeenCalled();
});

it('keeps the active option by value when reordered and chooses a fallback when removed', async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  const props = { label: 'Dataset', value: 'a', onChange: change };
  const { rerender } = render(<Select {...props} options={options} />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('{End}');
  const alpha = { value: 'a', label: 'Alpha' };
  const delta = { value: 'd', label: 'Delta' };
  rerender(<Select {...props} options={[delta, alpha]} />);
  expect(trigger).toHaveAttribute(
    'aria-activedescendant',
    screen.getByRole('option', { name: 'Delta' }).id,
  );
  rerender(<Select {...props} options={[alpha]} />);
  expect(trigger).toHaveAttribute(
    'aria-activedescendant',
    screen.getByRole('option', { name: 'Alpha' }).id,
  );
  await user.keyboard('{Enter}');
  expect(change).toHaveBeenCalledExactlyOnceWith('a');
  expect(trigger).toHaveFocus();
});

it('omits the active descendant when no enabled option remains and resumes navigation when options return', async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  const props = { label: 'Dataset', value: 'a', onChange: change };
  const { rerender } = render(<Select {...props} options={options} />);
  const trigger = screen.getByRole('combobox');
  await user.tab();
  await user.keyboard('{End}');
  rerender(
    <Select
      {...props}
      options={[{ value: 'd', label: 'Delta', disabled: true }]}
    />,
  );
  expect(trigger).not.toHaveAttribute('aria-activedescendant');
  await user.keyboard('{Enter}');
  expect(change).not.toHaveBeenCalled();
  rerender(<Select {...props} options={[]} />);
  expect(trigger).not.toHaveAttribute('aria-activedescendant');
  rerender(<Select {...props} options={[{ value: 'c', label: 'Charlie' }]} />);
  const charlie = screen.getByRole('option', { name: 'Charlie' });
  expect(trigger).toHaveAttribute('aria-activedescendant', charlie.id);
  await user.keyboard('{Escape}');
  expect(trigger).not.toHaveAttribute('aria-activedescendant');
  expect(trigger).toHaveFocus();
  await user.click(trigger);
  await user.click(screen.getByRole('option', { name: 'Charlie' }));
  expect(change).toHaveBeenCalledExactlyOnceWith('c');
});
