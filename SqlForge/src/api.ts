import axios from 'axios';
import type { QueryParameter } from './lib/queryParams';

const API_URL = 'http://localhost:8000';

export interface ConnectionConfig {
  id?: string;
  name: string;
  type: 'sqlite' | 'postgresql' | 'mysql' | 'mssql' | 'oracle' | 'redis' | 'mongodb';
  host?: string;
  port?: number;
  username?: string;
  password?: string;
  database: string;
  filepath?: string;
  environment?: 'development' | 'staging' | 'production' | null;
  read_only?: boolean;
  ssh?: SSHConfig | null;
  ssl?: SSLConfig | null;
}

export interface SSLConfig {
  enabled: boolean;
  mode: 'require' | 'verify-ca' | 'verify-full';
  ca_path?: string;
  cert_path?: string;
  key_path?: string;
}

export interface Favorite {
  id: string;
  type: 'query' | 'table' | 'connection';
  name: string;
  connection_id?: string | null;
  target: string;
  parameters?: QueryParameter[] | null;
}

export interface MultiQueryResult {
  connection_id: string;
  name: string;
  columns: string[];
  rows: Record<string, unknown>[];
  error: string | null;
  truncated?: boolean;
}

export interface ConnectionExport {
  version: number;
  connections: Omit<ConnectionConfig, 'password'>[];
}

export interface SSHConfig {
  enabled: boolean;
  host: string;
  port: number;
  username: string;
  password?: string;
  private_key_path?: string;
}

export interface ForeignKeyInfo {
  constrained_column: string;
  referred_table: string;
  referred_column: string;
}

export interface ColumnInfo {
  name: string;
  type: string;
  nullable: boolean;
  primary_key: boolean;
}

export interface TableSchema {
  name: string;
  columns: ColumnInfo[];
  foreign_keys: ForeignKeyInfo[];
  indexes: IndexInfo[];
}

export interface IndexInfo {
  name: string;
  columns: string[];
}

export interface ColumnDefinition {
  name: string;
  type: string;
  nullable: boolean;
  primary_key: boolean;
  default?: string;
}

export interface AlterTableRequest {
  connection_id: string;
  table_name: string;
  action: 'add_column' | 'drop_column' | 'rename_column' | 'alter_column';
  column_name?: string;
  new_column_name?: string;
  column_def?: ColumnDefinition;
}

export interface TaskConfig {
  connection_id?: string;
  source_connection_id?: string;
  target_connection_id?: string;
  sql?: string;
  steps?: unknown[];
  incremental?: boolean;
  native?: boolean;
  dry_run?: boolean;
  [key: string]: unknown;
}

export interface OperationResult {
  status?: string;
  success?: boolean;
  message?: string;
  error?: string | null;
  [key: string]: unknown;
}

export interface IndexRecommendation {
  table: string;
  column: string;
  reason: string;
  ddl: string;
}

export interface IndexAnalysis {
  explanation: string;
  recommendations?: IndexRecommendation[];
  error?: string;
}

export interface VirtualIndexResult {
  error?: string;
  baseline_cost: number;
  virtual_cost: number;
  improvement_pct: number;
}

export interface BenchmarkResult {
  error?: string;
  concurrency: number;
  duration_sec: number;
  total_requests: number;
  successful_requests: number;
  errors: number;
  throughput_rps: number;
  avg_latency_ms: number;
  min_latency_ms: number;
  max_latency_ms: number;
  p95_latency_ms: number;
  p99_latency_ms: number;
  latency_samples: number[];
}

export interface DbProcess {
  pid: string | number;
  user?: string;
  db?: string;
  state?: string;
  query?: string;
  duration?: string | number;
}

export interface HealthRisk {
  type: string;
  severity: string;
  description: string;
  impact: number;
}

export interface Workspace {
  id: string;
  name: string;
  timestamp: string;
}

export interface LockNode {
  id: string | number;
  pid?: string | number;
  label?: string;
  user?: string;
  query?: string;
  state?: string;
  duration?: string | number;
  type?: string;
}

export interface LockEdge {
  id: string;
  source: string | number;
  target: string | number;
  label?: string;
}

export interface WorkspaceContent {
  nodes?: import('reactflow').Node[];
  edges?: import('reactflow').Edge[];
  modelLevel?: 'conceptual' | 'logical' | 'physical';
}

export interface ScheduledTask {
  id?: string;
  name: string;
  task_type: 'backup' | 'sync' | 'query' | 'batch';
  schedule_config: {
    type: 'cron' | 'interval';
    expression?: string; // For cron, e.g., "0 2 * * 0"
    weeks?: number;
    days?: number;
    hours?: number;
    minutes?: number;
    seconds?: number;
  };
  task_config: TaskConfig;
  enabled: boolean;
  last_run?: string;
}

export interface TaskHistory {
  id: number;
  task_id: string;
  timestamp: string;
  status: 'success' | 'error';
  result: unknown;
  duration_ms: number;
}

export interface DailyTimeline {
  id: string;
  dateTime: string;
  content: string;
  noteIds: number[];
}

export interface SessionSummary {
  date: string;
  summary: string;
  timelines: DailyTimeline[];
}

export const api = {
  getConnections: () => axios.get<ConnectionConfig[]>(`${API_URL}/connections`).then(r => r.data),
  saveConnection: (config: ConnectionConfig) => axios.post<ConnectionConfig>(`${API_URL}/connections`, config).then(r => r.data),
  deleteConnection: (connId: string) => axios.delete(`${API_URL}/connections/${connId}`).then(r => r.data),
  deleteAllConnections: () => axios.delete(`${API_URL}/connections`).then(r => r.data),
  discoverConnections: () => axios.get<Partial<ConnectionConfig>[]>(`${API_URL}/connections/discover`).then(r => r.data),
  getAiModels: (apiKey: string) => axios.get<{name: string, display_name: string, description: string}[]>(`${API_URL}/ai/models`, { params: { api_key: apiKey } }).then(r => r.data),
  testConnection: (config: ConnectionConfig) => axios.post<{success: boolean, message: string}>(`${API_URL}/connections/test`, config).then(r => r.data),
  getConnectionsHealth: () => axios.get<Record<string, 'online' | 'offline'>>(`${API_URL}/connections/health`).then(r => r.data),
  getTables: (connId: string) => axios.get<{name: string, type: string}[]>(`${API_URL}/connections/${connId}/tables`).then(r => r.data),
  getSchemaDetails: (connId: string) => axios.get<TableSchema[]>(`${API_URL}/connections/${connId}/schema`).then(r => r.data),
  alterTable: (connId: string, request: AlterTableRequest) => axios.post<{success: boolean, message: string}>(`${API_URL}/connections/${connId}/schema/alter`, request).then(r => r.data),
  dropObject: (connId: string, name: string, type: string) => axios.post(`${API_URL}/connections/${connId}/drop`, { name, type }).then(r => r.data),
  importData: (connId: string, tableName: string, file: File, mode: 'append' | 'truncate', format: 'csv' | 'json' | 'excel' | 'xml' | 'txt' | 'dbf') => {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('mode', mode);
      formData.append('format', format);
      return axios.post<{success: boolean, message: string}>(`${API_URL}/connections/${connId}/import/${tableName}`, formData, {
          headers: { 'Content-Type': 'multipart/form-data' }
      }).then(r => r.data);
  },
  getExportUrl: (connId: string, tableName: string, format: 'csv' | 'json' | 'sql' | 'excel' | 'xml' | 'txt' | 'dbf', masked: boolean = false) => {
      // Return the direct URL for streaming
      return `${API_URL}/connections/${connId}/export/${tableName}?format=${format}&masked=${masked}`;
  },
  runQuery: (connId: string, sql: string, maxRows?: number, queryId?: string, timeoutSeconds?: number, params?: Record<string, unknown>) => axios.post<{columns: string[], rows: Record<string, unknown>[], error: string | null, truncated?: boolean, row_limit?: number}>(`${API_URL}/query`, { connection_id: connId, sql, max_rows: maxRows, query_id: queryId, timeout_seconds: timeoutSeconds, params }).then(r => r.data),
  cancelQuery: (queryId: string) => axios.post<{success: boolean}>(`${API_URL}/query/cancel`, { query_id: queryId }).then(r => r.data),
  translateQuery: (sql: string, targetType: string, sourceType?: string) => axios.post<{sql: string, error: string | null, source_dialect: string, target_dialect: string}>(`${API_URL}/query/translate`, { sql, target_type: targetType, source_type: sourceType }).then(r => r.data),
  runFederatedQuery: (sources: { alias: string, connection_id: string, sql: string }[], query: string, maxRows?: number) =>
    axios.post<{columns: string[], rows: Record<string, unknown>[], error: string | null, truncated: boolean, source_summaries: { alias: string, connection_id: string, rows: number }[]}>(
      `${API_URL}/query/federated`, { sources, query, max_rows: maxRows }
    ).then(r => r.data),
  runBatchQueries: (connId: string, operations: object[]) => axios.post<{results: {success: boolean, error: string | null}[]}>(`${API_URL}/query/batch`, { connection_id: connId, operations: operations }).then(r => r.data),
  getHistory: () => axios.get<{id: string, connection_id: string, sql: string, status: string, timestamp: string, duration_ms: number}[]>(`${API_URL}/history`).then(r => r.data),
  generateSQL: (connId: string, prompt: string, apiKey: string, model: string) => axios.post<{sql: string}>(`${API_URL}/ai/generate`, { connection_id: connId, prompt, api_key: apiKey, model }).then(r => r.data),
  getDailyBriefing: (apiKey?: string) => axios.get<SessionSummary>(`${API_URL}/ai/briefing`, { params: { api_key: apiKey } }).then(r => r.data),
  refactorSQL: (connId: string, sql: string, apiKey: string, model: string, task: string = 'refactor') => axios.post<{refactored_sql: string, explanation: string, changes: unknown[]}>(`${API_URL}/pro/refactorer/refactor`, { connection_id: connId, prompt: sql, api_key: apiKey, model, task }).then(r => r.data),
  hydrateTable: (connId: string, tableName: string, count: number, apiKey: string, model: string) => axios.post<{success: boolean, count: number}>(`${API_URL}/pro/generator/hydrate`, { connection_id: connId, table_name: tableName, count, api_key: apiKey, model }).then(r => r.data),
  analyzeQuery: (connId: string, sql: string, apiKey: string, model: string) => axios.post<IndexAnalysis>(`${API_URL}/pro/index-advisor/analyze`, { connection_id: connId, prompt: sql, api_key: apiKey, model }).then(r => r.data),
  testVirtualIndex: (connId: string, sql: string, indexDdl: string) => axios.post<VirtualIndexResult>(`${API_URL}/pro/what-if/analyze`, { connection_id: connId, sql, index_ddl: indexDdl }).then(r => r.data),
  getLocks: (connId: string) => axios.get<{nodes: LockNode[], edges: LockEdge[], error?: string}>(`${API_URL}/monitor/locks/${connId}`).then(r => r.data),
  getHealthAudit: (connId: string) => axios.get<{score: number, risks: HealthRisk[], summary: string}>(`${API_URL}/monitor/health/${connId}`).then(r => r.data),
  getMetrics: (connId: string) => axios.get<{tps: number | null, cpu: number | null, connections: number | null}>(`${API_URL}/monitor/metrics/${connId}`).then(r => r.data),
  getProcesses: (connId: string) => axios.get<DbProcess[]>(`${API_URL}/monitor/processes/${connId}`).then(r => r.data),
  killSession: (connId: string, pid: string) => axios.post<{success: boolean, message: string}>(`${API_URL}/monitor/kill`, { connection_id: connId, pid }).then(r => r.data),
  runBenchmark: (connId: string, sql: string, concurrency: number, duration: number) => axios.post<BenchmarkResult>(`${API_URL}/query/benchmark`, { connection_id: connId, sql, concurrency, duration }).then(r => r.data),
  explainQuery: (connId: string, sql: string, analyze: boolean = false) => axios.post<{plan: unknown, dialect: string, error: string | null}>(`${API_URL}/query/explain`, { connection_id: connId, sql, analyze }).then(r => r.data),
  diffSchemas: (sourceId: string, targetId: string, mode: string = 'structure') => axios.post<{sql: string}>(`${API_URL}/pro/sync/diff`, { source_connection_id: sourceId, target_connection_id: targetId, mode }).then(r => r.data),
  visualDiff: (connId: string, schema: object[]) => axios.post<{sql_text: string, statements: string[]}>(`${API_URL}/pro/sync/visual-diff`, { connection_id: connId, schema }).then(r => r.data),
  executeSync: (sourceId: string, targetId: string, mode: string = 'structure', dryRun: boolean = true) => axios.post<{status: string, message: string, sql?: string}>(`${API_URL}/pro/sync/execute`, { source_connection_id: sourceId, target_connection_id: targetId, mode, dry_run: dryRun }).then(r => r.data),
  
  // Automation
  getScheduledTasks: () => axios.get<ScheduledTask[]>(`${API_URL}/automation/tasks`).then(r => r.data),
  saveScheduledTask: (task: ScheduledTask) => axios.post<ScheduledTask>(`${API_URL}/automation/tasks`, task).then(r => r.data),
  deleteScheduledTask: (taskId: string) => axios.delete(`${API_URL}/automation/tasks/${taskId}`).then(r => r.data),
  runTaskManually: (taskId: string) => axios.post<{status: string}>(`${API_URL}/automation/tasks/${taskId}/run`).then(r => r.data),
  getTaskHistory: (taskId?: string) => axios.get<TaskHistory[]>(`${API_URL}/automation/history`, { params: { task_id: taskId } }).then(r => r.data),
  
  // Workspaces
  listWorkspaces: (connId: string) => axios.get<Workspace[]>(`${API_URL}/workspaces/${connId}`).then(r => r.data),
  loadWorkspace: (workspaceId: string) => axios.get<Workspace & { content: WorkspaceContent }>(`${API_URL}/workspaces/load/${workspaceId}`).then(r => r.data),
  saveWorkspace: (connId: string, name: string, content: object, id?: string) => axios.post<{id: string}>(`${API_URL}/workspaces/save`, { connection_id: connId, name, content, id }).then(r => r.data),
  deleteWorkspace: (workspaceId: string) => axios.delete(`${API_URL}/workspaces/${workspaceId}`).then(r => r.data),

  // Favorites
  getFavorites: () => axios.get<Favorite[]>(`${API_URL}/favorites`).then(r => r.data),
  addFavorite: (type: 'query' | 'table' | 'connection', name: string, connectionId: string, target: string, parameters?: QueryParameter[]) => axios.post<{id: string}>(`${API_URL}/favorites`, { type, name, connection_id: connectionId, target, parameters }).then(r => r.data),
  removeFavorite: (favId: string) => axios.delete(`${API_URL}/favorites/${favId}`).then(r => r.data),

  runMultiQuery: (connectionIds: string[], sql: string, maxRows?: number) =>
    axios.post<{results: MultiQueryResult[]}>(`${API_URL}/query/multi`, { connection_ids: connectionIds, sql, max_rows: maxRows }).then(r => r.data),
  exportConnections: () => axios.get<ConnectionExport>(`${API_URL}/connections/export`).then(r => r.data),
  importConnections: (payload: ConnectionExport) => axios.post<{imported: number}>(`${API_URL}/connections/import`, payload).then(r => r.data),

  // Backup & Restore
  runBackup: (connId: string, incremental: boolean = false, native: boolean = true) => axios.post<OperationResult>(`${API_URL}/pro/backup`, { connection_id: connId, incremental, native }).then(r => r.data),
  runRestore: (connId: string, backupPath: string) => axios.post<OperationResult>(`${API_URL}/pro/restore`, { connection_id: connId, backup_path: backupPath }).then(r => r.data),
  executeScript: (connId: string, filePath: string) => axios.post<OperationResult>(`${API_URL}/pro/execute-script`, { connection_id: connId, file_path: filePath }).then(r => r.data),
};