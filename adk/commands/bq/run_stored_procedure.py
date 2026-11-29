"""
Generic BigQuery Stored Procedure Execution Command & Strategy (`run_stored_procedure.py`).

Provides a reusable, domain-agnostic command for rendering and invoking BigQuery
Stored Procedures (`CALL `project.dataset.procedure`(...)`) by injecting the core
SQL execution command (`ExecuteSqlCommand` / `BigQuerySqlStrategy` from
`commands/bq/execute_sql.py`).
"""

import os
import sys
from typing import Any, Dict, List, Optional

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from commands.bq.execute_sql import (  # noqa: E402
    ExecuteSqlCommand,
    execute_sql_command,
)


class BigQueryStoredProcedureStrategy:
    """
    Generic, domain-agnostic BigQuery Stored Procedure invocation strategy.
    Formats Python arguments into safe BigQuery SQL literals and dispatches
    `CALL` statements through the injected `ExecuteSqlCommand` SQL engine.
    """

    def __init__(self, sql_command: Optional[ExecuteSqlCommand] = None):
        self.sql_command = sql_command or execute_sql_command

    @staticmethod
    def format_sql_arg(arg: Any) -> str:
        """Formats a Python value into a safe BigQuery Stored Procedure literal argument."""
        if arg is None:
            return "NULL"
        if isinstance(arg, bool):
            return "TRUE" if arg else "FALSE"
        if isinstance(arg, (int, float)):
            return str(arg)
        if isinstance(arg, (list, tuple)):
            inner = ", ".join(BigQueryStoredProcedureStrategy.format_sql_arg(x) for x in arg)
            return f"[{inner}]"
        escaped = str(arg).replace("\\", "\\\\").replace("'", "\\'")
        return f"'{escaped}'"

    def render_procedure_call(
        self,
        procedure_name: str,
        args: Optional[List[Any]] = None,
        project_id: Optional[str] = None,
        dataset_id: Optional[str] = None,
    ) -> str:
        """
        Renders a BigQuery Stored Procedure invocation (`CALL `project.dataset.procedure`(...)`).

        Args:
            procedure_name: Stored procedure name or fully qualified name (`project.dataset.proc`).
            args: Ordered list of procedure arguments.
            project_id: GCP project ID (resolved from GOOGLE_CLOUD_PROJECT if omitted).
            dataset_id: BigQuery dataset ID (required when procedure_name is not already fully qualified).

        Returns:
            Rendered `CALL` SQL statement.
        """
        clean_name = procedure_name.strip("` ")
        if "." in clean_name:
            fqn = clean_name
        else:
            proj = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "")
            if not proj or not dataset_id:
                raise ValueError(
                    "Both 'project_id' and 'dataset_id' are required when 'procedure_name' is not fully qualified."
                )
            fqn = f"{proj}.{dataset_id}.{clean_name}"
        formatted_args = ", ".join(self.format_sql_arg(a) for a in (args or []))
        return f"CALL `{fqn}`({formatted_args});"

    def run_stored_procedure(
        self,
        procedure_name: str,
        args: Optional[List[Any]] = None,
        project_id: Optional[str] = None,
        dataset_id: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Executes a BigQuery Stored Procedure via the injected `ExecuteSqlCommand` SQL engine.

        Args:
            procedure_name: Stored procedure name or FQN.
            args: Ordered list of procedure parameters.
            project_id: Optional GCP project ID.
            dataset_id: Target BigQuery dataset ID.

        Returns:
            Dict conforming to `{"status": bool, "message": str, "data": Any, "call_statement": str}`.
        """
        call_stmt = self.render_procedure_call(
            procedure_name=procedure_name,
            args=args,
            project_id=project_id,
            dataset_id=dataset_id,
        )
        result = self.sql_command.execute_sql(
            query=call_stmt,
            project_id=project_id,
            **kwargs,
        )
        result["call_statement"] = call_stmt
        return result


class RunStoredProcedureCommand:
    """
    Reusable Bounded Command that invokes any BigQuery Stored Procedure by name
    and parameters via an injected `ExecuteSqlCommand` (or `BigQueryStoredProcedureStrategy`).
    """

    def __init__(
        self,
        sql_command: Optional[ExecuteSqlCommand] = None,
        strategy: Optional[BigQueryStoredProcedureStrategy] = None,
    ):
        self.sql_command = sql_command or execute_sql_command
        self.strategy = strategy or BigQueryStoredProcedureStrategy(sql_command=self.sql_command)

    def run_stored_procedure(
        self,
        procedure_name: str,
        args: Optional[List[Any]] = None,
        project_id: Optional[str] = None,
        dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Invokes a governed BigQuery Stored Procedure with typed parameters.

        Args:
            procedure_name: Stored procedure name or FQN.
            args: Ordered list of arguments passed to the stored procedure.
            project_id: GCP project ID.
            dataset_id: Target BigQuery dataset ID.

        Returns:
            Standardized dict `{"status": bool, "message": str, "data": Any, "call_statement": str}`.
        """
        return self.strategy.run_stored_procedure(
            procedure_name=procedure_name,
            args=args,
            project_id=project_id,
            dataset_id=dataset_id,
        )

    # Alias for callers using call_procedure
    call_procedure = run_stored_procedure

    def get_tool_function(self):
        """Returns the callable tool function to be mounted on an agent."""
        return self.run_stored_procedure


bq_stored_procedure_strategy = BigQueryStoredProcedureStrategy(sql_command=execute_sql_command)
run_stored_procedure_command = RunStoredProcedureCommand(
    sql_command=execute_sql_command,
    strategy=bq_stored_procedure_strategy,
)
run_stored_procedure = run_stored_procedure_command.run_stored_procedure
CallStoredProcedureCommand = RunStoredProcedureCommand
call_stored_procedure_command = run_stored_procedure_command
call_stored_procedure = run_stored_procedure
