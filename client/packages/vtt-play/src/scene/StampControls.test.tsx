// SPDX-License-Identifier: AGPL-3.0-or-later
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
const client = { post };
vi.mock('zephyrex', () => ({
  useClient: () => client,
  writeProblem: async (write: Promise<unknown>, fallback: string) =>
    write.then(
      () => null,
      () => fallback,
    ),
}));

const { StampControls } = await import('./StampControls');

const view = { scene_id: 's1' } as unknown as Parameters<typeof StampControls>[0]['view'];

function stamps(table: Record<string, unknown> = {}) {
  return {
    stamps: [
      { id: 'stool', name: 'Round Stool', state: null, states: [], gone: false, is_hidden: false },
      {
        id: 'table',
        name: 'Round Tavern Table',
        state: null,
        states: ['burnt', 'overturned'],
        gone: false,
        is_hidden: false,
        ...table,
      },
    ],
  };
}

describe('StampControls', () => {
  // A block body: a function beforeEach returns is the test's teardown, and mockReset returns the mock.
  beforeEach(() => {
    post.mockReset();
  });

  it('lists the stamps with states and changes one’s state', async () => {
    let answer = stamps();
    post.mockImplementation((path: string) => Promise.resolve(path.endsWith('/stamps') ? answer : { stamp: {} }));
    render(<StampControls view={view} />);
    const state = await screen.findByRole('combobox', { name: 'Round Tavern Table: state' });
    expect(screen.queryByText('Round Stool')).toBeNull();
    answer = stamps({ state: 'overturned' });
    await userEvent.selectOptions(state, 'overturned');
    expect(post).toHaveBeenCalledWith('/v1/scene/s1/stamp', { stamp: { stamp: 'table', state: 'overturned' } });
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Round Tavern Table: state' })).toHaveValue('overturned'),
    );
  });

  it('hides and shows a stamp, and marks one gone from the map', async () => {
    post.mockImplementation((path: string) =>
      Promise.resolve(path.endsWith('/stamps') ? stamps({ state: 'burnt', gone: true, is_hidden: true }) : { stamp: {} }),
    );
    render(<StampControls view={view} />);
    expect(await screen.findByText(/gone from the map/)).toBeInTheDocument();
    expect(screen.getByText(/hidden from players/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Show Round Tavern Table' }));
    expect(post).toHaveBeenCalledWith('/v1/scene/s1/stamp', { stamp: { stamp: 'table', is_hidden: false } });
  });

  it('shows nothing when no stamp has states, and says when a change is refused', async () => {
    post.mockResolvedValueOnce({ stamps: [{ id: 'stool', name: 'Round Stool', states: [] }] });
    const { container } = render(<StampControls view={view} />);
    await waitFor(() => expect(post).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());

    post.mockImplementation((path: string) =>
      path.endsWith('/stamps') ? Promise.resolve(stamps()) : Promise.reject(new Error('422')),
    );
    render(<StampControls view={{ ...view, scene_id: 's2' } as typeof view} />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Round Tavern Table: state' }), 'burnt');
    expect(await screen.findByRole('alert')).toHaveTextContent('Round Tavern Table didn’t change');
  });
});
