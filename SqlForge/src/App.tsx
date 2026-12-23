import React, { useState, useEffect } from 'react';
import { Sidebar } from './components/Sidebar';
import { QueryTab, type QueryTabHandle } from './components/QueryTab';
import { ObjectBrowserTab } from './components/ObjectBrowserTab';
import { ResultsTable, type ResultsTableHandle } from './components/ResultsTable';
import { ERDiagramTab } from './components/ERDiagramTab';
import { SchemaEditor } from './components/SchemaEditor';
import { QueryBuilder } from './components/QueryBuilder';
import { LockVisualizer } from './components/LockVisualizer';
import { ConnectionModal } from './components/ConnectionModal';
import { Logo } from './components/ui/Logo';
import { MenuBar } from './components/MenuBar';
import { CommandPalette } from './components/CommandPalette';
import SettingsDialog from './components/SettingsDialog';
import HelpDialog from './components/HelpDialog';
import SyncWizard from './components/SyncWizard';
import FederatedQueryDialog from './components/FederatedQueryDialog';
import BackupWizard from './components/BackupWizard';
import ExportWizard from './components/ExportWizard';
import ImportWizard from './components/ImportWizard';
import HydrateWizard from './components/HydrateWizard';
import DataDictionary from './components/DataDictionary';
import MonitorDashboard from './components/MonitorDashboard';
import { AutomationDashboard } from './components/AutomationDashboard';
import { BriefingDialog } from './components/BriefingDialog';
import { ConfirmDialog } from './components/ui/ConfirmDialog';
import { api, type ConnectionConfig } from './api';
import { useTheme } from './lib/ThemeContext';
import { Toaster, toast } from 'sonner';
import { X, Database, Plus } from 'lucide-react';
import { MultiQueryDialog } from './components/MultiQueryDialog';
import { buildCountQuery, buildTableQuery, clampPageSize, isSqlDb, type TableQuery } from './lib/sqlDialect';
import { errorMessage } from './lib/errors';
import { queryError } from './lib/queryResult';
import type { QueryParameter } from './lib/queryParams';
import { useTaskFailureAlerts } from './lib/useTaskFailureAlerts';
import { cn } from '@/lib/utils';

interface Tab {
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

function App() {
  const { theme, setTheme } = useTheme();
  const activeQueryTabRef = React.useRef<QueryTabHandle>(null);
  const activeTableTabRef = React.useRef<ResultsTableHandle>(null);
  const [tabs, setTabs] = useState<Tab[]>([]);
  const [activeTabId, setActiveTabId] = useState<string | null>(null);
  const [connections, setConnections] = useState<ConnectionConfig[]>([]);
  const [loadingConnections, setLoadingConnections] = useState(false);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [isCommandPaletteOpen, setIsCommandPaletteOpen] = useState(false);
  const [isHelpOpen, setIsHelpOpen] = useState(false);
  const [isSyncOpen, setIsSyncOpen] = useState(false);
  const [isFederatedQueryOpen, setIsFederatedQueryOpen] = useState(false);
  const [syncMode, setSyncMode] = useState<'structure' | 'data' | 'transfer'>('structure');
  const [isBackupOpen, setIsBackupOpen] = useState(false);
  const [backupMode, setBackupMode] = useState<'backup' | 'restore' | 'execute'>('backup');
  const [isDictionaryOpen, setIsDictionaryOpen] = useState(false);
  const [isExportOpen, setIsExportOpen] = useState(false);
  const [exportTarget, setExportTarget] = useState<{connId: string, tableName: string} | null>(null);
  const [isImportOpen, setIsImportOpen] = useState(false);
  const [importTarget, setImportTarget] = useState<{connId: string, tableName: string} | null>(null);
  const [isHydrateOpen, setIsHydrateOpen] = useState(false);
  const [hydrateTarget, setHydrateTarget] = useState<{connId: string, tableName: string} | null>(null);
  const [isMonitorOpen, setIsMonitorOpen] = useState(false);
  const [isAutomationOpen, setIsAutomationOpen] = useState(false);
  const [isBriefingOpen, setIsBriefingOpen] = useState(false);
  const [isSidebarVisible, setIsSidebarVisible] = useState(true);
  const [isFocusMode, setIsFocusMode] = useState(false);
  const [helpTab, setHelpTab] = useState('shortcuts');
  const [selectedConnectionId, setSelectedConnectionId] = useState<string | null>(null);
  const [polledStatuses, setHealthStatuses] = useState<Record<string, 'online' | 'offline'>>({});
  // A manual disconnect must survive the next health poll until the user reconnects.
  const [disconnected, setDisconnected] = useState<Set<string>>(new Set());
  const healthStatuses = React.useMemo(() => {
    const statuses = { ...polledStatuses };
    disconnected.forEach(id => { statuses[id] = 'offline'; });
    return statuses;
  }, [polledStatuses, disconnected]);
  // Latest table request per tab: older responses are dropped.
  const tableRequests = React.useRef<Record<string, number>>({});
  const [isMultiQueryOpen, setIsMultiQueryOpen] = useState(false);
  useTaskFailureAlerts();
  const [editingConnection, setEditingConnection] = useState<ConnectionConfig | null>(null);
  const [refreshTrigger, setRefreshTrigger] = useState(0);
  const [isConfirmDeleteOpen, setIsConfirmDeleteOpen] = useState(false);
  const [connectionToDelete, setConnectionToDelete] = useState<string | null>(null);
  const [isConfirmDeleteAllOpen, setIsConfirmDeleteAllOpen] = useState(false);
  const [isConfirmDropOpen, setIsConfirmDropOpen] = useState(false);
  const [objectToDrop, setObjectToDrop] = useState<{connId: string, name: string, type: string} | null>(null);

  const checkHealth = async () => {
    try {
        const health = await api.getConnectionsHealth();
        setHealthStatuses(health);
    } catch (e) {
        console.error("Health check failed", e);
    }
  };


  useEffect(() => {
    setLoadingConnections(true);
    api.getConnections().then(conns => {
        setConnections(conns);
        setLoadingConnections(false);
    });
    checkHealth();
  }, [refreshTrigger]);

  useEffect(() => {
    const interval = setInterval(checkHealth, 30000); // Check every 30s
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Ignore if typing in an input or textarea
      const target = e.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) {
          return;
      }

      // Command Palette (⌘K)
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault();
        setIsCommandPaletteOpen(prev => !prev);
      }
      
      // New Query (⌘Q)
      if ((e.metaKey || e.ctrlKey) && e.key === 'q') {
          e.preventDefault();
          if (selectedConnectionId) {
              handleOpenQuery(selectedConnectionId);
          } else if (connections.length > 0) {
              handleOpenQuery(connections[0].id!);
          }
      }

      // New Connection (⌘N)
      if ((e.metaKey || e.ctrlKey) && e.key === 'n') {
          e.preventDefault();
          setIsModalOpen(true);
      }

      // Settings (⌘,)
      if ((e.metaKey || e.ctrlKey) && e.key === ',') {
          e.preventDefault();
          setIsSettingsOpen(true);
      }

      // Undo (⌘Z)
      if ((e.metaKey || e.ctrlKey) && e.key === 'z' && !e.shiftKey) {
          if (activeTabId && tabs.find(t => t.id === activeTabId)?.type === 'query') {
              activeQueryTabRef.current?.undo();
          }
      }

      // Redo (⌘Y or ⌘⇧Z)
      if ((e.metaKey || e.ctrlKey) && (e.key === 'y' || (e.key === 'z' && e.shiftKey))) {
          if (activeTabId && tabs.find(t => t.id === activeTabId)?.type === 'query') {
              activeQueryTabRef.current?.redo();
          }
      }

      if (e.key === 'F11') {
          e.preventDefault();
          if (!document.fullscreenElement) {
              document.documentElement.requestFullscreen();
          } else if (document.exitFullscreen) {
              document.exitFullscreen();
          }
      }
      if (e.key === 'F8') {
          e.preventDefault();
          setIsSidebarVisible(prev => !prev);
      }
      if (e.key === 'F12') {
          e.preventDefault();
          setIsFocusMode(prev => {
              const next = !prev;
              if (next) setIsSidebarVisible(false);
              else setIsSidebarVisible(true);
              return next;
          });
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [selectedConnectionId, connections, activeTabId, tabs]);

  // Editor shortcuts run in the capture phase and ignore the input guard above,
  // because Monaco types into a textarea and swallows the keys it handles.
  useEffect(() => {
    const handleEditorKeys = (e: KeyboardEvent) => {
      const type = tabs.find(t => t.id === activeTabId)?.type;
      const mod = e.metaKey || e.ctrlKey;
      const key = e.key.toLowerCase();
      let run: (() => void) | undefined;
      if (type === 'query') {
          const editor = activeQueryTabRef.current;
          if (e.key === 'F5' || (mod && e.key === 'Enter')) run = () => editor?.executeQuery();
          else if (mod && !e.shiftKey && key === 's') run = () => editor?.saveQuery();
          else if (mod && e.shiftKey && key === 'f') run = () => editor?.formatSql();
          else if (e.key === 'F9') run = () => editor?.focus();
          else if (e.key === 'F10') run = () => editor?.focusResults();
      } else if (type === 'table' && e.key === 'F10') {
          run = () => activeTableTabRef.current?.focus();
      }
      if (run) {
          e.preventDefault();
          e.stopPropagation();
          run();
      }
    };
    window.addEventListener('keydown', handleEditorKeys, true);
    return () => window.removeEventListener('keydown', handleEditorKeys, true);
  }, [activeTabId, tabs]);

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

  const handleOpenQuery = (connId: string, sql: string = 'SELECT * FROM ', parameters?: QueryParameter[]) => {
    const newTab: Tab = {
      id: Math.random().toString(36).substring(7),
      title: 'Query',
      type: 'query',
      connectionId: connId,
      content: sql,
      parameters
    };
    setTabs([...tabs, newTab]);
    setActiveTabId(newTab.id);
  };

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

  const activeTab = tabs.find(t => t.id === activeTabId);
  const effectiveConnectionId = activeTab?.connectionId || selectedConnectionId;
  const isConnected = effectiveConnectionId ? healthStatuses[effectiveConnectionId] === 'online' : false;

  const handleDeleteConfirm = async () => {
      if (!connectionToDelete) return;
      try {
          await api.deleteConnection(connectionToDelete);
          setRefreshTrigger(prev => prev + 1);
          setTabs(tabs.filter(t => t.connectionId !== connectionToDelete));
          if (selectedConnectionId === connectionToDelete) setSelectedConnectionId(null);
          toast.success("Connection deleted successfully");
      } catch {
          toast.error("Error deleting connection");
      } finally {
          setConnectionToDelete(null);
      }
  };

  const handleDeleteAllConfirm = async () => {
      try {
          await api.deleteAllConnections();
          setRefreshTrigger(prev => prev + 1);
          setTabs([]);
          setSelectedConnectionId(null);
          toast.success("All connections removed");
      } catch {
          toast.error("Error removing all connections");
      } finally {
          setIsConfirmDeleteAllOpen(false);
      }
  };

  const handleDropConfirm = async () => {
      if (!objectToDrop) return;
      try {
          await api.dropObject(objectToDrop.connId, objectToDrop.name, objectToDrop.type);
          toast.success(`${objectToDrop.type} dropped successfully`);
          setRefreshTrigger(prev => prev + 1);
          // Close any tabs related to this table
          setTabs(tabs.filter(t => !(t.connectionId === objectToDrop.connId && t.content === objectToDrop.name)));
      } catch (e) {
          toast.error(`Error dropping ${objectToDrop.type}: ${errorMessage(e)}`);
      } finally {
          setObjectToDrop(null);
      }
  };

  const disconnect = (connId: string) => {
    setDisconnected(prev => new Set(prev).add(connId));
    toast.info("Disconnected");
  };

  const markConnected = (connId: string) => setDisconnected(prev => {
    const next = new Set(prev);
    next.delete(connId);
    return next;
  });

  const connect = async (connId: string, verb: 'Connected' | 'Reconnected' = 'Connected') => {
    const conn = connections.find(c => c.id === connId);
    if (!conn) return;
    try {
      const res = await api.testConnection(conn);
      if (res.success) {
        markConnected(connId);
        toast.success(`${verb} to ${conn.name}`);
        setRefreshTrigger(prev => prev + 1);
      } else {
        toast.error(`Failed to connect to ${conn.name}: ${res.message}`);
      }
    } catch (e) {
      toast.error(`Error connecting: ${errorMessage(e)}`);
    }
  };

  const handleAction = async (action: string) => {
      if (action === 'new_query' && effectiveConnectionId) {
          handleOpenQuery(effectiveConnectionId);
      }
      if (action === 'new_connection') {
          setEditingConnection(null);
          setIsModalOpen(true);
      }
      if (action === 'open_settings') setIsSettingsOpen(true);
      if (action === 'open_docs') { setHelpTab('docs'); setIsHelpOpen(true); }
      if (action === 'open_shortcuts') { setHelpTab('shortcuts'); setIsHelpOpen(true); }
      if (action === 'open_about') { setHelpTab('about'); setIsHelpOpen(true); }
      
      if (action === 'test_connection' && (selectedConnectionId || activeTab?.connectionId)) {
          const connId = activeTab?.connectionId || selectedConnectionId;
          try {
              const conns = await api.getConnections();
              const conn = conns.find(c => c.id === connId);
              if (conn) {
                  const res = await api.testConnection(conn);
                  toast.info(`${conn.name}: ${res.message}`);
              }
          } catch {
              toast.error("Error testing connection");
          }
      }
      if ((action === 'edit_connection' || action === 'connection_properties') && (selectedConnectionId || activeTab?.connectionId)) {
          const connId = activeTab?.connectionId || selectedConnectionId;
          try {
              const conns = await api.getConnections();
              const conn = conns.find(c => c.id === connId);
              if (conn) {
                  setEditingConnection(conn);
                  setIsModalOpen(true);
              }
          } catch {
              toast.error("Error loading connection data");
          }
      }
      if (action === 'duplicate_connection' && (selectedConnectionId || activeTab?.connectionId)) {
          const connId = activeTab?.connectionId || selectedConnectionId;
          try {
              const conns = await api.getConnections();
              const conn = conns.find(c => c.id === connId);
              if (conn) {
                  const cloned = { ...conn, id: undefined, name: `${conn.name} (Copy)` };
                  setEditingConnection(cloned);
                  setIsModalOpen(true);
              }
          } catch {
              toast.error("Error duplicating connection");
          }
      }
      if (action === 'delete_connection' && (selectedConnectionId || activeTab?.connectionId)) {
          const connId = activeTab?.connectionId || selectedConnectionId;
          setConnectionToDelete(connId || null);
          setIsConfirmDeleteOpen(true);
      }
      if (action === 'delete_all_connections') {
          setIsConfirmDeleteAllOpen(true);
      }
      if (['refresh_metadata'].includes(action) && (selectedConnectionId || activeTab?.connectionId)) {
          setRefreshTrigger(prev => prev + 1);
      }

      if (action === 'connect' && effectiveConnectionId) await connect(effectiveConnectionId);
      if (action === 'reconnect' && effectiveConnectionId) await connect(effectiveConnectionId, 'Reconnected');

      if (action === 'disconnect' && effectiveConnectionId) disconnect(effectiveConnectionId);

      if (action === 'toggle_sidebar') setIsSidebarVisible(prev => !prev);
      if (action === 'toggle_focus') {
          setIsFocusMode(prev => {
              const next = !prev;
              if (next) setIsSidebarVisible(false);
              else setIsSidebarVisible(true);
              return next;
          });
      }
      if (action === 'open_browser' && (selectedConnectionId || activeTab?.connectionId)) {
          handleOpenBrowser(activeTab?.connectionId || selectedConnectionId!);
      }
      if (action === 'toggle_theme') setTheme(theme === 'dark' ? 'light' : 'dark');
      if (action === 'toggle_fullscreen') {
          if (!document.fullscreenElement) {
              document.documentElement.requestFullscreen();
          } else if (document.exitFullscreen) {
              document.exitFullscreen();
          }
      }

      if (action === 'format_sql' && activeTab?.type === 'query') activeQueryTabRef.current?.formatSql();
      if (action === 'save_query' && activeTab?.type === 'query') activeQueryTabRef.current?.saveQuery();
      if (action === 'undo' && activeTab?.type === 'query') activeQueryTabRef.current?.undo();
      if (action === 'redo' && activeTab?.type === 'query') activeQueryTabRef.current?.redo();
      if (action === 'focus_editor' && activeTab?.type === 'query') activeQueryTabRef.current?.focus();
      if (action === 'focus_results') {
          if (activeTab?.type === 'query') activeQueryTabRef.current?.focusResults();
          else if (activeTab?.type === 'table') activeTableTabRef.current?.focus();
      }

      if (action === 'ai_copilot') {
          if (activeTab) {
              activeQueryTabRef.current?.toggleAi(true);
          } else {
              setIsSettingsOpen(true);
          }
      }

      if (action === 'data_transfer') { setSyncMode('transfer'); setIsSyncOpen(true); }
      if (action === 'data_sync') { setSyncMode('data'); setIsSyncOpen(true); }
      if (action === 'struct_sync') { setSyncMode('structure'); setIsSyncOpen(true); }
      if (action === 'federated_query') setIsFederatedQueryOpen(true);
      if (action === 'multi_query') setIsMultiQueryOpen(true);

      if (action === 'backup') { setBackupMode('backup'); setIsBackupOpen(true); }
      if (action === 'restore') { setBackupMode('restore'); setIsBackupOpen(true); }
      if (action === 'run_script') { setBackupMode('execute'); setIsBackupOpen(true); }
      if (action === 'open_dictionary') setIsDictionaryOpen(true);
      if (action === 'monitor') setIsMonitorOpen(true);
      if (action === 'automation') setIsAutomationOpen(true);
      if (action === 'open_briefing') setIsBriefingOpen(true);
      if (action === 'refresh') setRefreshTrigger(prev => prev + 1);
  };

  return (
    <div className="flex flex-col h-screen w-screen bg-background text-foreground overflow-hidden font-sans">
      {!isFocusMode && (
          <MenuBar 
            hasActiveTab={!!activeTabId}
            activeTabType={activeTab?.type}
            hasSelectedConnection={!!effectiveConnectionId}
            hasConnections={connections.length > 0}
            isConnected={isConnected}
            onAction={handleAction}
        />
      )}
      <div className="flex-1 flex overflow-hidden">
        {!isFocusMode && isSidebarVisible && (
          <Sidebar 
            key={refreshTrigger}
            connections={connections}
            healthStatuses={healthStatuses}
            loading={loadingConnections}
            selectedConnectionId={selectedConnectionId}
            onSelectTable={handleSelectTable} 
            onOpenQuery={handleOpenQuery}
            onOpenBrowser={handleOpenBrowser}
            onOpenDiagram={handleOpenDiagram}
            onOpenSchema={handleOpenSchema}
            onOpenBuilder={handleOpenBuilder}
            onOpenLocks={handleOpenLocks}
            onNewConnection={() => setIsModalOpen(true)}
            onEditConnection={(conn) => { setEditingConnection(conn); setIsModalOpen(true); }}
            onDeleteConnection={(id) => { setConnectionToDelete(id); setIsConfirmDeleteOpen(true); }}
            onConnect={(id) => connect(id)}
            onDisconnect={disconnect}
            onExportTable={(connId, tableName) => { setExportTarget({connId, tableName}); setIsExportOpen(true); }}
            onImportTable={(connId, tableName) => { setImportTarget({connId, tableName}); setIsImportOpen(true); }}
            onHydrateTable={(connId, tableName) => { setHydrateTarget({connId, tableName}); setIsHydrateOpen(true); }}
            onDropObject={(connId, name, type) => { setObjectToDrop({connId, name, type}); setIsConfirmDropOpen(true); }}
            onOpenSettings={() => setIsSettingsOpen(true)}
            onSelectConnection={setSelectedConnectionId}
            onRefresh={() => setRefreshTrigger(prev => prev + 1)}
          />
        )}
        
        <div className="flex-1 flex flex-col min-w-0 bg-background">
          <div className="flex items-center bg-muted/30 border-b border-border h-10 px-1 overflow-x-auto no-scrollbar gap-1">
            {tabs.map(tab => (
              <div 
                key={tab.id}
                onClick={() => setActiveTabId(tab.id)}
                className={cn(
                  "flex items-center gap-2 px-3 py-1 text-xs rounded-sm cursor-pointer min-w-[100px] max-w-[180px] transition-all group border border-transparent",
                  activeTabId === tab.id 
                    ? "bg-background text-foreground shadow-sm border-border" 
                    : "text-muted-foreground hover:bg-muted/50"
                )}
              >
                <Database size={12} className={cn(activeTabId === tab.id ? "text-primary" : "text-muted-foreground")} />
                <span className="truncate flex-1 font-medium">{tab.title}</span>
                <button 
                  onClick={(e) => closeTab(tab.id, e)} 
                  className="opacity-0 group-hover:opacity-100 hover:bg-muted p-0.5 rounded transition-all"
                >
                  <X size={10}/>
                </button>
              </div>
            ))}
            {tabs.length > 0 && (
                <button className="h-6 w-6 ml-1 text-muted-foreground hover:bg-muted rounded flex items-center justify-center" onClick={() => {
                    if (activeTab) handleOpenQuery(activeTab.connectionId);
                }}>
                    <Plus size={14} />
                </button>
            )}
          </div>

          <div className="flex-1 overflow-hidden relative">
            {activeTab ? (
              <>
                {activeTab.type === 'query' && (
                  <QueryTab
                    key={activeTab.id}
                    ref={activeQueryTabRef}
                    connectionId={activeTab.connectionId}
                    dbType={connections.find(c => c.id === activeTab.connectionId)?.type}
                    initialSql={activeTab.content}
                    initialParameters={activeTab.parameters}
                    onSqlChange={(sql) => handleSqlChange(activeTab.id, sql)}
                  />
                )}
                {activeTab.type === 'table' && (
                  <ResultsTable 
                    ref={activeTableTabRef}
                    key={activeTab.id}
                    data={activeTab.data || {columns: [], rows: [], error: null}} 
                    connectionId={activeTab.connectionId}
                    dbType={connections.find(c => c.id === activeTab.connectionId)?.type}
                    tableName={isSqlDb(dbTypeOf(activeTab.connectionId)) ? activeTab.content : undefined}
                    sortColumn={activeTab.sortColumn}
                    sortDirection={activeTab.sortDirection}
                    pageSize={activeTab.pageSize}
                    page={activeTab.page}
                    totalRows={activeTab.totalRows}
                    onSort={(col, dir) => handleSort(activeTab.id, col, dir)}
                    onPageSizeChange={(size) => handlePageSizeChange(activeTab.id, size)}
                    onPageChange={(page) => handlePageChange(activeTab.id, page)}
                    onRefresh={() => loadTable(activeTab.id, activeTab.connectionId, activeTab.content!, viewOf(activeTab))}
                    onSelectKey={async (key) => {
                        const tabId = Math.random().toString(36).substring(7);
                        const newTab: Tab = {
                          id: tabId,
                          title: key,
                          type: 'table',
                          connectionId: activeTab.connectionId,
                          content: key,
                          data: { columns: [], rows: [], error: null }
                        };
                        setTabs(prev => [...prev, newTab]);
                        setActiveTabId(tabId);
                        try {
                            const res = await api.runQuery(activeTab.connectionId, key);
                            setTabs(prev => prev.map(t => t.id === tabId ? { ...t, data: res } : t));
                        } catch (e) {
                            setTabs(prev => prev.map(t => t.id === tabId ? { ...t, data: { columns: [], rows: [], error: errorMessage(e) } } : t));
                        }
                    }}
                  />
                )}
                {activeTab.type === 'browser' && (
                  <ObjectBrowserTab 
                    key={activeTab.id}
                    connectionId={activeTab.connectionId}
                    onOpenTable={(tableName) => handleSelectTable(activeTab.connectionId, tableName)}
                    onOpenQuery={() => handleOpenQuery(activeTab.connectionId)}
                  />
                )}
                {activeTab.type === 'diagram' && (
                  <ERDiagramTab 
                    key={activeTab.id} 
                    connectionId={activeTab.connectionId} 
                  />
                )}
                {activeTab.type === 'schema' && (
                  <SchemaEditor 
                    key={activeTab.id}
                    connectionId={activeTab.connectionId}
                    tableName={activeTab.content || ''}
                  />
                )}
                {activeTab.type === 'builder' && (
                  <QueryBuilder
                    key={activeTab.id}
                    connectionId={activeTab.connectionId}
                    dbType={dbTypeOf(activeTab.connectionId)}
                    onRunQuery={(sql) => handleOpenQuery(activeTab.connectionId, sql)}
                  />
                )}
                {activeTab.type === 'locks' && (
                  <LockVisualizer
                    key={activeTab.id}
                    connectionId={activeTab.connectionId}
                  />
                )}
              </>
            ) : (
              <div className="flex flex-col items-center justify-center h-full text-muted-foreground animate-in fade-in duration-500">
                <Logo size={120} className="mb-8" />
                <p className="text-sm font-medium opacity-60">Select a connection or create a new one to get started.</p>
                <div className="mt-10 flex gap-3">
                    <button 
                        className="px-6 py-2.5 bg-primary text-primary-foreground font-bold rounded-lg shadow-lg shadow-primary/20 hover:brightness-110 transition-all flex items-center gap-2" 
                        onClick={() => setIsModalOpen(true)}
                    >
                        <Plus size={18} /> New Connection
                    </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      <ConnectionModal 
        isOpen={isModalOpen} 
        onClose={() => setIsModalOpen(false)} 
        onSave={() => setRefreshTrigger(prev => prev + 1)}
        editingConnection={editingConnection}
      />

      <SettingsDialog 
        open={isSettingsOpen} 
        onOpenChange={setIsSettingsOpen} 
        onConnectionsImported={() => setRefreshTrigger(prev => prev + 1)}
      />

      <CommandPalette 
        open={isCommandPaletteOpen} 
        onOpenChange={setIsCommandPaletteOpen}
        onAction={handleAction}
      />

      <HelpDialog 
        open={isHelpOpen} 
        onOpenChange={setIsHelpOpen} 
        initialTab={helpTab}
      />

      <SyncWizard
        open={isSyncOpen}
        onOpenChange={setIsSyncOpen}
        mode={syncMode}
      />

      <FederatedQueryDialog
        open={isFederatedQueryOpen}
        onOpenChange={setIsFederatedQueryOpen}
      />

      <MultiQueryDialog
        open={isMultiQueryOpen}
        onOpenChange={setIsMultiQueryOpen}
        connections={connections}
      />

      <BackupWizard 
        open={isBackupOpen} 
        onOpenChange={setIsBackupOpen} 
        mode={backupMode}
      />

      <DataDictionary
        open={isDictionaryOpen}
        onOpenChange={setIsDictionaryOpen}
        connectionId={effectiveConnectionId}
      />

      <ExportWizard 
        open={isExportOpen}
        onOpenChange={setIsExportOpen}
        connectionId={exportTarget?.connId || null}
        tableName={exportTarget?.tableName || null}
      />

      <ImportWizard 
        open={isImportOpen}
        onOpenChange={setIsImportOpen}
        connectionId={importTarget?.connId || null}
        tableName={importTarget?.tableName || null}
      />

      <HydrateWizard 
        open={isHydrateOpen}
        onOpenChange={setIsHydrateOpen}
        connectionId={hydrateTarget?.connId || null}
        tableName={hydrateTarget?.tableName || null}
      />

      <MonitorDashboard 
        open={isMonitorOpen} 
        onOpenChange={setIsMonitorOpen} 
      />

      <AutomationDashboard 
        open={isAutomationOpen} 
        onOpenChange={setIsAutomationOpen} 
      />

      <BriefingDialog 
        open={isBriefingOpen} 
        onOpenChange={setIsBriefingOpen} 
      />

      <ConfirmDialog 
        open={isConfirmDeleteOpen}
        onOpenChange={setIsConfirmDeleteOpen}
        title="Delete Connection"
        description="Are you sure you want to delete this connection? This action cannot be undone."
        confirmText="Delete"
        variant="destructive"
        onConfirm={handleDeleteConfirm}
      />

      <ConfirmDialog 
        open={isConfirmDeleteAllOpen}
        onOpenChange={setIsConfirmDeleteAllOpen}
        title="Remove All Connections"
        description="Are you sure you want to remove ALL saved connections? This will clear your explorer list. This action cannot be undone."
        confirmText="Remove All"
        variant="destructive"
        onConfirm={handleDeleteAllConfirm}
      />

      <ConfirmDialog 
        open={isConfirmDropOpen}
        onOpenChange={setIsConfirmDropOpen}
        title={`Drop ${objectToDrop?.type}`}
        description={`Are you sure you want to drop the ${objectToDrop?.type} '${objectToDrop?.name}'? This action is permanent and will delete all data.`}
        confirmText="Drop Object"
        variant="destructive"
        onConfirm={handleDropConfirm}
      />

      <Toaster theme={theme as 'light' | 'dark'} richColors />
    </div>
  );
}

export default App;