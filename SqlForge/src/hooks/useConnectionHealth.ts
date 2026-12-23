import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '../api';

export type HealthStatuses = Record<string, 'online' | 'offline'>;

/** Polls connection health; manual disconnects override it until reconnected. */
export function useConnectionHealth(refreshTrigger: number) {
  const [polled, setPolled] = useState<HealthStatuses>({});
  const [disconnected, setDisconnected] = useState<Set<string>>(new Set());

  const healthStatuses = useMemo(() => {
    const statuses = { ...polled };
    disconnected.forEach(id => { statuses[id] = 'offline'; });
    return statuses;
  }, [polled, disconnected]);

  const checkHealth = useCallback(() => {
    // Promise callbacks: state is only set once the backend answers.
    Promise.resolve(api.getConnectionsHealth())
      .then(setPolled)
      .catch(e => console.error("Health check failed", e));
  }, []);

  useEffect(() => { checkHealth(); }, [checkHealth, refreshTrigger]);

  useEffect(() => {
    const interval = setInterval(checkHealth, 30000);
    return () => clearInterval(interval);
  }, [checkHealth]);

  const disconnect = (connId: string) => setDisconnected(prev => new Set(prev).add(connId));

  const markConnected = (connId: string) => setDisconnected(prev => {
    const next = new Set(prev);
    next.delete(connId);
    return next;
  });

  return { healthStatuses, disconnect, markConnected };
}
