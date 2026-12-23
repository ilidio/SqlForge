import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../App';
import { ThemeProvider } from '../lib/ThemeContext';
import { api } from '../api';

vi.mock('../api', () => ({
  api: {
    getConnections: vi.fn(), getConnectionsHealth: vi.fn(), getTables: vi.fn(), getHistory: vi.fn(),
    getFavorites: vi.fn(), removeFavorite: vi.fn(), getTaskHistory: vi.fn(), runQuery: vi.fn(),
    testConnection: vi.fn(), deleteConnection: vi.fn(),
  },
}));
vi.mock('@monaco-editor/react', () => ({
  default: ({ value }: { value: string }) => <textarea aria-label="editor" readOnly value={value} />,
  useMonaco: () => null,
}));

const conn = { id: 'c1', name: 'Alpha', type: 'sqlite' as const, database: 'a.db', filepath: '/tmp/a.db' };
const tables = [{ name: 'users', type: 'table' }];
const mocked = vi.mocked(api);

beforeEach(() => {
  vi.clearAllMocks();
  mocked.getConnections.mockResolvedValue([conn]);
  mocked.getConnectionsHealth.mockResolvedValue({ c1: 'online' });
  mocked.getTables.mockResolvedValue(tables);
  mocked.getHistory.mockResolvedValue([]);
  mocked.getTaskHistory.mockResolvedValue([]);
  mocked.getFavorites.mockResolvedValue([
    { id: 'f1', type: 'query', name: 'Fav query', connection_id: 'c1', target: 'SELECT 42' },
  ]);
  mocked.removeFavorite.mockResolvedValue({});
  mocked.runQuery.mockImplementation(async (_c: string, sql: string) =>
    sql.includes('COUNT(*)')
      ? { columns: ['total'], rows: [{ total: 25 }], error: null }
      : { columns: ['id'], rows: [{ id: 1 }], error: null });
});

const renderApp = async () => {
  render(<ThemeProvider><App /></ThemeProvider>);
  await screen.findByText('Alpha');
  await waitFor(() => expect(screen.getByTitle('Online')).toBeInTheDocument());
};

describe('sidebar and tabs', () => {
  it('lists tables, opens a table tab with its count, and closes it', async () => {
    await renderApp();
    fireEvent.click(screen.getByText('Alpha'));
    fireEvent.click(await screen.findByText('users'));

    await waitFor(() => expect(mocked.runQuery).toHaveBeenCalledTimes(2));
    expect(mocked.runQuery.mock.calls[0][1]).toBe('SELECT * FROM "users" LIMIT 10');
    expect(screen.getAllByText('users').length).toBe(2);
    expect(mocked.getTables).toHaveBeenCalledTimes(1);

    const tabTitle = screen.getAllByText('users').find(e => e.nextElementSibling?.tagName === 'BUTTON')!;
    fireEvent.click(tabTitle.nextElementSibling!);
    await waitFor(() => expect(screen.getAllByText('users').length).toBe(1));
  });

  it('opens a favourite query in an editor tab and filters connections', async () => {
    await renderApp();
    fireEvent.click(await screen.findByText('Fav query'));
    expect(screen.getByLabelText('editor')).toHaveValue('SELECT 42');

    fireEvent.change(screen.getByPlaceholderText('Search connections...'), { target: { value: 'zzz' } });
    expect(screen.queryByText('Alpha')).not.toBeInTheDocument();
  });

  it('collapses and forgets tables when a connection goes offline', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await renderApp();
      fireEvent.click(screen.getByText('Alpha'));
      await screen.findByText('users');

      mocked.getConnectionsHealth.mockResolvedValue({ c1: 'offline' });
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });

      await waitFor(() => expect(screen.queryByText('users')).not.toBeInTheDocument());
      expect(screen.getByTitle('Offline')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the error when tables cannot be listed', async () => {
    mocked.getTables.mockRejectedValue(new Error('boom'));
    await renderApp();
    fireEvent.click(screen.getByText('Alpha'));
    expect(await screen.findByText(/boom/)).toBeInTheDocument();
  });

  it('new query shortcut opens a tab on the first connection', async () => {
    await renderApp();
    fireEvent.keyDown(window, { key: 'q', metaKey: true });
    expect(screen.getByLabelText('editor')).toHaveValue('SELECT * FROM ');
  });
});
