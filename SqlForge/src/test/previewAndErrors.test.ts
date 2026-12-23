import { describe, expect, it } from 'vitest';
import { previewSql } from '../lib/sqlPreview';
import { queryError } from '../lib/queryResult';

describe('previewSql', () => {
  it('quotes strings and renders NULL conditions', () => {
    expect(previewSql([
      { type: 'delete', table: 'users', where: { id: 1, name: "O'Brien", note: null } },
      { type: 'insert', table: 'users', data: { id: 2, name: null } },
    ])).toBe(
      "DELETE FROM users WHERE id = 1 AND name = 'O''Brien' AND note IS NULL;\n" +
      'INSERT INTO users (id, name) VALUES (2, NULL);',
    );
  });
});

describe('queryError', () => {
  it('treats the no-rows success message as success', () => {
    expect(queryError({ error: 'Query executed successfully (no rows returned)' })).toBeNull();
    expect(queryError({ error: null })).toBeNull();
    expect(queryError({ error: 'syntax error' })).toBe('syntax error');
  });
});
