import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { MultiQueryDialog } from '../components/MultiQueryDialog';
import { QueryParameterDialog } from '../components/QueryParameterDialog';
import { ConnectionModal } from '../components/ConnectionModal';
import { ConnectionSharing } from '../components/ConnectionSharing';
import { QueryTab } from '../components/QueryTab';
import { ThemeProvider } from '../lib/ThemeContext';
import { useTaskFailureAlerts } from '../lib/useTaskFailureAlerts';
import { api, type ConnectionConfig } from '../api';

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() } }));
vi.mock('../api', () => ({
  api: {
    runMultiQuery: vi.fn(), saveConnection: vi.fn(), testConnection: vi.fn(), discoverConnections: vi.fn(),
    exportConnections: vi.fn(), importConnections: vi.fn(), getTaskHistory: vi.fn(), explainQuery: vi.fn(),
    getTables: vi.fn(),
  },
}));
vi.mock('@monaco-editor/react', () => ({ default: () => <div />, useMonaco: () => null }));
vi.mock('../components/VisualExplain', () => ({
  VisualExplain: ({ plan }: { plan: unknown }) => <pre>plan:{JSON.stringify(plan)}</pre>,
}));

const mocked = vi.mocked(api);
const connections: ConnectionConfig[] = [
  { id: 'a', name: 'Alpha', type: 'sqlite', database: 'a' },
  { id: 'b', name: 'Beta', type: 'sqlite', database: 'b', environment: 'production' },
];

beforeEach(() => vi.clearAllMocks());

describe('MultiQueryDialog', () => {
  it('runs on the selected connections and shows rows, errors and differences', async () => {
    mocked.runMultiQuery.mockResolvedValue({ results: [
      { connection_id: 'a', name: 'Alpha', columns: ['n'], rows: [{ n: 1 }], error: null, truncated: false },
      { connection_id: 'b', name: 'Beta', columns: [], rows: [], error: 'no such table', truncated: false },
    ] });
    render(<MultiQueryDialog open onOpenChange={() => {}} connections={connections} />);
    const run = screen.getByRole('button', { name: /run/i });
    expect(run).toBeDisabled();

    fireEvent.click(screen.getByRole('checkbox', { name: 'Alpha' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Beta' }));
    fireEvent.change(screen.getByLabelText('SQL to run'), { target: { value: 'SELECT 1' } });
    fireEvent.click(run);

    expect(await screen.findByText('Beta: no such table')).toBeInTheDocument();
    expect(mocked.runMultiQuery).toHaveBeenCalledWith(['a', 'b'], 'SELECT 1');
    expect(screen.getByText('Alpha · 1 rows')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'compare' }));
    expect(screen.getByText('At least two successful results are needed.')).toBeInTheDocument();
  });

  it('reports a failed request', async () => {
    mocked.runMultiQuery.mockRejectedValue(new Error('down'));
    render(<MultiQueryDialog open onOpenChange={() => {}} connections={connections} />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Alpha' }));
    fireEvent.change(screen.getByLabelText('SQL to run'), { target: { value: 'SELECT 1' } });
    fireEvent.click(screen.getByRole('button', { name: /run/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('down'));
  });
});

describe('QueryParameterDialog', () => {
  const props = { title: 'Run', description: 'Values', names: ['id', 'who'], initial: { id: '7' }, confirmLabel: 'Go' };

  it('submits one value per parameter, starting from the defaults', () => {
    const onConfirm = vi.fn();
    render(<QueryParameterDialog {...props} onCancel={() => {}} onConfirm={onConfirm} />);
    expect(screen.getByLabelText(':id')).toHaveValue('7');
    fireEvent.change(screen.getByLabelText(':who'), { target: { value: 'ana' } });
    fireEvent.click(screen.getByRole('button', { name: 'Go' }));
    expect(onConfirm).toHaveBeenCalledWith({ id: '7', who: 'ana' }, '');
  });

  it('requires a name when saving, and can be cancelled', () => {
    const onCancel = vi.fn();
    render(<QueryParameterDialog {...props} askName onCancel={onCancel} onConfirm={() => {}} />);
    expect(screen.getByRole('button', { name: 'Go' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCancel).toHaveBeenCalled();
  });
});

describe('ConnectionModal SSL and SSH', () => {
  it('saves the settings entered for a network connection', async () => {
    mocked.saveConnection.mockResolvedValue({} as ConnectionConfig);
    const editing: ConnectionConfig = { id: 'p', name: 'PG', type: 'postgresql', database: 'd', host: 'db', port: 5432 };
    render(<ConnectionModal isOpen onClose={() => {}} onSave={() => {}} editingConnection={editing} />);

    fireEvent.click(document.getElementById('ssl-enabled')!);
    fireEvent.change(screen.getByLabelText('Verification'), { target: { value: 'verify-ca' } });
    fireEvent.change(screen.getByLabelText('CA certificate path (optional)'), { target: { value: '/ca.pem' } });
    fireEvent.click(document.getElementById('ssh-enabled')!);
    fireEvent.change(screen.getByLabelText('SSH Host'), { target: { value: 'bastion' } });
    fireEvent.change(screen.getByLabelText('SSH Username'), { target: { value: 'ops' } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));

    await waitFor(() => expect(mocked.saveConnection).toHaveBeenCalled());
    const saved = mocked.saveConnection.mock.calls[0][0];
    expect(saved.ssl).toEqual({ enabled: true, mode: 'verify-ca', ca_path: '/ca.pem' });
    expect(saved.ssh).toMatchObject({ enabled: true, host: 'bastion', port: 22, username: 'ops' });
  });
});

describe('ConnectionSharing', () => {
  const pick = (content: string) => fireEvent.change(screen.getByTestId('import-connections-file'), {
    target: { files: [{ text: () => Promise.resolve(content) }] },
  });

  it('downloads the export', async () => {
    mocked.exportConnections.mockResolvedValue({ version: 1, connections: [] });
    const create = vi.fn(() => 'blob:x');
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<ConnectionSharing />);
    fireEvent.click(screen.getByRole('button', { name: /export/i }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(create).toHaveBeenCalled();
    click.mockRestore();
  });

  it('imports a file and reports a broken one', async () => {
    mocked.importConnections.mockResolvedValue({ imported: 2 });
    const onImported = vi.fn();
    render(<ConnectionSharing onImported={onImported} />);

    pick('{"version":1,"connections":[]}');
    await waitFor(() => expect(onImported).toHaveBeenCalled());
    expect(mocked.importConnections).toHaveBeenCalledWith({ version: 1, connections: [] });

    pick('not json');
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Import failed')));
    expect(mocked.importConnections).toHaveBeenCalledTimes(1);
  });
});

describe('useTaskFailureAlerts', () => {
  afterEach(() => vi.useRealTimers());

  it('only reports failures that happen after the first poll', async () => {
    vi.useFakeTimers();
    const run = (id: number, status: string) => ({ id, status }) as never;
    mocked.getTaskHistory.mockResolvedValueOnce([run(1, 'error')]);
    mocked.getTaskHistory.mockResolvedValue([run(2, 'error'), run(1, 'error')]);
    const { unmount } = renderHook(() => useTaskFailureAlerts(1000));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(toast.error).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(toast.error).toHaveBeenCalledTimes(1);
    unmount();
  });
});

describe('plan comparison', () => {
  it('keeps the baseline plan beside the latest one', async () => {
    mocked.explainQuery.mockResolvedValueOnce({ plan: 'first', dialect: 'sqlite', error: null });
    mocked.explainQuery.mockResolvedValue({ plan: 'second', dialect: 'sqlite', error: null });
    render(<QueryTab connectionId="a" dbType="sqlite" initialSql="SELECT 1" />, { wrapper: ({ children }) => <ThemeProvider defaultTheme="dark">{children}</ThemeProvider> });

    fireEvent.click(screen.getByRole('button', { name: /explain/i }));
    await screen.findByText('plan:"first"');
    fireEvent.click(screen.getByRole('button', { name: 'Set as baseline' }));
    fireEvent.click(screen.getByRole('button', { name: /^explain/i }));

    await screen.findByText('plan:"second"');
    expect(screen.getByLabelText('Baseline plan')).toHaveTextContent('first');

    fireEvent.click(screen.getByRole('button', { name: 'Clear baseline' }));
    expect(screen.queryByLabelText('Baseline plan')).not.toBeInTheDocument();
  });
});
