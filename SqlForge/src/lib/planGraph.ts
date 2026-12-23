import { MarkerType, type Edge, type Node } from 'reactflow';

interface PostgresNode {
    'Node Type': string;
    'Total Cost'?: number;
    'Plan Rows'?: number;
    'Actual Rows'?: number;
    'Actual Total Time'?: number;
    'Relation Name'?: string;
    'Index Name'?: string;
    Output?: string[];
    Plans?: PostgresNode[];
}

type PostgresRoot = PostgresNode & { Plan?: PostgresNode };

interface MysqlNode {
    query_block?: MysqlNode;
    select_id?: number;
    cost_info?: { query_cost?: string };
    table?: {
        access_type?: string;
        table_name: string;
        cost_info?: { eval_cost?: string; read_cost?: string };
        rows_examined_per_scan?: string;
    };
    nested_loop?: MysqlNode[];
    grouping_operation?: MysqlNode;
    ordering_operation?: MysqlNode;
}

// --- Helper: Color Logic ---
const getCostColor = (cost: number, maxCost: number) => {
    if (maxCost === 0) return 'border-slate-200 bg-white dark:bg-slate-950';
    const ratio = cost / maxCost;
    if (ratio > 0.8) return 'border-red-500 bg-red-50 dark:bg-red-950/30';
    if (ratio > 0.4) return 'border-amber-500 bg-amber-50 dark:bg-amber-950/30';
    return 'border-emerald-500 bg-emerald-50 dark:bg-emerald-950/30';
};

// --- Parser: Postgres ---
export const parsePostgresPlan = (plan: unknown): { nodes: Node[], edges: Edge[] } => {
    const nodes: Node[] = [];
    const edges: Edge[] = [];
    let idCounter = 0;
    let maxTotalCost = 0;

    const traverse = (node: PostgresNode, parentId?: string) => {
        const id = `node-${idCounter++}`;
        const type = node['Node Type'];
        const cost = node['Total Cost'] || 0;
        const rows = node['Plan Rows'] || 0;
        const actualRows = node['Actual Rows']; // Only available with EXPLAIN ANALYZE
        const time = node['Actual Total Time']; // Only available with EXPLAIN ANALYZE
        
        let label = node['Relation Name'] || node['Index Name'] || '';
        if (!label && node['Output'] && node['Output'].length > 0) {
            // Fallback to output alias if relation name missing
             label = "Computed / Temp";
        }

        const isFullScan = type === 'Seq Scan';
        const isIndexScan = type.includes('Index Scan') || type.includes('Bitmap Heap Scan');

        if (cost > maxTotalCost) maxTotalCost = cost;

        nodes.push({
            id,
            type: 'planNode',
            data: { 
                label, 
                type, 
                cost, 
                rows,
                actualRows,
                time,
                isFullScan,
                isIndexScan,
                raw: node 
            },
            position: { x: 0, y: 0 }, 
        });

        if (parentId) {
            edges.push({
                id: `e-${parentId}-${id}`,
                source: parentId,
                target: id,
                type: 'smoothstep',
                markerEnd: { type: MarkerType.ArrowClosed },
                animated: true, 
                style: { strokeWidth: 1.5, stroke: '#94a3b8' }
            });
        }

        if (node.Plans) {
            node.Plans.forEach(child => traverse(child, id));
        }
    };

    for (const entry of (Array.isArray(plan) ? plan : [plan]) as PostgresRoot[]) {
        traverse(entry.Plan ?? entry);
    }

    // Apply colors
    nodes.forEach(n => {
        n.data.colorClass = getCostColor(n.data.cost, maxTotalCost);
    });

    return { nodes, edges };
};

// --- Parser: MySQL ---
export const parseMysqlPlan = (plan: unknown): { nodes: Node[], edges: Edge[] } => {
    const nodes: Node[] = [];
    const edges: Edge[] = [];
    let idCounter = 0;
    let maxCost = 0;

    // MySQL JSON format is different. It usually starts with { "query_block": ... }
    
    const traverse = (node: MysqlNode, parentId?: string) => {
        // MySQL structures are nested in various keys like 'table', 'nested_loop', etc.
        // We need to identify the "operation"
        
        const currentId = `node-${idCounter++}`;
        let label = '';
        let type = 'Unknown';
        let cost = 0;
        let rows = 0;
        let children: MysqlNode[] = [];
        let isFullScan = false;
        let isIndexScan = false;

        // Extract Node Info based on keys
        if (node.query_block) {
            type = 'Query Block';
            label = `Select #${node.query_block.select_id}`;
            cost = parseFloat(node.query_block.cost_info?.query_cost || '0');
            // Recurse into query_block
            traverse(node.query_block, parentId);
            return; // query_block is a container, not a node in the visual tree usually, or we treat its content as the root
        } 
        
        if (node.table) {
            const t = node.table;
            type = t.access_type ? `Access: ${t.access_type.toUpperCase()}` : 'Table Access';
            label = t.table_name;
            cost = parseFloat(t.cost_info?.eval_cost || '0') + parseFloat(t.cost_info?.read_cost || '0');
            rows = parseInt(t.rows_examined_per_scan || '0');
            
            isFullScan = t.access_type === 'ALL';
            isIndexScan = ['ref', 'eq_ref', 'const', 'range', 'index'].includes(t.access_type ?? '');
        } else if (node.nested_loop) {
            type = 'Nested Loop Join';
            children = node.nested_loop;
        } else if (node.grouping_operation) {
             type = 'Grouping';
             children = [node.grouping_operation]; // Usually has nested table/nested_loop
        } else if (node.ordering_operation) {
            type = 'Ordering';
             children = [node.ordering_operation];
        }
        
        if (cost > maxCost) maxCost = cost;

        // If we identified a node type (other than wrapper query_block which returned early)
        nodes.push({
            id: currentId,
            type: 'planNode',
            data: { 
                label, 
                type, 
                cost, 
                rows,
                isFullScan,
                isIndexScan,
                raw: node 
            },
            position: { x: 0, y: 0 },
        });

        if (parentId) {
             edges.push({
                id: `e-${parentId}-${currentId}`,
                source: parentId,
                target: currentId,
                type: 'smoothstep',
                markerEnd: { type: MarkerType.ArrowClosed },
                animated: true,
                style: { strokeWidth: 1.5, stroke: '#94a3b8' }
            });
        }

        // Handle Children
        children.forEach(child => traverse(child, currentId));
    };

    const root = plan as MysqlNode;
    if (root.query_block) {
        // Start from children of query_block usually to avoid single root
        // But let's just traverse the root
        traverse(root);
    } else {
        // Unknown structure or array
        console.warn("Unknown MySQL Plan Structure", plan);
    }

     // Apply colors
    nodes.forEach(n => {
        n.data.colorClass = getCostColor(n.data.cost, maxCost);
    });

    return { nodes, edges };
};
