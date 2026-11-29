"""
Core BigQuery SQL Execution Engine & Command (`commands/bq/execute_sql.py`).

Implements `WarehouseQueryStrategy` as a pure, domain-agnostic SQL execution engine
over `BigQueryToolset` (MCP / ADK toolset). Can be injected into higher-level
commands such as `RunStoredProcedureCommand`.
"""

import asyncio
import inspect
import os
import sys
from types import SimpleNamespace
from typing import Any, Dict, Optional

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from commands.base import WarehouseQueryStrategy  # noqa: E402
from tools.bq.toolset import BigQueryToolset  # noqa: E402


class BigQuerySqlStrategy(WarehouseQueryStrategy):
    """
    Pure, domain-agnostic BigQuery SQL execution strategy.
    Renders parameterized SQL templates and dispatches queries via `BigQueryToolset`.
    """

    def __init__(self, bq_toolset: Optional[BigQueryToolset] = None):
        self._bq_toolset = bq_toolset

    def _get_toolset(self) -> BigQueryToolset:
        """Lazily initializes the BigQuery toolset."""
        if not self._bq_toolset:
            self._bq_toolset = BigQueryToolset()
        return self._bq_toolset

    def render_query(
        self,
        sql_template: str = "",
        **params,
    ) -> str:
        """Renders a parameterized SQL query template."""
        if not sql_template:
            return ""
        return sql_template.format(**params).strip() if params else sql_template.strip()

    def execute_query(
        self,
        query: str,
        project_id: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Executes a SQL query against BigQuery via `BigQueryToolset`.

        Args:
            query: SQL statement to execute.
            project_id: Target GCP project ID (resolved from GOOGLE_CLOUD_PROJECT if omitted).

        Returns:
            Standardized dict `{"status": bool, "message": str, "data": Any}`.
        """
        if not query or not query.strip():
            return {
                "status": False,
                "message": "SQL query cannot be empty.",
                "data": None,
            }

        proj = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "")

        try:
            toolset = self._get_toolset()
            if hasattr(toolset, "execute_sql"):
                result = toolset.execute_sql(query=query)
                return {
                    "status": True,
                    "message": "Query executed successfully against BigQuery.",
                    "data": result,
                }

            async def _run_sql():
                tools = await toolset.get_tools()
                sql_tool = next((t for t in tools if getattr(t, "name", "") == "execute_sql"), None)
                if not sql_tool:
                    raise RuntimeError("BigQuery 'execute_sql' tool is unavailable on toolset.")
                sig = inspect.signature(sql_tool.run_async)
                call_kwargs = {"args": {"project_id": proj, "query": query, "dry_run": False}}
                if "tool_context" in sig.parameters:
                    call_kwargs["tool_context"] = SimpleNamespace(state={})
                return await sql_tool.run_async(**call_kwargs)

            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    import concurrent.futures

                    with concurrent.futures.ThreadPoolExecutor() as pool:
                        result = pool.submit(asyncio.run, _run_sql()).result(timeout=30)
                else:
                    result = loop.run_until_complete(_run_sql())
            except RuntimeError:
                result = asyncio.run(_run_sql())

            if isinstance(result, dict):
                if str(result.get("status", "")).upper() == "ERROR":
                    return {
                        "status": False,
                        "message": (
                            result.get("error_details")
                            or result.get("message")
                            or "BigQuery execution error."
                        ),
                        "data": None,
                    }
                rows = result.get("rows", result)
            else:
                rows = result

            return {
                "status": True,
                "message": "Query executed successfully against BigQuery.",
                "data": rows,
            }
        except Exception as e:
            return {
                "status": False,
                "message": f"BigQuery query execution failed: {str(e)}",
                "data": None,
            }


class ExecuteSqlCommand:
    """
    Core Bounded Command that executes SQL queries via an injected `WarehouseQueryStrategy`
    (defaults to `BigQuerySqlStrategy`).
    """

    def __init__(self, sql_strategy: Optional[WarehouseQueryStrategy] = None):
        self.sql_strategy = sql_strategy or BigQuerySqlStrategy()

    def execute_sql(
        self,
        query: str,
        project_id: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Executes a SQL query through the injected SQL strategy."""
        return self.sql_strategy.execute_query(query=query, project_id=project_id, **kwargs)

    def get_tool_function(self):
        """Returns the callable tool function to be mounted on an agent."""
        return self.execute_sql


bq_sql_strategy = BigQuerySqlStrategy()
execute_sql_command = ExecuteSqlCommand(sql_strategy=bq_sql_strategy)
execute_sql = execute_sql_command.execute_sql
