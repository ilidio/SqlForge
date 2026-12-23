import sqlglot
from sqlglot import transpile, parse_one, exp
from sqlalchemy import inspect
from database import get_engine, read_only_block, READ_ONLY_ERROR
from models import ConnectionConfig

def get_dialect(conn_type: str) -> str:
    mapping = {
        'postgresql': 'postgres',
        'mysql': 'mysql',
        'sqlite': 'sqlite',
        'mssql': 'tsql',
        'oracle': 'oracle'
    }
    return mapping.get(conn_type, 'sqlite')

def translate_sql(sql: str, target_type: str, source_type: str = None) -> dict:
    """
    Deterministically rewrites `sql` for a different SQL dialect using
    sqlglot.transpile. This was previously only reachable indirectly through
    the AI "convert" action (main.py's /ai/generate with task='convert'),
    which is non-deterministic and can emit invalid SQL for anything
    sqlglot could have translated exactly. sqlglot itself is already a
    dependency (it powers the schema sync engine above), it just wasn't
    exposed for ad-hoc queries.

    source_type=None lets sqlglot auto-detect/parse generically, which
    works for most standard SQL but is less precise than naming the source
    engine explicitly.
    """
    source_dialect = get_dialect(source_type) if source_type else None
    target_dialect = get_dialect(target_type)
    try:
        statements = transpile(sql, read=source_dialect, write=target_dialect, pretty=True)
        return {
            "sql": ";\n\n".join(statements),
            "error": None,
            "source_dialect": source_dialect or "auto",
            "target_dialect": target_dialect,
        }
    except Exception as e:
        return {
            "sql": sql,
            "error": str(e),
            "source_dialect": source_dialect or "auto",
            "target_dialect": target_dialect,
        }

def _quoter(engine, dialect: str):
    """Renders a reflected name, quoted only when the engine requires it."""
    preparer = engine.dialect.identifier_preparer
    return lambda name: exp.to_identifier(name, quoted=preparer.quote(name) != name).sql(dialect=dialect)

def reflect_schema_to_sql(engine, dialect: str) -> str:
    """
    Reflects the database schema and generates a sequence of CREATE TABLE statements.
    """
    inspector = inspect(engine)
    quote = _quoter(engine, dialect)
    ddl_statements = []
    
    for table_name in inspector.get_table_names():
        columns = inspector.get_columns(table_name)
        pk_constraint = inspector.get_pk_constraint(table_name)
        pks = pk_constraint.get('constrained_columns', [])
        
        column_defs = []
        for c in columns:
            col_name = c['name']
            col_type = str(c['type']).upper()
            
            # Basic normalization for common types to help sqlglot
            if "VARCHAR" in col_type: col_type = "VARCHAR(255)"
            if "INTEGER" in col_type: col_type = "INT"
            
            # Only include NOT NULL, most dialects default to nullable
            nullable = "NOT NULL" if not c.get('nullable', True) else ""
            
            col_def = f"{quote(col_name)} {col_type} {nullable}".strip()
            column_defs.append(col_def)
        
        if pks:
            column_defs.append(f"PRIMARY KEY ({', '.join(map(quote, pks))})")
            
        column_defs_str = ",\n  ".join(column_defs)
        create_table = f"CREATE TABLE {quote(table_name)} (\n  {column_defs_str}\n);"
        ddl_statements.append(create_table)
        
    return "\n\n".join(ddl_statements)

def generate_alter_statements(table_name: str, target_expr: exp.Create, source_expr: exp.Create, dialect: str) -> tuple[list[str], list[str]]:
    """
    Generates ALTER TABLE statements that migrate target to source.

    Returns (statements, warnings). A difference that can't be expressed as
    an ALTER becomes a warning for the user to apply by hand: tables are
    never dropped and recreated, since that destroys their rows.
    """
    statements = []
    warnings = []
    target_table = target_expr.this.this.sql(dialect=dialect)
    
    # Extract column definitions
    target_columns = {c.this.name.lower(): c for c in target_expr.this.expressions if isinstance(c, exp.ColumnDef)}
    source_columns = {c.this.name.lower(): c for c in source_expr.this.expressions if isinstance(c, exp.ColumnDef)}
    
    # 1. Add missing columns
    for col_name, col_def in source_columns.items():
        if col_name not in target_columns:
            # Render the node directly: re-parsing a bare column definition
            # turns `age INT` into the expression `age AS INT`.
            col_sql = col_def.sql(dialect=dialect)
            statements.append(f"ALTER TABLE {target_table} ADD COLUMN {col_sql}")
            
    # 2. Remove extra columns (Careful! Destructive, but requested for sync)
    for col_name, col_def in target_columns.items():
        if col_name not in source_columns:
            statements.append(f"ALTER TABLE {target_table} DROP COLUMN {col_def.this.sql(dialect=dialect)}")
            
    # 3. Modify existing columns (Type changes, etc.)
    for col_name, s_col_def in source_columns.items():
        if col_name in target_columns:
            t_col_def = target_columns[col_name]
            # Compare SQL representation for a simple check
            if s_col_def.sql() != t_col_def.sql():
                # This varies a lot by dialect. 
                col_sql = s_col_def.sql(dialect=dialect)
                if dialect == 'postgres':
                    kind = s_col_def.args.get("kind")
                    col_type = kind.sql(dialect=dialect) if kind else "TEXT"
                    column = t_col_def.this.sql(dialect=dialect)
                    statements.append(f"ALTER TABLE {target_table} ALTER COLUMN {column} TYPE {col_type}")
                elif dialect == 'mysql':
                    statements.append(f"ALTER TABLE {target_table} MODIFY COLUMN {col_sql}")
                else:
                    warnings.append(f"{table_name}.{col_name}: column definition differs; change it manually")

    # Table-level constraints (primary key, etc.)
    def constraints(expr):
        return sorted(c.sql().lower() for c in expr.this.expressions if not isinstance(c, exp.ColumnDef))

    if constraints(target_expr) != constraints(source_expr):
        warnings.append(f"{table_name}: table constraints differ; change them manually")

    return statements, warnings

from typing import List
from models import ConnectionConfig, TableSchema

def schema_to_ddl(schemas: List[TableSchema], dialect: str, quote=str) -> str:
    """
    Converts a list of TableSchema objects into a sequence of CREATE TABLE statements.
    """
    ddl_statements = []
    for schema in schemas:
        column_defs = []
        pks = []
        for c in schema.columns:
            # Basic normalization
            col_type = c.type.upper()
            if "VARCHAR" in col_type: col_type = "TEXT"
            if "INTEGER" in col_type: col_type = "INT"
            if "DECIMAL" in col_type: col_type = "REAL"
            
            if c.primary_key:
                pks.append(c.name)
            
            col_def = f"{quote(c.name)} {col_type}".strip()
            column_defs.append(col_def)
        
        if pks:
            column_defs.append(f"PRIMARY KEY ({', '.join(map(quote, pks))})")
            
        column_defs_str = ",\n  ".join(column_defs)
        create_table = f"CREATE TABLE {quote(schema.name)} (\n  {column_defs_str}\n);"
        ddl_statements.append(create_table)
        
    return "\n\n".join(ddl_statements)

def diff_provided_schema_to_db(desired_schema: List[TableSchema], target_config: ConnectionConfig) -> dict:
    """
    Compares a provided schema list (from visual editor) against a target database.
    """
    try:
        target_engine = get_engine(target_config)
        target_dialect = get_dialect(target_config.type)
        
        # Source is our visual model converted to DDL
        source_ddl = schema_to_ddl(desired_schema, target_dialect, _quoter(target_engine, target_dialect))
        # Target is the current DB state
        target_ddl = reflect_schema_to_sql(target_engine, target_dialect)
        
        source_dialect = target_dialect # They match since we generated it for target
        
        return _perform_diff(source_ddl, target_ddl, source_dialect, target_dialect, "Visual Model", target_config.name)
    except Exception as e:
        import traceback
        return {"sql_text": f"-- Error: {str(e)}\n-- {traceback.format_exc()}", "statements": [], "error": str(e)}

def _perform_diff(source_ddl: str, target_ddl: str, source_dialect: str, target_dialect: str, source_name: str, target_name: str) -> dict:
    header = [
        f"-- Migration from {source_name} to {target_name}",
        f"-- Generated by SqlForge Forward Engineering",
        ""
    ]

    if not source_ddl:
        return {"sql_text": "\n".join(header + ["-- Source schema is empty."]), "statements": []}

    if source_ddl == target_ddl:
        return {"sql_text": "\n".join(header + ["-- No changes detected."]), "statements": []}

    # Use the same dialect for reading both if possible, or read source as target_dialect
    # since we generated it using target conventions in schema_to_ddl
    source_exprs = [e for e in sqlglot.parse(source_ddl, read=source_dialect) if e]
    target_exprs = [e for e in sqlglot.parse(target_ddl, read=target_dialect) if e]
    
    target_tables = {}
    for expr in target_exprs:
        if isinstance(expr, exp.Create) and isinstance(expr.this, (exp.Table, exp.Schema)):
            t_name = expr.this.this.name.lower() if isinstance(expr.this, exp.Schema) else expr.this.name.lower()
            target_tables[t_name] = expr
    
    final_sql_parts = []
    execution_statements = []
    
    for s_expr in source_exprs:
        if not isinstance(s_expr, exp.Create) or not isinstance(s_expr.this, (exp.Table, exp.Schema)):
            continue
            
        s_table = s_expr.this.this if isinstance(s_expr.this, exp.Schema) else s_expr.this
        table_name = s_table.name.lower()
        
        if table_name not in target_tables:
            transpiled = s_expr.sql(dialect=target_dialect, pretty=True)
            final_sql_parts.append(f"-- Create missing table: {table_name}\n{transpiled}\n")
            execution_statements.append(transpiled)
        else:
            t_expr = target_tables[table_name]
            alter_stmts, warnings = generate_alter_statements(table_name, t_expr, s_expr, target_dialect)
            if alter_stmts:
                final_sql_parts.append(f"-- Alter existing table: {table_name}\n" + "\n".join(f"{stmt};" for stmt in alter_stmts) + "\n")
                execution_statements.extend(alter_stmts)
            if warnings:
                final_sql_parts.append("\n".join(f"-- MANUAL CHANGE NEEDED: {w}" for w in warnings) + "\n")

    if not final_sql_parts:
        return {"sql_text": "\n".join(header + ["-- No structural changes detected."]), "statements": []}

    return {"sql_text": "\n".join(header + final_sql_parts), "statements": execution_statements}

def _indexes_and_keys(inspector, table: str) -> tuple[dict, dict, list]:
    """Indexes (incl. unique constraints) and foreign keys, keyed by what they cover rather than by name."""
    indexes, unsupported = {}, []
    for index in inspector.get_indexes(table):
        columns = index.get("column_names") or []
        if not columns or None in columns:
            unsupported.append(index["name"])
            continue
        indexes[(tuple(c.lower() for c in columns), bool(index.get("unique")))] = (index["name"], columns)
    for constraint in inspector.get_unique_constraints(table):
        columns = constraint["column_names"]
        indexes.setdefault((tuple(c.lower() for c in columns), True), (constraint.get("name"), columns))
    foreign_keys = {
        (tuple(c.lower() for c in fk["constrained_columns"]), fk["referred_table"].lower(),
         tuple(c.lower() for c in fk["referred_columns"])): fk
        for fk in inspector.get_foreign_keys(table)
    }
    return indexes, foreign_keys, unsupported

def diff_indexes_and_keys(source_engine, target_engine, target_dialect: str) -> tuple[list[str], list[str]]:
    """Statements adding what the target lacks; anything to remove is only reported."""
    source, target = inspect(source_engine), inspect(target_engine)
    quote = _quoter(source_engine, target_dialect)
    target_tables = {t.lower(): t for t in target.get_table_names()}
    index_statements, key_statements, warnings = [], [], []

    for table in source.get_table_names():
        indexes, keys, unsupported = _indexes_and_keys(source, table)
        existing = target_tables.get(table.lower())
        have_indexes, have_keys = _indexes_and_keys(target, existing)[:2] if existing else ({}, {})
        name = quote(existing or table)
        warnings.extend(f"{table}: expression index {i} must be created manually" for i in unsupported)

        for signature, (index_name, columns) in indexes.items():
            if signature in have_indexes:
                continue
            unique = "UNIQUE " if signature[1] else ""
            index_name = index_name or f"ux_{table}_{'_'.join(columns)}"[:60]
            index_statements.append(
                f"CREATE {unique}INDEX {quote(index_name)} ON {name} ({', '.join(map(quote, columns))})")
        for signature, fk in keys.items():
            if signature in have_keys:
                continue
            if target_dialect == "sqlite":
                warnings.append(f"{table}: SQLite cannot add the foreign key on {', '.join(fk['constrained_columns'])}")
                continue
            fk_name = fk.get("name") or f"fk_{table}_{'_'.join(fk['constrained_columns'])}"[:60]
            key_statements.append(
                f"ALTER TABLE {name} ADD CONSTRAINT {quote(fk_name)} "
                f"FOREIGN KEY ({', '.join(map(quote, fk['constrained_columns']))}) "
                f"REFERENCES {quote(fk['referred_table'])} ({', '.join(map(quote, fk['referred_columns']))})")

        for columns, unique in have_indexes.keys() - indexes.keys():
            warnings.append(f"{table}: extra {'unique ' if unique else ''}index on {', '.join(columns)} not dropped")
        for columns, referred, _ in have_keys.keys() - keys.keys():
            warnings.append(f"{table}: extra foreign key on {', '.join(columns)} -> {referred} not dropped")

    # Foreign keys last: they may rely on a unique index created above
    return index_statements + key_statements, warnings

def diff_schemas(source_config: ConnectionConfig, target_config: ConnectionConfig) -> dict:
    """
    Compares two schemas and returns SQL statements to migrate target to source.
    Returns: {"sql_text": str, "statements": list[str]}
    """
    try:
        source_engine = get_engine(source_config)
        target_engine = get_engine(target_config)
        
        source_dialect = get_dialect(source_config.type)
        target_dialect = get_dialect(target_config.type)
        
        source_ddl = reflect_schema_to_sql(source_engine, source_dialect)
        target_ddl = reflect_schema_to_sql(target_engine, target_dialect)
        
        result = _perform_diff(source_ddl, target_ddl, source_dialect, target_dialect, source_config.name, target_config.name)

        try:
            statements, warnings = diff_indexes_and_keys(source_engine, target_engine, target_dialect)
        except Exception as e:  # must not block the table/column migration
            statements, warnings = [], [f"indexes and foreign keys could not be compared: {e}"]
        if statements or warnings:
            lines = [l for l in result["sql_text"].split("\n")
                     if l not in ("-- No changes detected.", "-- No structural changes detected.")]
            if statements:
                lines += ["-- Indexes and foreign keys"] + [f"{s};" for s in statements]
            lines += [f"-- MANUAL CHANGE NEEDED: {w}" for w in warnings]
            result = {"sql_text": "\n".join(lines), "statements": result["statements"] + statements}
        return result
        
    except Exception as e:
        import traceback
        return {"sql_text": f"-- Error: {str(e)}\n-- {traceback.format_exc()}", "statements": [], "error": str(e)}

def sync_schemas(source_config: ConnectionConfig, target_config: ConnectionConfig, dry_run: bool = True):
    """
    Execute the sync process.
    """
    from sqlalchemy import text
    if not dry_run and read_only_block(target_config):
        return {"status": "error", "message": READ_ONLY_ERROR, "sql": ""}

    result = diff_schemas(source_config, target_config)
    if result.get("error"):
        return {"status": "error", "message": f"Schema comparison failed: {result['error']}", "sql": result["sql_text"]}
    sql_text = result["sql_text"]
    statements = result["statements"]
    
    if dry_run:
        return {"status": "success", "message": "Dry run completed", "sql": sql_text}
    
    if not statements:
        message = "Nothing to synchronize"
        if "MANUAL CHANGE NEEDED" in sql_text:
            message = "Nothing was applied: the remaining differences need manual changes"
        return {"status": "success", "message": message, "sql": sql_text}

    try:
        target_engine = get_engine(target_config)
        with target_engine.begin() as conn:
            for stmt in statements:
                # Basic cleaning of statement for sqlalchemy
                clean_stmt = stmt.strip()
                if clean_stmt.endswith(';'):
                    clean_stmt = clean_stmt[:-1]
                if clean_stmt:
                    conn.execute(text(clean_stmt))
        
        return {"status": "success", "message": "Schema synchronization completed successfully.", "sql": sql_text}
    except Exception as e:
        return {"status": "error", "message": f"Synchronization failed: {str(e)}", "sql": sql_text}