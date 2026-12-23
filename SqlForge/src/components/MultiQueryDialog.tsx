import { useState } from 'react';
import { toast } from 'sonner';
import { Play } from 'lucide-react';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { api, type ConnectionConfig, type MultiQueryResult } from '../api';
import { queryError } from '@/lib/queryResult';
import { errorMessage } from '@/lib/errors';
import { aggregateResults, compareResults } from '@/lib/multiResults';

interface Props {
    open: boolean;
    onOpenChange: (open: boolean) => void;
    connections: ConnectionConfig[];
}

type View = 'separate' | 'combined' | 'compare';

function Grid({ columns, rows }: { columns: string[], rows: Record<string, unknown>[] }) {
    return (
        <div className="overflow-auto max-h-56 border rounded">
            <table className="w-full text-[11px] font-mono whitespace-nowrap">
                <thead className="bg-muted sticky top-0">
                    <tr>{columns.map(c => <th key={c} className="p-1.5 text-left">{c}</th>)}</tr>
                </thead>
                <tbody>
                    {rows.map((row, i) => (
                        <tr key={i} className="border-t">
                            {columns.map(c => <td key={c} className="p-1.5">{row[c] === null ? 'NULL' : String(row[c] ?? '')}</td>)}
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

export function MultiQueryDialog({ open, onOpenChange, connections }: Props) {
    const [selected, setSelected] = useState<string[]>([]);
    const [sql, setSql] = useState('');
    const [results, setResults] = useState<MultiQueryResult[]>([]);
    const [view, setView] = useState<View>('separate');
    const [running, setRunning] = useState(false);

    const toggle = (id: string) => setSelected(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]);

    const run = async () => {
        setRunning(true);
        setResults([]);
        try {
            const ids = selected.filter(id => connections.some(c => c.id === id));
            const res = await api.runMultiQuery(ids, sql);
            setResults(res.results.map(r => ({ ...r, error: queryError(r) })));
        } catch (e) {
            toast.error(errorMessage(e));
        } finally {
            setRunning(false);
        }
    };

    const ok = results.filter(r => !r.error);
    const combined = aggregateResults(ok);
    const differences = compareResults(ok);

    return (
        <Dialog open={open} onOpenChange={onOpenChange}>
            <DialogContent className="max-w-4xl max-h-[85vh] overflow-auto">
                <DialogHeader>
                    <DialogTitle>Run on several connections</DialogTitle>
                    <DialogDescription>Read-only connections still reject statements that modify data.</DialogDescription>
                </DialogHeader>
                <div className="flex flex-wrap gap-3">
                    {connections.map(c => (
                        <label key={c.id} className="flex items-center gap-1.5 text-xs cursor-pointer">
                            <Checkbox checked={selected.includes(c.id!)} onCheckedChange={() => toggle(c.id!)} aria-label={c.name} />
                            {c.name}
                            {c.environment === 'production' && <span className="text-rose-500 font-bold">PROD</span>}
                        </label>
                    ))}
                </div>
                <textarea
                    aria-label="SQL to run"
                    className="w-full h-24 rounded-md border bg-background p-2 text-xs font-mono"
                    value={sql}
                    onChange={e => setSql(e.target.value)}
                    placeholder="SELECT COUNT(*) FROM users"
                />
                <div className="flex items-center gap-2">
                    <Button size="sm" className="gap-1.5" onClick={run} loading={running} disabled={!selected.length || !sql.trim()}>
                        <Play size={13} /> Run
                    </Button>
                    {results.length > 0 && (['separate', 'combined', 'compare'] as View[]).map(v => (
                        <Button key={v} size="sm" variant={view === v ? 'secondary' : 'ghost'} onClick={() => setView(v)} className="capitalize">{v}</Button>
                    ))}
                </div>

                {results.filter(r => r.error).map(r => (
                    <p key={r.connection_id} className="text-xs text-destructive">{r.name}: {r.error}</p>
                ))}
                {view === 'separate' && ok.map(r => (
                    <div key={r.connection_id} className="space-y-1">
                        <p className="text-xs font-bold">{r.name} · {r.rows.length} rows{r.truncated ? ' (truncated)' : ''}</p>
                        <Grid columns={r.columns} rows={r.rows} />
                    </div>
                ))}
                {view === 'combined' && results.length > 0 && <Grid columns={combined.columns} rows={combined.rows} />}
                {view === 'compare' && results.length > 0 && (
                    ok.length < 2 ? <p className="text-xs">At least two successful results are needed.</p>
                        : differences.rows.length === 0 ? <p className="text-xs text-emerald-600">All results contain the same rows.</p>
                            : <Grid columns={differences.columns} rows={differences.rows} />
                )}
            </DialogContent>
        </Dialog>
    );
}
