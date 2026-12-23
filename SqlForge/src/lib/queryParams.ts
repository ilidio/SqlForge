export interface QueryParameter {
  name: string;
  default?: string;
}

// Strings, quoted identifiers and comments are consumed first so ':x' inside them is ignored; so is '::' casts.
const TOKENS = /'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|--[^\n]*|\/\*[\s\S]*?\*\/|::|:([A-Za-z_]\w*)/g;

/** Names of the `:name` placeholders in a query, in order of first appearance. */
export function findParameters(sql: string): string[] {
  const names = new Set<string>();
  for (const match of sql.matchAll(TOKENS)) if (match[1]) names.add(match[1]);
  return [...names];
}
