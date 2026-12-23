/**
 * /query reports statements without rows through the `error` field
 * ("Query executed successfully ..."). This returns only real failures.
 */
export function queryError(res: { error?: string | null }): string | null {
  return res.error && !res.error.startsWith('Query executed successfully') ? res.error : null;
}
