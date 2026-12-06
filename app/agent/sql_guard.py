"""Static safety checks for model-generated SQL.

Only a single read-only SELECT over allow-listed tables is accepted. A LIMIT is enforced. Execution additionally
happens inside a READ ONLY transaction with a statement timeout (see app.db.run_readonly_query).
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

from app.db import ANALYTICS_TABLES

BLOCKED_FUNCTIONS = {
    "pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export",
    "dblink", "dblink_exec", "set_config", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
    "current_setting", "query_to_xml", "copy",
}
WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Merge,
               exp.TruncateTable, exp.Grant)


class UnsafeSQLError(ValueError):
    pass


def validate_sql(sql: str, row_limit: int = 500) -> str:
    """Return a normalised, LIMIT-ed query or raise UnsafeSQLError with a reason the LLM can act on."""
    sql = sql.strip().rstrip(";").strip()
    if sql.startswith("```"):
        sql = sql.strip("`").removeprefix("sql").strip()
    if not sql:
        raise UnsafeSQLError("Empty SQL.")
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except sqlglot.errors.ParseError as e:
        raise UnsafeSQLError(f"SQL does not parse: {str(e).splitlines()[0]}") from e
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise UnsafeSQLError("Exactly one SQL statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise UnsafeSQLError("Only SELECT queries are allowed.")
    for node in tree.walk():
        if isinstance(node, WRITE_NODES):
            raise UnsafeSQLError("Data-modifying or DDL statements are not allowed.")
        if isinstance(node, exp.Into):
            raise UnsafeSQLError("SELECT INTO is not allowed.")
        if isinstance(node, (exp.Anonymous, exp.Func)):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name in BLOCKED_FUNCTIONS:
                raise UnsafeSQLError(f"Function {name} is not allowed.")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    allowed = {t.lower() for t in ANALYTICS_TABLES}
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if not name or name in cte_names:
            continue
        if t.db and t.db.lower() not in ("public",):
            raise UnsafeSQLError(f"Schema {t.db} is not allowed.")
        if name not in allowed:
            raise UnsafeSQLError(f"Table '{name}' is not available. Allowed tables: {', '.join(sorted(allowed))}.")

    limit = tree.args.get("limit")
    if limit is None:
        tree = tree.limit(row_limit)
    else:
        try:
            n = int(limit.expression.this)
            if n > row_limit:
                tree = tree.limit(row_limit)
        except (AttributeError, ValueError, TypeError):
            tree = tree.limit(row_limit)
    return tree.sql(dialect="postgres", pretty=True)
