import { describe, expect, it } from 'vitest';
import { getInferredTable } from '../lib/inferTable';

describe('getInferredTable', () => {
  it.each([
    'SELECT * FROM users',
    'select id, name from users;',
    'SELECT * FROM users u WHERE u.id = 1',
    '-- note\nSELECT *\nFROM users\nORDER BY id LIMIT 10',
  ])('allows editing for %j', (sql) => {
    expect(getInferredTable(sql)).toBe('users');
  });

  it.each([
    'SELECT * FROM public.users',
    'SELECT * FROM users, orders',
    'SELECT * FROM users\nJOIN orders ON 1 = 1',
    'SELECT name AS email FROM users',
    'SELECT * FROM users; DELETE FROM users',
    'SELECT * FROM (SELECT * FROM users) t',
    'DELETE FROM users',
    '',
  ])('keeps %j read-only', (sql) => {
    expect(getInferredTable(sql)).toBeUndefined();
  });
});
