import type { MultiQueryResult } from '../api';

type Row = Record<string, unknown>;
const SOURCE = '_connection';

/** Every row of every result, labelled with its connection. */
export function aggregateResults(results: MultiQueryResult[]) {
  const columns = [SOURCE, ...new Set(results.flatMap(r => r.columns))];
  const rows: Row[] = results.flatMap(r => r.rows.map(row => ({ [SOURCE]: r.name, ...row })));
  return { columns, rows };
}

/** Rows whose number of occurrences differs between connections, with the count per connection. */
export function compareResults(results: MultiQueryResult[]) {
  const columns = [...new Set(results.flatMap(r => r.columns))];
  const seen = new Map<string, { row: Row, counts: number[] }>();
  results.forEach((result, i) => {
    for (const row of result.rows) {
      const key = JSON.stringify(columns.map(c => row[c] ?? null));
      const entry = seen.get(key) ?? { row, counts: results.map(() => 0) };
      entry.counts[i] += 1;
      seen.set(key, entry);
    }
  });
  const labels = results.map((r, i) => `count in ${r.name}${results.findIndex(x => x.name === r.name) === i ? '' : ` (${i + 1})`}`);
  const rows = [...seen.values()]
    .filter(({ counts }) => counts.some(n => n !== counts[0]))
    .map(({ row, counts }) => ({ ...row, ...Object.fromEntries(labels.map((l, i) => [l, counts[i]])) }));
  return { columns: [...columns, ...labels], rows };
}
