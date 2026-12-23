type Row = Record<string, unknown>;

/** Tab separated text as Excel and Google Sheets write it, including quoted multi-line cells. */
export function parseTsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"' && cell === '') quoted = true;
    else if (c === '\t') { row.push(cell); cell = ''; }
    else if (c === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; }
    else if (c !== '\r') cell += c;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return rows;
}

const tsvCell = (value: unknown): string => {
  if (value === null || value === undefined) return '';
  const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  return /[\t\n\r"]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
};

export function toTsv(columns: string[], rows: Row[]): string {
  return [columns, ...rows.map(r => columns.map(c => r[c]))].map(line => line.map(tsvCell).join('\t')).join('\n');
}

/**
 * Turns pasted spreadsheet text into rows for `columns`. A first line naming
 * table columns is used as a header; otherwise cells map by position. Empty cells become NULL.
 */
export function rowsFromTsv(text: string, columns: string[]): Row[] {
  const lines = parseTsv(text);
  if (lines.length === 0) return [];
  const first = lines[0].map(h => h.trim().toLowerCase());
  const header = first.map(h => columns.find(c => c.toLowerCase() === h));
  const hasHeader = header.every(Boolean) && new Set(header).size === header.length;
  const names = hasHeader ? (header as string[]) : columns;
  return (hasHeader ? lines.slice(1) : lines).map((line, i) => {
    if (line.length !== names.length) {
      throw new Error(`Line ${i + 1 + (hasHeader ? 1 : 0)} has ${line.length} cells, expected ${names.length}.`);
    }
    return Object.fromEntries(names.map((name, j) => [name, line[j] === '' ? null : line[j]]));
  });
}
