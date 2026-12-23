import { useEffect, useState } from 'react';
import { api, type ConnectionConfig } from '../api';

/** Saved connections, reloaded whenever `refreshTrigger` changes. */
export function useConnections(refreshTrigger: number) {
  const [connections, setConnections] = useState<ConnectionConfig[]>([]);
  const [loadedTrigger, setLoadedTrigger] = useState<number | null>(null);
  const loadingConnections = loadedTrigger !== refreshTrigger;

  useEffect(() => {
    api.getConnections().then(conns => {
      setConnections(conns);
      setLoadedTrigger(refreshTrigger);
    });
  }, [refreshTrigger]);

  return { connections, loadingConnections };
}
