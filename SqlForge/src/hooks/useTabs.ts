import React, { useCallback, useState } from 'react';
import { toast } from 'sonner';
import { api, type ConnectionConfig } from '../api';
import { buildCountQuery, buildTableQuery, clampPageSize, isSqlDb, type TableQuery } from '../lib/sqlDialect';
import { errorMessage } from '../lib/errors';
import { queryError } from '../lib/queryResult';
import type { QueryParameter } from '../lib/queryParams';

export interface Tab {
  id: string;
  title: string;
  type: 'query' | 'table' | 'browser' | 'diagram' | 'schema' | 'builder' | 'locks';
  connectionId: string;
  content?: string; // For query: sql; For table: tableName; For schema: tableName
  parameters?: QueryParameter[];
  data?: {columns: string[], rows: Record<string, unknown>[], error: string | null};
  sortColumn?: string | null;
  sortDirection?: 'ASC' | 'DESC' | null;
  pageSize?: number;
  page?: number;
  totalRows?: number;
}

/** Open tabs, plus the paging and sorting of table tabs. */
export function useTabs(connections: ConnectionConfig[]) {
  const [tabs, setTabs] = useState<Tab[]>([]);
  const [activeTabId, setActiveTabId] = useState<string | null>(null);
  // Latest table request per tab: older responses are dropped.
  const tableRequests = React.useRef<Record<string, number>>({});

  const handleOpenBuilder = (connId: string) => {
    const newTab: Tab = {
        id: Math.random().toString(36).substring(7),
        title: 'Query Builder',
        type: 'builder',
        connectionId: connId
    };
    setTabs([...tabs, newTab]);
    setActiveTabId(newTab.id);
  };

  const handleOpenLocks = (connId: string) => {
    const existing = tabs.find(t => t.type === 'locks' && t.connectionId === connId);
    if (existing) {
        setActiveTabId(existing.id);
        return;
    }
    const newTab: Tab = {
        id: Math.random().toString(36).substring(7),
        title: 'Lock Visualizer',
        type: 'locks',
        connectionId: connId
    };
    setTabs([...tabs, newTab]);
    setActiveTabId(newTab.id);
  };

  const handleOpenQuery = useCallback((connId: string, sql: string = 'SELECT * FROM ', parameters?: QueryParameter[]) => {
    const newTab: Tab = {
      id: Math.random().toString(36).substring(7),
      title: 'Query',
      type: 'query',
      connectionId: connId,
      content: sql,
      parameters
    };
    setTabs(prev => [...prev, newTab]);
    setActiveTabId(newTab.id);
  }, []);

  const handleOpenBrowser = async (connId: string) => {
    const existing = tabs.find(t => t.type === 'browser' && t.connectionId === connId);
    if (existing) {
        setActiveTabId(existing.id);
        return;
    }

    try {
        const conns = await api.getConnections();
        const conn = conns.find(c => c.id === connId);
        const newTab: Tab = {
            id: Math.random().toString(36).substring(7),
            title: conn?.name || 'Object Browser',
            type: 'browser',
            connectionId: connId
        };
        setTabs([...tabs, newTab]);
        setActiveTabId(newTab.id);
    } catch {
        toast.error("Error opening Object Browser");
    }
  };

  const handleOpenDiagram = (connId: string) => {
    const existing = tabs.find(t => t.type === 'diagram' && t.connectionId === connId);
    if (existing) {
        setActiveTabId(existing.id);
        return;
    }

    const conn = connections.find(c => c.id === connId);
    const newTab: Tab = {
        id: Math.random().toString(36).substring(7),
        title: `ER Diagram: ${conn?.name || 'Unknown'} `,
        type: 'diagram',
        connectionId: connId
    };
    setTabs([...tabs, newTab]);
    setActiveTabId(newTab.id);
  };

  const handleOpenSchema = (connId: string, tableName: string) => {
    const existing = tabs.find(t => t.type === 'schema' && t.connectionId === connId && t.content === tableName);
    if (existing) {
        setActiveTabId(existing.id);
        return;
    }

    const newTab: Tab = {
        id: Math.random().toString(36).substring(7),
        title: `Design: ${tableName}`,
        type: 'schema',
        connectionId: connId,
        content: tableName
    };
    setTabs([...tabs, newTab]);
    setActiveTabId(newTab.id);
  };

  const dbTypeOf = (connId: string) => connections.find(c => c.id === connId)?.type;

  /** Runs the query for a table tab's current page/sort; only the newest response is applied. */
  const loadTable = async (tabId: string, connId: string, table: string, view: TableQuery) => {
    const request = (tableRequests.current[tabId] ?? 0) + 1;
    tableRequests.current[tabId] = request;
    const dbType = dbTypeOf(connId);
    const apply = (patch: Partial<Tab>) => {
      if (tableRequests.current[tabId] !== request) return;
      setTabs(prev => prev.map(t => t.id === tabId ? { ...t, ...patch } : t));
    };
    try {
      const data = await api.runQuery(connId, isSqlDb(dbType) ? buildTableQuery(table, dbType, view) : table);
      apply({ data });
      if (isSqlDb(dbType) && !queryError(data)) {
        const count = await api.runQuery(connId, buildCountQuery(table, dbType));
        const total = Number(Object.values(count.rows?.[0] ?? {})[0]);
        if (Number.isFinite(total)) apply({ totalRows: total });
      }
    } catch (e) {
      apply({ data: { columns: [], rows: [], error: errorMessage(e) } });
    }
  };

  const viewOf = (tab: Tab): TableQuery => {
    const limit = clampPageSize(tab.pageSize);
    return { limit, offset: ((tab.page || 1) - 1) * limit, sortColumn: tab.sortColumn, sortDirection: tab.sortDirection };
  };

  const handleSelectTable = async (connId: string, tableName: string) => {
    const tabId = Math.random().toString(36).substring(7);
    const newTab: Tab = {
      id: tabId,
      title: tableName,
      type: 'table',
      connectionId: connId,
      content: tableName,
      data: { columns: [], rows: [], error: null },
      pageSize: clampPageSize(undefined),
      page: 1,
      totalRows: 0
    };

    setTabs(prev => [...prev, newTab]);
    setActiveTabId(tabId);
    await loadTable(tabId, connId, tableName, viewOf(newTab));
  };

  const updateTableView = async (tabId: string, patch: Partial<Tab>) => {
    const tab = tabs.find(t => t.id === tabId);
    if (!tab || tab.type !== 'table' || !isSqlDb(dbTypeOf(tab.connectionId))) return;
    const next = { ...tab, ...patch };
    setTabs(prev => prev.map(t => t.id === tabId ? { ...t, ...patch } : t));
    await loadTable(tabId, next.connectionId, next.content!, viewOf(next));
  };

  const handleSort = (tabId: string, column: string, direction: 'ASC' | 'DESC' | null) =>
    updateTableView(tabId, { sortColumn: column, sortDirection: direction, page: 1 });

  const handlePageSizeChange = (tabId: string, size: number) => {
    setTabs(prev => prev.map(t => t.id === tabId ? { ...t, pageSize: size, page: 1 } : t));
  };

  const handlePageChange = (tabId: string, page: number) => updateTableView(tabId, { page: Math.max(1, page) });

  const handleSqlChange = (tabId: string, sql: string) => {
    setTabs(prev => prev.map(t => t.id === tabId ? { ...t, content: sql } : t));
  };

  const closeTab = (id: string, e?: React.MouseEvent | { stopPropagation: () => void }) => {
    e?.stopPropagation();
    const newTabs = tabs.filter(t => t.id !== id);
    setTabs(newTabs);
    if (activeTabId === id && newTabs.length > 0) {
      setActiveTabId(newTabs[newTabs.length - 1].id);
    } else if (newTabs.length === 0) {
      setActiveTabId(null);
    }
  };

  /** A key-value entry (Redis) opened from a result grid. */
  const openKey = async (connId: string, key: string) => {
    const tabId = Math.random().toString(36).substring(7);
    const newTab: Tab = {
      id: tabId,
      title: key,
      type: 'table',
      connectionId: connId,
      content: key,
      data: { columns: [], rows: [], error: null }
    };
    setTabs(prev => [...prev, newTab]);
    setActiveTabId(tabId);
    const apply = (data: Tab['data']) => setTabs(prev => prev.map(t => t.id === tabId ? { ...t, data } : t));
    try {
      apply(await api.runQuery(connId, key));
    } catch (e) {
      apply({ columns: [], rows: [], error: errorMessage(e) });
    }
  };

  const closeTabsWhere = (predicate: (tab: Tab) => boolean) => setTabs(prev => prev.filter(t => !predicate(t)));

  return {
    tabs, activeTabId, setActiveTabId, activeTab: tabs.find(t => t.id === activeTabId),
    handleOpenBuilder, handleOpenLocks, handleOpenQuery, handleOpenBrowser, handleOpenDiagram,
    handleOpenSchema, handleSelectTable, openKey, loadTable, viewOf,
    handleSort, handlePageSizeChange, handlePageChange, handleSqlChange, closeTab, closeTabsWhere, dbTypeOf,
  };
}
