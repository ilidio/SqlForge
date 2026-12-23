import { useEffect, useState } from 'react';
import { api, type ConnectionConfig } from '../api';
import { errorMessage } from '../lib/errors';
import type { HealthStatuses } from './useConnectionHealth';

type DbObject = { name: string; type: string };

function without<T>(record: Record<string, T>, keys: string[]): Record<string, T> {
  if (!keys.some(key => key in record)) return record;
  const next = { ...record };
  keys.forEach(key => delete next[key]);
  return next;
}

/** Expanded connections in the explorer and the objects listed under them. */
export function useConnectionTree(
  healthStatuses: HealthStatuses,
  onSelectConnection?: (connId: string) => void,
  onConnect?: (connId: string) => void,
) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [tables, setTables] = useState<Record<string, DbObject[]>>({});
  const [loadingIds, setLoadingIds] = useState<Set<string>>(new Set());
  const [connectionErrors, setConnectionErrors] = useState<Record<string, string>>({});

  // Collapse and forget the tables of connections that went offline.
  useEffect(() => {
    const offline = Object.keys(healthStatuses).filter(id => healthStatuses[id] === 'offline');
    setTables(prev => without(prev, offline));
    setExpanded(prev => offline.some(id => prev[id]) ? without(prev, offline) : prev);
  }, [healthStatuses]);

  const toggleConnection = async (conn: ConnectionConfig) => {
    const id = conn.id;
    if (!id) return;
    onSelectConnection?.(id);

    const isExpanded = expanded[id];
    // Expanding an offline connection connects instead.
    if (!isExpanded && healthStatuses[id] !== 'online') {
      onConnect?.(id);
      return;
    }

    setExpanded(prev => ({ ...prev, [id]: !isExpanded }));
    // Fetch when expanding without tables, or after an error.
    if (isExpanded || (tables[id] && !connectionErrors[id])) return;

    setLoadingIds(prev => new Set(prev).add(id));
    try {
      setConnectionErrors(prev => without(prev, [id]));
      const objects = await api.getTables(id);
      setTables(prev => ({ ...prev, [id]: objects }));
    } catch (e) {
      console.error(e);
      setConnectionErrors(prev => ({ ...prev, [id]: errorMessage(e) }));
      // Keep it expanded so the error is visible.
      setExpanded(prev => ({ ...prev, [id]: true }));
    } finally {
      setLoadingIds(prev => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  /** Object groups (Tables, Views, ...) share the expanded map with connections. */
  const setGroupExpanded = (key: string, value: boolean) => setExpanded(prev => ({ ...prev, [key]: value }));

  return { expanded, tables, loadingIds, connectionErrors, toggleConnection, setGroupExpanded };
}
