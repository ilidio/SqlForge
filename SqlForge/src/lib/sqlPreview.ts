export interface BatchOperation {
  type: 'insert' | 'update' | 'delete';
  table: string;
  data?: Record<string, unknown>;
  where?: Record<string, unknown>;
}

const literal = (value: unknown): string => {
  if (value === null || value === undefined) return 'NULL';
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  return `'${text.replace(/'/g, "''")}'`;
};

const assignments = (values: Record<string, unknown>) =>
  Object.entries(values).map(([col, v]) => `${col} = ${literal(v)}`);

const conditions = (values: Record<string, unknown>) =>
  Object.entries(values)
    .map(([col, v]) => (v === null || v === undefined ? `${col} IS NULL` : `${col} = ${literal(v)}`))
    .join(' AND ');

/** Human readable rendering of a batch. For review only: the backend runs parameterised statements. */
export function previewSql(operations: BatchOperation[]): string {
  return operations
    .map(({ type, table, data = {}, where = {} }) => {
      if (type === 'insert') {
        return `INSERT INTO ${table} (${Object.keys(data).join(', ')}) VALUES (${Object.values(data).map(literal).join(', ')});`;
      }
      if (type === 'update') return `UPDATE ${table} SET ${assignments(data).join(', ')} WHERE ${conditions(where)};`;
      return `DELETE FROM ${table} WHERE ${conditions(where)};`;
    })
    .join('\n');
}
