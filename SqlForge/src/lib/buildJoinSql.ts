import type { TableSchema } from '../api';
import { quoteIdent, type DbType } from './sqlDialect';

/**
 * Builds the Query Builder SELECT. Join conditions come only from declared
 * foreign keys; a table with none towards the rest is added as an explicit,
 * commented CROSS JOIN so it is neither dropped nor joined on invented columns.
 */
export function buildJoinSql(
  tables: string[],
  schemas: TableSchema[],
  selected: Record<string, string[]>,
  dbType?: DbType,
): string {
  if (tables.length === 0) return '-- No tables selected';
  const q = (name: string) => quoteIdent(name, dbType);
  const col = (table: string, column: string) => `${q(table)}.${q(column)}`;

  const conditionsBetween = (a: string, b: string): string[] => {
    const links = (from: string, to: string) =>
      (schemas.find(s => s.name === from)?.foreign_keys ?? [])
        .filter(fk => fk.referred_table === to)
        .map(fk => `${col(from, fk.constrained_column)} = ${col(to, fk.referred_column)}`);
    return a === b ? [] : [...links(a, b), ...links(b, a)];
  };

  const joined = [tables[0]];
  const pending = tables.slice(1);
  const joins: string[] = [];
  while (pending.length) {
    const index = pending.findIndex(t => joined.some(j => conditionsBetween(t, j).length));
    if (index === -1) {
      const table = pending.shift()!;
      joins.push(`CROSS JOIN ${q(table)} -- no foreign key found: add a join condition`);
      joined.push(table);
      continue;
    }
    const [table] = pending.splice(index, 1);
    const on = joined.flatMap(j => conditionsBetween(table, j));
    joins.push(`JOIN ${q(table)} ON ${on.join(' AND ')}`);
    joined.push(table);
  }

  const columns = tables.flatMap(t => (selected[t] ?? []).map(c => col(t, c)));
  const select = columns.length ? columns.join(',\n  ') : '*';
  return [`SELECT\n  ${select}`, `FROM ${q(tables[0])}`, ...joins].join('\n');
}
