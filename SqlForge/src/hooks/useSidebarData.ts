import { useCallback, useEffect, useState } from 'react';
import { api, type Favorite } from '../api';

export interface HistoryEntry {
  id: string;
  connection_id: string;
  sql: string;
  status: string;
  timestamp: string;
  duration_ms: number;
}

/** History and favourites, loaded when the sidebar tab that shows them is opened. */
export function useSidebarData(activeTab: string) {
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [favorites, setFavorites] = useState<Favorite[]>([]);

  const loadHistory = useCallback(
    () => Promise.resolve(api.getHistory()).then(setHistory).catch(e => console.error(e)),
    [],
  );

  const loadFavorites = useCallback(
    () => Promise.resolve(api.getFavorites()).then(setFavorites).catch(e => console.error(e)),
    [],
  );

  useEffect(() => {
    window.addEventListener('sqlforge:favorites-changed', loadFavorites);
    return () => window.removeEventListener('sqlforge:favorites-changed', loadFavorites);
  }, [loadFavorites]);

  useEffect(() => {
    if (activeTab === 'history') loadHistory();
    if (activeTab === 'connections') loadFavorites();
  }, [activeTab, loadHistory, loadFavorites]);

  const removeFavorite = (id: string) => api.removeFavorite(id).then(() => loadFavorites());

  return { history, favorites, loadHistory, loadFavorites, removeFavorite };
}
