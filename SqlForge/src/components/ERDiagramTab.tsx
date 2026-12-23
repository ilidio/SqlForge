import { errorMessage } from '@/lib/errors';
import { useCallback, useEffect, useState, useRef } from 'react';
import ReactFlow, {
  Background,
  Controls,
  type Edge,
  type Node,
  Position,
  useNodesState,
  useEdgesState,
  MarkerType,
  Handle,
  type NodeProps,
  addEdge,
  type Connection,
} from 'reactflow';
import 'reactflow/dist/style.css';
import dagre from 'dagre';
import { api, type TableSchema, type ColumnInfo, type Workspace } from '../api';
import { queryError } from '@/lib/queryResult';
import { cn } from '../lib/utils';
import { Loader2, RefreshCw, Plus, Save, Edit2, Trash2, X, Settings2, Download, FileText, FolderOpen, ChevronRight } from 'lucide-react';
import { Button } from './ui/button';
import { toast } from 'sonner';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from './ui/dialog';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { ConfirmDialog } from './ui/ConfirmDialog';
import { Tabs, TabsList, TabsTrigger } from './ui/tabs';
import { Popover, PopoverContent, PopoverTrigger } from './ui/popover';

type ModelLevel = 'conceptual' | 'logical' | 'physical';
type EntityType = 'none' | 'fact' | 'dimension' | 'hub' | 'satellite' | 'link';

const entityTypeStyles: Record<EntityType, string> = {
  none: 'bg-blue-500',
  fact: 'bg-rose-500 ring-2 ring-rose-500/30',
  dimension: 'bg-emerald-500 ring-2 ring-emerald-500/30',
  hub: 'bg-blue-600 border-2 border-blue-400',
  satellite: 'bg-purple-500 italic',
  link: 'bg-slate-700 font-bold',
};

// --- Custom Node ---
const TableNode = ({ data }: NodeProps) => {
  const isEditMode = data.editMode;
  const level: ModelLevel = data.level || 'physical';
  const entityType: EntityType = data.entityType || 'none';
  
  return (
    <div className={cn(
        "border rounded-md bg-white dark:bg-slate-950 shadow-sm min-w-[200px] overflow-hidden transition-all",
        isEditMode ? "border-blue-500 ring-1 ring-blue-500/20" : "border-slate-200 dark:border-slate-800",
        entityType === 'hub' && "rounded-lg border-2",
        entityType === 'link' && "skew-x-[-2deg]",
        "print:border-slate-400 print:shadow-none"
    )}>
      {/* Target Handles (Incoming Foreign Keys) */}
      <Handle type="target" position={Position.Left} className="w-2 h-2 !bg-slate-400 print:hidden" />
      
      <div className={cn(
          "px-3 py-2 border-b flex justify-between items-center",
          entityType !== 'none' ? "bg-slate-900 dark:bg-slate-900 text-white" : "bg-slate-50 dark:bg-slate-900",
          "border-slate-100 dark:border-slate-800",
          entityType === 'satellite' && "bg-purple-900/10 text-slate-900 dark:text-slate-100 border-purple-200 dark:border-purple-800"
      )}>
        <div className="font-semibold text-sm flex items-center gap-2">
           <div className={cn(
               "w-2.5 h-2.5 rounded-full",
               entityType !== 'none' ? entityTypeStyles[entityType] : (level === 'conceptual' ? "bg-purple-500" : level === 'logical' ? "bg-amber-500" : "bg-blue-500")
           )}></div>
           <span className={cn(entityType === 'satellite' && "italic")}>{data.label}</span>
           {entityType !== 'none' && (
               <span className={cn(
                   "text-[8px] px-1 py-0.5 rounded uppercase font-bold tracking-tighter",
                   entityType === 'satellite' ? "bg-purple-500 text-white" : "bg-white/20"
               )}>
                   {entityType}
               </span>
           )}
        </div>
        <div className="flex gap-1 items-center">
            {isEditMode && (
                <Button variant="ghost" size="icon" className="h-5 w-5 text-red-500 hover:text-red-600 hover:bg-white/10" onClick={(e) => {
                    e.stopPropagation();
                    data.onDelete?.(data.label);
                }}>
                    <Trash2 className="w-3 h-3" />
                </Button>
            )}
        </div>
      </div>
      
      {level !== 'conceptual' && (
          <div className="p-2 space-y-1 max-h-[300px] overflow-y-auto">
            {(data.columns as ColumnInfo[]).map(col => (
                <div 
                    key={col.name} 
                    className={cn(
                        "flex items-center justify-between text-xs group p-1 rounded transition-colors",
                        isEditMode ? "hover:bg-slate-100 dark:hover:bg-slate-900 cursor-pointer" : ""
                    )}
                    onClick={() => isEditMode && data.onEditColumn?.(data.label, col)}
                >
                    <div className="flex items-center gap-1.5">
                        {col.primary_key && <span className="text-yellow-500 font-bold" title="Primary Key">🔑</span>}
                        <span className={cn("text-slate-700 dark:text-slate-300", col.primary_key && "font-medium")}>
                            {col.name}
                        </span>
                    </div>
                    <div className="flex items-center gap-2">
                        {level === 'physical' && <span className="text-slate-400 font-mono text-[10px]">{col.type}</span>}
                        {isEditMode && (
                             <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100">
                                 <Button variant="ghost" size="icon" className="h-4 w-4" onClick={(e) => {
                                     e.stopPropagation();
                                     data.onEditColumn?.(data.label, col);
                                 }}>
                                     <Settings2 className="w-2.5 h-2.5" />
                                 </Button>
                                 <Button variant="ghost" size="icon" className="h-4 w-4 text-red-500" onClick={(e) => {
                                     e.stopPropagation();
                                     data.onRemoveColumn?.(data.label, col.name);
                                 }}>
                                     <X className="w-2.5 h-2.5" />
                                 </Button>
                             </div>
                        )}
                    </div>
                </div>
            ))}
            {isEditMode && (
                <Button 
                    variant="ghost" 
                    size="sm" 
                    className="w-full h-6 text-[10px] mt-1 border-dashed border border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-900"
                    onClick={() => data.onAddColumn?.(data.label)}
                >
                    <Plus className="w-3 h-3 mr-1" /> Add Column
                </Button>
            )}
          </div>
      )}

      {/* Source Handles (Outgoing Foreign Keys) */}
      <Handle type="source" position={Position.Right} className="w-2 h-2 !bg-slate-400" />
    </div>
  );
};

// --- Note Node ---
const NoteNode = ({ data }: NodeProps) => {
  return (
    <div className="p-3 bg-yellow-50 dark:bg-yellow-950/20 border border-yellow-200 dark:border-yellow-900 rounded shadow-sm min-w-[150px] max-w-[250px]">
        <div className="flex items-start gap-2">
            <FileText className="w-3.5 h-3.5 text-yellow-600 mt-0.5" />
            <div className="text-[11px] text-yellow-900 dark:text-yellow-200 whitespace-pre-wrap leading-tight">
                {data.label}
            </div>
        </div>
        {data.editMode && (
             <Button 
                variant="ghost" 
                size="icon" 
                className="absolute -top-2 -right-2 h-5 w-5 rounded-full bg-red-500 text-white hover:bg-red-600 opacity-0 group-hover:opacity-100 transition-opacity"
                onClick={() => data.onDelete?.(data.id)}
             >
                <X className="w-3 h-3" />
             </Button>
        )}
    </div>
  );
};

const nodeTypes = {
  table: TableNode,
  note: NoteNode,
};

// --- Layout Helper ---
const getLayoutedElements = (nodes: Node[], edges: Edge[], direction = 'LR') => {
  const dagreGraph = new dagre.graphlib.Graph();
  dagreGraph.setDefaultEdgeLabel(() => ({}));

  const nodeWidth = 220;
  const nodeHeight = 200; // Approx

  dagreGraph.setGraph({ rankdir: direction });

  nodes.forEach((node) => {
    dagreGraph.setNode(node.id, { width: nodeWidth, height: nodeHeight });
  });

  edges.forEach((edge) => {
    dagreGraph.setEdge(edge.source, edge.target);
  });

  dagre.layout(dagreGraph);

  const layoutedNodes = nodes.map((node) => {
    const nodeWithPosition = dagreGraph.node(node.id);
    return {
      ...node,
      position: {
        x: nodeWithPosition.x - nodeWidth / 2,
        y: nodeWithPosition.y - nodeHeight / 2,
      },
    };
  });

  return { nodes: layoutedNodes, edges };
};

interface ERDiagramTabProps {
  connectionId: string;
}

export function ERDiagramTab({ connectionId }: ERDiagramTabProps) {
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isEditMode, setIsEditMode] = useState(false);
  const [modelLevel, setModelLevel] = useState<ModelLevel>('physical');
  const [hasFetched, setHasFetched] = useState(false); // New state variable


  // Dialog States
  const [isColumnDialogOpen, setIsColumnDialogOpen] = useState(false);
  const [isTableDialogOpen, setIsTableDialogOpen] = useState(false);
  const [isNoteDialogOpen, setIsNoteDialogOpen] = useState(false);
  const [isConfirmDeleteOpen, setIsConfirmDeleteOpen] = useState(false);
  const [isDdlDialogOpen, setIsDdlDialogOpen] = useState(false);
  
  const [generatedSql, setGeneratedSql] = useState('');
  const [executionStatements, setExecutionStatements] = useState<string[]>([]);
  const [isApplying, setIsApplying] = useState(false);

  // Workspace States
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState<string | null>(null);
  const [workspaceName, setWorkspaceName] = useState('New Diagram');

  const [editingTable, setEditingTable] = useState<string | null>(null);
  const [editingColumn, setEditingColumn] = useState<ColumnInfo | null>(null);
  const [newTableName, setNewTableName] = useState('');
  const [selectedPattern, setSelectedPattern] = useState<EntityType>('none');
  const [noteText, setNoteText] = useState('');
  const [columnForm, setColumnForm] = useState({ name: '', type: 'VARCHAR(255)', primary_key: false });

  const loadWorkspaces = useCallback(async () => {
      try {
          const list = await api.listWorkspaces(connectionId);
          setWorkspaces(list);
      } catch (e) {
          console.error("Failed to load workspaces", e);
      }
  }, [connectionId]);

  const saveWorkspace = async () => {
      try {
          const content = {
              nodes,
              edges,
              modelLevel
          };
          const res = await api.saveWorkspace(connectionId, workspaceName, content, activeWorkspaceId || undefined);
          if (!activeWorkspaceId) setActiveWorkspaceId(res.id);
          toast.success("Diagram saved to workspace!");
          loadWorkspaces();
      } catch (e) {
          toast.error("Failed to save workspace: " + errorMessage(e));
      }
  };

  const handleLoadWorkspace = async (id: string) => {
      try {
          const ws = await api.loadWorkspace(id);
          setNodes(ws.content.nodes || []);
          setEdges(ws.content.edges || []);
          setModelLevel(ws.content.modelLevel || 'physical');
          setActiveWorkspaceId(ws.id);
          setWorkspaceName(ws.name);
          toast.success(`Loaded diagram: ${ws.name}`);
      } catch (e) {
          toast.error("Failed to load workspace: " + errorMessage(e));
      }
  };

  const onAddColumn = useCallback((tableName: string) => {
    setEditingTable(tableName);
    setEditingColumn(null);
    setColumnForm({ name: '', type: 'VARCHAR(255)', primary_key: false });
    setIsColumnDialogOpen(true);
  }, []);

  const onEditColumn = useCallback((tableName: string, column: ColumnInfo) => {
    setEditingTable(tableName);
    setEditingColumn(column);
    setColumnForm({ ...column });
    setIsColumnDialogOpen(true);
  }, []);

  const onPrint = () => {
      // Basic browser print will work well if we hide sidebar/tabs via CSS
      window.print();
  };



  const onDeleteNote = useCallback((id: string) => {
      setNodes((nds) => nds.filter((n) => n.id !== id));
  }, [setNodes]);

  const onAddNote = useCallback(() => {
      setNoteText('');
      setIsNoteDialogOpen(true);
  }, []);

  const confirmAddNote = useCallback(() => {
      if (!noteText) return;
      const id = `note-${Date.now()}`;
      const newNode: Node = {
          id,
          type: 'note',
          position: { x: 150, y: 150 },
          data: { 
              label: noteText, 
              editMode: isEditMode,
              id,
              onDelete: onDeleteNote
          }
      };
      setNodes((nds) => [...nds, newNode]);
      setIsNoteDialogOpen(false);
  }, [isEditMode, noteText, onDeleteNote, setNodes]);

  const onRemoveColumn = useCallback((tableName: string, colName: string) => {
      setNodes((nds) => nds.map((node) => {
          if (node.id === tableName) {
              return {
                  ...node,
                  data: {
                      ...node.data,
                      columns: node.data.columns.filter((c: ColumnInfo) => c.name !== colName)
                  }
              };
          }
          return node;
      }));
  }, [setNodes]);

  const onDeleteTable = useCallback((tableName: string) => {
      setEditingTable(tableName);
      setIsConfirmDeleteOpen(true);
  }, []);

  const saveColumn = () => {
    if (!columnForm.name) {
        toast.error("Column name is required");
        return;
    }

    setNodes((nds) => nds.map((node) => {
        if (node.id === editingTable) {
            const columns = [...node.data.columns];
            if (editingColumn) {
                const idx = columns.findIndex(c => c.name === editingColumn.name);
                if (idx !== -1) columns[idx] = columnForm;
            } else {
                if (columns.some(c => c.name === columnForm.name)) {
                    toast.error("Column already exists");
                    return node;
                }
                columns.push(columnForm);
            }
            return { ...node, data: { ...node.data, columns } };
        }
        return node;
    }));
    setIsColumnDialogOpen(false);
  };

  const confirmDeleteTable = useCallback(() => {
      if (!editingTable) return;
      setNodes((nds) => nds.filter((n) => n.id !== editingTable));
      setEdges((eds) => eds.filter((e) => e.source !== editingTable && e.target !== editingTable));
      setEditingTable(null);
      setIsConfirmDeleteOpen(false);
  }, [editingTable, setNodes, setEdges]);

  const onAddTable = useCallback(() => {
      setNewTableName('');
      setIsTableDialogOpen(true);
  }, []);

  const confirmAddTable = useCallback(() => {
      if (!newTableName) {
          toast.error("Table name is required");
          return;
      }
      
      const newNode: Node = {
          id: newTableName,
          type: 'table',
          position: { x: 100, y: 100 },
          data: {
              label: newTableName,
              columns: [{ name: 'id', type: 'INT', primary_key: true }],
              editMode: isEditMode,
              level: modelLevel,
              entityType: selectedPattern,
              onAddColumn,
              onEditColumn,
              onRemoveColumn,
              onDelete: onDeleteTable
          }
      };
      setNodes((nds) => [...nds, newNode]);
      setIsTableDialogOpen(false);
      setSelectedPattern('none');
  }, [isEditMode, modelLevel, selectedPattern, onAddColumn, onEditColumn, onRemoveColumn, onDeleteTable, setNodes, newTableName]);

  const onConnect = useCallback((params: Connection) => {
      setEdges((eds) => addEdge({
          ...params,
          type: 'smoothstep',
          animated: true,
          style: { stroke: '#94a3b8' },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#94a3b8' }
      }, eds));
  }, [setEdges]);

  const fetchAndLayout = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const schemas: TableSchema[] = await api.getSchemaDetails(connectionId);
      
      const newNodes: Node[] = schemas.map((schema) => ({
        id: schema.name,
        type: 'table',
        data: { 
            label: schema.name, 
            columns: schema.columns,
            editMode: isEditMode,
            level: modelLevel,
            onAddColumn,
            onEditColumn,
            onRemoveColumn,
            onDelete: onDeleteTable
        },
        position: { x: 0, y: 0 },
      }));

      const newEdges: Edge[] = [];
      schemas.forEach((schema) => {
          schema.foreign_keys.forEach((fk, idx) => {
              newEdges.push({
                  id: `e-${schema.name}-${fk.referred_table}-${idx}`,
                  source: schema.name,
                  target: fk.referred_table,
                  type: 'smoothstep',
                  animated: true,
                  style: { stroke: '#94a3b8' },
                  markerEnd: {
                      type: MarkerType.ArrowClosed,
                      color: '#94a3b8',
                  },
              });
          });
      });

      const { nodes: layoutedNodes, edges: layoutedEdges } = getLayoutedElements(
        newNodes,
        newEdges
      );

      setNodes(layoutedNodes);
      setEdges(layoutedEdges);

    } catch (err) {
      setError(errorMessage(err) || 'Failed to load schema');
    } finally {
      setLoading(false);
    }
  }, [connectionId, setNodes, setEdges, isEditMode, modelLevel, onAddColumn, onEditColumn, onRemoveColumn, onDeleteTable]);

  useEffect(() => {
    if (!hasFetched) { // Only run once
      fetchAndLayout();
      setHasFetched(true);
    }
  }, [fetchAndLayout, hasFetched]);

  const callbacksRef = useRef({ onAddColumn, onEditColumn, onRemoveColumn, onDeleteTable, onDeleteNote });
  useEffect(() => {
    callbacksRef.current = { onAddColumn, onEditColumn, onRemoveColumn, onDeleteTable, onDeleteNote };
  }, [onAddColumn, onEditColumn, onRemoveColumn, onDeleteTable, onDeleteNote]);

  useEffect(() => {
    setNodes((nds) => nds.map((node) => ({
        ...node,
        data: { 
            ...node.data, 
            editMode: isEditMode,
            level: modelLevel,
            onAddColumn: callbacksRef.current.onAddColumn,
            onEditColumn: callbacksRef.current.onEditColumn,
            onRemoveColumn: callbacksRef.current.onRemoveColumn,
            onDelete: node.type === 'note' ? callbacksRef.current.onDeleteNote : callbacksRef.current.onDeleteTable
        }
    })));
  }, [isEditMode, modelLevel, setNodes]); 

  const saveModel = async () => {
      try {
          const currentSchema = nodes.filter(n => n.type === 'table').map(n => ({
              name: n.data.label,
              columns: n.data.columns
          }));
          
          const result = await api.visualDiff(connectionId, currentSchema);
          setGeneratedSql(result.sql_text);
          setExecutionStatements(result.statements);
          setIsDdlDialogOpen(true);
      } catch (e) {
          toast.error("Failed to generate DDL: " + errorMessage(e));
      }
  };

  const exportToSql = () => {
      const currentSchema = nodes.filter(n => n.type === 'table').map(n => ({
          name: n.data.label,
          columns: n.data.columns
      }));
      
      api.visualDiff(connectionId, currentSchema).then(result => {
          const blob = new Blob([result.sql_text], { type: 'text/plain' });
          const url = URL.createObjectURL(blob);
          const link = document.createElement('a');
          link.href = url;
          link.download = `model_export_${Date.now()}.sql`;
          link.click();
          toast.success("Model exported to SQL file");
      }).catch(e => {
          toast.error("Export failed: " + e.message);
      });
  };

  const applyChanges = async () => {
      setIsApplying(true);
      try {
          if (executionStatements.length === 0) {
              toast.info("No changes to apply.");
              setIsDdlDialogOpen(false);
              return;
          }

          // /query/batch only does row operations, so DDL goes through /query one statement at a time.
          for (const [i, statement] of executionStatements.entries()) {
              const error = queryError(await api.runQuery(connectionId, statement));
              if (error) {
                  toast.error(`Statement ${i + 1} of ${executionStatements.length} failed: ${error}`, {
                      description: i > 0 ? `The first ${i} statement(s) were already applied.` : 'Nothing was applied.',
                  });
                  setIsDdlDialogOpen(false);
                  if (i > 0) fetchAndLayout();
                  return;
              }
          }

          toast.success("Database schema updated!");
          setIsDdlDialogOpen(false);
          setIsEditMode(false);
          fetchAndLayout();
      } catch (e) {
          toast.error("Failed to apply changes: " + errorMessage(e));
      } finally {
          setIsApplying(false);
      }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full text-slate-500">
        <Loader2 className="w-6 h-6 animate-spin mr-2" />
        Generating Diagram...
      </div>
    );
  }

  if (error) {
    return (
        <div className="flex flex-col items-center justify-center h-full gap-4">
            <div className="text-red-500">Error: {error}</div>
            <Button variant="outline" onClick={fetchAndLayout}>Retry</Button>
        </div>
    );
  }

  return (
    <div className="h-full w-full relative group">
      <div className="absolute top-4 left-4 z-10 flex flex-col gap-2 print:hidden">
          <div className="flex gap-2">
            <Popover>
                <PopoverTrigger asChild>
                    <Button variant="outline" size="sm" className="gap-2 bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-800 shadow-sm" onClick={loadWorkspaces}>
                        <FolderOpen className="w-4 h-4 text-primary" />
                        {activeWorkspaceId ? workspaceName : 'Select Workspace'}
                        <ChevronRight className="w-3 h-3 opacity-50 rotate-90" />
                    </Button>
                </PopoverTrigger>
                <PopoverContent className="w-64 p-0" align="start">
                    <div className="p-3 border-b border-slate-100 dark:border-slate-800 font-bold text-xs uppercase tracking-wider text-muted-foreground flex justify-between items-center">
                        Diagram Workspaces
                        <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => {
                            setActiveWorkspaceId(null);
                            setWorkspaceName('New Diagram');
                            fetchAndLayout();
                        }}>
                            <Plus className="w-3 h-3" />
                        </Button>
                    </div>
                    <div className="max-h-[300px] overflow-y-auto">
                        {workspaces.length === 0 ? (
                            <div className="p-8 text-center text-[10px] text-muted-foreground">
                                No saved diagrams. Create one!
                            </div>
                        ) : (
                            workspaces.map((ws) => (
                                <div 
                                    key={ws.id} 
                                    className={cn(
                                        "p-3 border-b border-slate-50 dark:border-slate-900 last:border-0 hover:bg-slate-50 dark:hover:bg-slate-900 cursor-pointer flex justify-between items-center group",
                                        activeWorkspaceId === ws.id && "bg-primary/5 border-l-2 border-l-primary"
                                    )}
                                    onClick={() => handleLoadWorkspace(ws.id)}
                                >
                                    <div className="flex flex-col">
                                        <span className="text-xs font-semibold">{ws.name}</span>
                                        <span className="text-[9px] text-muted-foreground">{new Date(ws.timestamp).toLocaleString()}</span>
                                    </div>
                                    <Button variant="ghost" size="icon" className="h-6 w-6 opacity-0 group-hover:opacity-100 text-red-500" onClick={(e) => {
                                        e.stopPropagation();
                                        api.deleteWorkspace(ws.id).then(() => loadWorkspaces());
                                    }}>
                                        <Trash2 className="w-3 h-3" />
                                    </Button>
                                </div>
                            ))
                        )}
                    </div>
                </PopoverContent>
            </Popover>

            <div className="flex items-center gap-1 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-md p-1 shadow-sm">
                <Input 
                    value={workspaceName} 
                    onChange={e => setWorkspaceName(e.target.value)}
                    className="h-7 text-xs border-none focus-visible:ring-0 w-32 bg-transparent"
                    placeholder="Diagram Name"
                />
                <Button variant="ghost" size="icon" className="h-7 w-7 text-primary hover:bg-primary/10" onClick={saveWorkspace}>
                    <Save className="w-4 h-4" />
                </Button>
            </div>
          </div>

          <Tabs value={modelLevel} onValueChange={(v) => setModelLevel(v as ModelLevel)} className="w-[300px] shadow-sm bg-white dark:bg-slate-900 rounded-lg p-0.5 border border-slate-200 dark:border-slate-800">
              <TabsList className="grid w-full grid-cols-3 h-8">
                  <TabsTrigger value="conceptual" className="text-[10px]">Conceptual</TabsTrigger>
                  <TabsTrigger value="logical" className="text-[10px]">Logical</TabsTrigger>
                  <TabsTrigger value="physical" className="text-[10px]">Physical</TabsTrigger>
              </TabsList>
          </Tabs>
      </div>

      <div className="absolute top-4 right-4 z-10 flex gap-2 print:hidden">
          {isEditMode ? (
              <>
                <Button variant="default" size="sm" className="gap-1.5 bg-green-600 hover:bg-green-700" onClick={saveModel}>
                    <Save className="w-4 h-4" /> Save Design
                </Button>
                <Button variant="outline" size="sm" className="gap-1.5" onClick={onAddTable}>
                    <Plus className="w-4 h-4" /> Add Table
                </Button>
                <Button variant="outline" size="sm" className="gap-1.5" onClick={onAddNote}>
                    <FileText className="w-4 h-4" /> Add Note
                </Button>
                <Button variant="secondary" size="sm" onClick={() => setIsEditMode(false)}>
                    Cancel
                </Button>
              </>
          ) : (
              <>
                <Button variant="outline" size="sm" className="gap-1.5" onClick={onPrint}>
                    <FileText className="w-4 h-4" /> Print
                </Button>
                <Button variant="outline" size="sm" className="gap-1.5" onClick={exportToSql}>
                    <Download className="w-4 h-4" /> Export SQL
                </Button>
                <Button variant="default" size="sm" className="gap-1.5" onClick={() => setIsEditMode(true)}>
                    <Edit2 className="w-4 h-4" /> Edit Model
                </Button>
              </>
          )}
          <Button variant="secondary" size="icon" onClick={fetchAndLayout} title="Refresh Diagram">
              <RefreshCw className="w-4 h-4" />
          </Button>
      </div>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        nodeTypes={nodeTypes}
        fitView
        className="bg-slate-50 dark:bg-slate-950 print:bg-white"
      >
        <Background gap={16} size={1} />
        <Controls className="print:hidden" />
      </ReactFlow>

      {/* --- Add Note Dialog --- */}
      <Dialog open={isNoteDialogOpen} onOpenChange={setIsNoteDialogOpen}>
          <DialogContent className="sm:max-w-[400px]">
              <DialogHeader>
                  <DialogTitle>Add Note</DialogTitle>
                  <DialogDescription>
                      Enter a note or documentation for this model.
                  </DialogDescription>
              </DialogHeader>
              <div className="grid gap-4 py-4">
                  <textarea 
                    value={noteText} 
                    onChange={e => setNoteText(e.target.value)}
                    className="flex min-h-[100px] w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm ring-offset-white placeholder:text-slate-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-950 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-800 dark:bg-slate-950 dark:ring-offset-slate-950 dark:placeholder:text-slate-400 dark:focus-visible:ring-slate-300"
                    placeholder="e.g. This table stores user preferences..."
                  />
              </div>
              <DialogFooter>
                  <Button variant="ghost" size="sm" onClick={() => setIsNoteDialogOpen(false)}>Cancel</Button>
                  <Button size="sm" onClick={confirmAddNote}>Add Note</Button>
              </DialogFooter>
          </DialogContent>
      </Dialog>

      {/* --- Add/Edit Column Dialog --- */}
      <Dialog open={isColumnDialogOpen} onOpenChange={setIsColumnDialogOpen}>
          <DialogContent className="sm:max-w-[425px]">
              <DialogHeader>
                  <DialogTitle>{editingColumn ? 'Edit Column' : 'Add Column'} to {editingTable}</DialogTitle>
                  <DialogDescription>
                      Define the column name and data type for this table.
                  </DialogDescription>
              </DialogHeader>
              <div className="grid gap-4 py-4">
                  <div className="grid grid-cols-4 items-center gap-4">
                      <Label htmlFor="name" className="text-right text-xs">Name</Label>
                      <Input 
                        id="name" 
                        value={columnForm.name} 
                        onChange={e => setColumnForm({...columnForm, name: e.target.value})} 
                        className="col-span-3 h-8 text-xs" 
                        placeholder="e.g. user_email"
                      />
                  </div>
                  <div className="grid grid-cols-4 items-center gap-4">
                      <Label htmlFor="type" className="text-right text-xs">Type</Label>
                      <Input 
                        id="type" 
                        value={columnForm.type} 
                        onChange={e => setColumnForm({...columnForm, type: e.target.value})} 
                        className="col-span-3 h-8 text-xs font-mono" 
                        placeholder="INT, TEXT, VARCHAR(255)..."
                      />
                  </div>
                  <div className="grid grid-cols-4 items-center gap-4">
                      <Label htmlFor="pk" className="text-right text-xs">Primary Key</Label>
                      <div className="col-span-3 flex items-center">
                          <input 
                            type="checkbox" 
                            id="pk" 
                            checked={columnForm.primary_key} 
                            onChange={e => setColumnForm({...columnForm, primary_key: e.target.checked})}
                            className="w-4 h-4 rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                          />
                      </div>
                  </div>
              </div>
              <DialogFooter>
                  <Button variant="ghost" size="sm" onClick={() => setIsColumnDialogOpen(false)}>Cancel</Button>
                  <Button size="sm" onClick={saveColumn}>Save Changes</Button>
              </DialogFooter>
          </DialogContent>
      </Dialog>

      {/* --- Add Table Dialog --- */}
      <Dialog open={isTableDialogOpen} onOpenChange={setIsTableDialogOpen}>
          <DialogContent className="sm:max-w-[400px]">
              <DialogHeader>
                  <DialogTitle>Create New Table</DialogTitle>
                  <DialogDescription>
                      Enter a name and optional modeling pattern.
                  </DialogDescription>
              </DialogHeader>
              <div className="grid gap-4 py-4">
                  <div className="grid grid-cols-4 items-center gap-4">
                      <Label htmlFor="tableName" className="text-right text-xs">Name</Label>
                      <Input 
                        id="tableName" 
                        value={newTableName} 
                        onChange={e => setNewTableName(e.target.value)} 
                        className="col-span-3 h-8 text-xs" 
                        placeholder="e.g. products"
                      />
                  </div>
                  <div className="grid grid-cols-4 items-center gap-4">
                      <Label className="text-right text-xs">Pattern</Label>
                      <div className="col-span-3 flex flex-wrap gap-2">
                          {(['none', 'fact', 'dimension', 'hub', 'satellite', 'link'] as EntityType[]).map((type) => (
                              <Button
                                key={type}
                                variant={selectedPattern === type ? "default" : "outline"}
                                size="sm"
                                className="h-7 text-[10px] px-2 capitalize"
                                onClick={() => setSelectedPattern(type)}
                              >
                                {type}
                              </Button>
                          ))}
                      </div>
                  </div>
              </div>
              <DialogFooter>
                  <Button variant="ghost" size="sm" onClick={() => setIsTableDialogOpen(false)}>Cancel</Button>
                  <Button size="sm" onClick={confirmAddTable}>Create Table</Button>
              </DialogFooter>
          </DialogContent>
      </Dialog>

      {/* --- Confirm Delete Dialog --- */}
      <ConfirmDialog 
        open={isConfirmDeleteOpen}
        onOpenChange={setIsConfirmDeleteOpen}
        title={`Delete Table '${editingTable}'?`}
        description="Are you sure you want to remove this table from the model? This action cannot be undone."
        onConfirm={confirmDeleteTable}
        confirmText="Delete"
        variant="destructive"
      />

      {/* --- DDL Review Dialog --- */}
      <Dialog open={isDdlDialogOpen} onOpenChange={setIsDdlDialogOpen}>
          <DialogContent className="max-w-2xl">
              <DialogHeader>
                  <DialogTitle className="flex items-center gap-2">
                      <Save size={18} className="text-primary" />
                      Review Schema Changes
                  </DialogTitle>
                  <DialogDescription>
                      The following SQL will be executed to synchronize your visual model with the database.
                  </DialogDescription>
              </DialogHeader>
              <div className="bg-slate-950 p-4 rounded-md border border-slate-800 my-4">
                  <pre className="text-[11px] font-mono text-blue-400 overflow-auto max-h-[300px]">
                      {generatedSql || "-- No changes detected."}
                  </pre>
              </div>
              <DialogFooter>
                  <Button variant="ghost" size="sm" onClick={() => setIsDdlDialogOpen(false)}>Cancel</Button>
                  <Button 
                    size="sm" 
                    className="bg-green-600 hover:bg-green-700" 
                    onClick={applyChanges}
                    disabled={isApplying || executionStatements.length === 0}
                  >
                      {isApplying ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : <Plus className="w-4 h-4 mr-2" />}
                      Apply Changes to Database
                  </Button>
              </DialogFooter>
          </DialogContent>
      </Dialog>
    </div>
  );
}
