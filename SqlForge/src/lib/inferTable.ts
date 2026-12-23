const CLAUSE = '(?:WHERE|ORDER|LIMIT|OFFSET)';
const ALIAS = `(?:\\s+(?:AS\\s+)?(?!${CLAUSE}\\b)[A-Za-z_]\\w*)?`;
const SINGLE_TABLE_SELECT = new RegExp(
  `^SELECT\\s+(?:\\*|[A-Za-z_]\\w*(?:\\s*,\\s*[A-Za-z_]\\w*)*)\\s+FROM\\s+([A-Za-z_]\\w*)${ALIAS}(?:\\s+${CLAUSE}\\b[\\s\\S]*)?$`,
  'i',
);

/**
 * Returns the table a result grid may safely be edited against, or undefined
 * to keep it read-only. Deliberately strict: only a plain single-table SELECT
 * qualifies, because guessing wrong writes to the wrong table.
 */
export function getInferredTable(query: string): string | undefined {
  const q = query
    .replace(/\/\*[\s\S]*?\*\/|--.*$/gm, ' ')
    .trim()
    .replace(/;$/, '')
    .trim();
  if (q.includes(';') || /\b(JOIN|GROUP\s+BY|UNION|INTERSECT|EXCEPT|DISTINCT)\b/i.test(q)) {
    return undefined;
  }
  return q.match(SINGLE_TABLE_SELECT)?.[1];
}
