import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { buildCountQuery, buildTableQuery, clampPageSize, quoteIdent } from '../lib/sqlDialect';
import { buildJoinSql } from '../lib/buildJoinSql';
import { findParameters } from '../lib/queryParams';
import { rowsFromTsv, toTsv } from '../lib/clipboard';
import { aggregateResults, compareResults } from '../lib/multiResults';
import { ResultsTable } from '../components/ResultsTable';
import { api, type TableSchema } from '../api';

vi.mock('../api', () => ({ api: { runBatchQueries: vi.fn() } }));

describe('table view SQL', () => {
  it('quotes identifiers per dialect', () => {
    expect(quoteIdent('order', 'postgresql')).toBe('"order"');
    expect(quoteIdent('a`b', 'mysql')).toBe('`a``b`');
    expect(quoteIdent('a]b', 'mssql')).toBe('[a]]b]');
    expect(quoteIdent('employees', 'oracle')).toBe('employees');
    expect(quoteIdent('order', 'oracle')).toBe('"ORDER"');
    expect(quoteIdent('My Table', 'oracle')).toBe('"My Table"');
  });

  it('pages with sort and offset in each dialect', () => {
    const view = { limit: 10, offset: 20, sortColumn: 'id', sortDirection: 'DESC' as const };
    expect(buildTableQuery('t', 'postgresql', view)).toBe('SELECT * FROM "t" ORDER BY "id" DESC LIMIT 10 OFFSET 20');
    expect(buildTableQuery('t', 'mssql', { limit: 10 })).toBe('SELECT * FROM [t] ORDER BY (SELECT NULL) OFFSET 0 ROWS FETCH NEXT 10 ROWS ONLY');
    expect(buildTableQuery('t', 'oracle', view)).toBe('SELECT * FROM t ORDER BY id DESC OFFSET 20 ROWS FETCH NEXT 10 ROWS ONLY');
    expect(buildCountQuery('select', 'sqlite')).toBe('SELECT COUNT(*) AS total FROM "select"');
  });

  it('never uses a zero or negative page size', () => {
    expect(clampPageSize(0)).toBe(10);
    expect(clampPageSize(-5)).toBe(10);
    expect(clampPageSize(NaN)).toBe(10);
  });
});

describe('query builder joins', () => {
  const table = (name: string, foreign_keys: TableSchema['foreign_keys'] = []): TableSchema =>
    ({ name, columns: [], foreign_keys, indexes: [] });
  const schemas = [
    table('users'),
    table('orders', [{ constrained_column: 'buyer', referred_table: 'users', referred_column: 'uid' }]),
    table('logs'),
  ];

  it('joins on the declared foreign key and keeps unrelated tables', () => {
    const sql = buildJoinSql(['users', 'logs', 'orders'], schemas, { logs: ['msg'] }, 'sqlite');
    expect(sql).toContain('JOIN "orders" ON "orders"."buyer" = "users"."uid"');
    expect(sql).toContain('CROSS JOIN "logs"');
    expect(sql).toContain('"logs"."msg"');
    expect(sql).not.toContain('users_id');
  });
});

describe('parameters and spreadsheets', () => {
  it('finds placeholders outside strings, comments and casts', () => {
    expect(findParameters("SELECT ':no', a::text FROM t -- :no\nWHERE a = :id AND b = :name OR c = :id")).toEqual(['id', 'name']);
  });

  it('round trips rows through TSV, with or without a header', () => {
    const rows = [{ id: '1', note: 'a\nb\t"c"' }, { id: '2', note: null }];
    expect(rowsFromTsv(toTsv(['id', 'note'], rows), ['id', 'note'])).toEqual(rows);
    expect(rowsFromTsv('3\tx\r\n', ['id', 'note'])).toEqual([{ id: '3', note: 'x' }]);
    expect(() => rowsFromTsv('1\t2\t3', ['id', 'note'])).toThrow('expected 2');
  });
});

describe('multi connection results', () => {
  const result = (name: string, ids: number[]) =>
    ({ connection_id: name, name, columns: ['id'], rows: ids.map(id => ({ id })), error: null });

  it('labels combined rows and reports differences', () => {
    const results = [result('a', [1, 2]), result('b', [2, 3])];
    expect(aggregateResults(results).rows).toHaveLength(4);
    expect(compareResults(results).rows).toEqual([
      { id: 1, 'count in a': 1, 'count in b': 0 },
      { id: 3, 'count in a': 0, 'count in b': 1 },
    ]);
  });
});

describe('grid editing', () => {
  const data = { columns: ['id', 'name'], rows: [{ id: 1, name: null }], error: null };
  beforeEach(() => vi.clearAllMocks());

  it('does not turn NULL into an empty string when nothing was typed', () => {
    render(<ResultsTable connectionId="c" tableName="t" data={data} />);
    fireEvent.doubleClick(screen.getByText('NULL'));
    fireEvent.blur(screen.getByDisplayValue(''));
    expect(screen.queryByText(/pending changes/)).not.toBeInTheDocument();
  });

  it('previews rows pasted from a spreadsheet before inserting', async () => {
    Object.assign(navigator, { clipboard: { readText: vi.fn().mockResolvedValue('id\tname\n2\tbea'), writeText: vi.fn() } });
    render(<ResultsTable connectionId="c" tableName="t" data={data} />);
    fireEvent.click(screen.getByText('Paste from spreadsheet'));
    await waitFor(() => expect(screen.getByText(/INSERT INTO t \(id, name\) VALUES \('2', 'bea'\)/)).toBeInTheDocument());
    expect(api.runBatchQueries).not.toHaveBeenCalled();
  });
});
