import type { ConnectionConfig } from '../api';

export type DbType = ConnectionConfig['type'];

const PLAIN_ORACLE = /^[a-z_][a-z0-9_$#]*$/;
const ORACLE_RESERVED = new Set([
  'access', 'all', 'and', 'any', 'as', 'by', 'check', 'column', 'comment', 'date', 'from', 'group', 'index',
  'level', 'mode', 'number', 'order', 'resource', 'row', 'rows', 'select', 'size', 'start', 'table', 'uid',
  'user', 'values', 'view', 'where',
]);

/** Quotes an identifier the way the target engine expects it. */
export function quoteIdent(name: string, dbType?: DbType): string {
  if (dbType === 'mysql') return `\`${name.replace(/`/g, '``')}\``;
  if (dbType === 'mssql') return `[${name.replace(/]/g, ']]')}]`;
  if (dbType === 'oracle') {
    // The backend reports case-insensitive Oracle names in lower case; quoting those would break them.
    if (PLAIN_ORACLE.test(name)) return ORACLE_RESERVED.has(name) ? `"${name.toUpperCase()}"` : name;
  }
  return `"${name.replace(/"/g, '""')}"`;
}

export const DEFAULT_PAGE_SIZE = 10;

export function clampPageSize(size: number | undefined): number {
  if (!size || !Number.isFinite(size) || size < 1) return DEFAULT_PAGE_SIZE;
  return Math.min(Math.floor(size), 5000);
}

export interface TableQuery {
  limit: number;
  offset?: number;
  sortColumn?: string | null;
  sortDirection?: 'ASC' | 'DESC' | null;
}

export function buildTableQuery(table: string, dbType: DbType | undefined, q: TableQuery): string {
  const limit = clampPageSize(q.limit);
  const offset = Math.max(0, Math.floor(q.offset ?? 0));
  const order = q.sortColumn && q.sortDirection
    ? ` ORDER BY ${quoteIdent(q.sortColumn, dbType)} ${q.sortDirection === 'DESC' ? 'DESC' : 'ASC'}`
    : '';
  const select = `SELECT * FROM ${quoteIdent(table, dbType)}`;
  if (dbType === 'mssql') {
    // OFFSET/FETCH is only valid after an ORDER BY.
    return `${select}${order || ' ORDER BY (SELECT NULL)'} OFFSET ${offset} ROWS FETCH NEXT ${limit} ROWS ONLY`;
  }
  if (dbType === 'oracle') return `${select}${order} OFFSET ${offset} ROWS FETCH NEXT ${limit} ROWS ONLY`;
  return `${select}${order} LIMIT ${limit}${offset ? ` OFFSET ${offset}` : ''}`;
}

export function buildCountQuery(table: string, dbType?: DbType): string {
  return `SELECT COUNT(*) AS total FROM ${quoteIdent(table, dbType)}`;
}

export const isSqlDb = (dbType?: DbType) => dbType !== 'redis' && dbType !== 'mongodb';
