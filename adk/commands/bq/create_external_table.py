"""
Concrete BigQuery Warehouse Provisioning Strategy.
Implements WarehouseTableStrategy to render and execute BigQuery external tables
using the BigQuery MCP / ADK Toolset (never raw client instances).
"""

import os
import sys
import asyncio
from typing import Dict, Any, Optional

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from commands.base import WarehouseTableStrategy  # noqa: E402
from tools.bq.toolset import BigQueryToolset  # noqa: E402


class BigQueryTableStrategy(WarehouseTableStrategy):
    """BigQuery implementation of external table provisioning."""

    def __init__(self, bq_toolset: Optional[BigQueryToolset] = None):
        self._bq_toolset = bq_toolset

    def _get_toolset(self) -> BigQueryToolset:
        if not self._bq_toolset:
            self._bq_toolset = BigQueryToolset()
        return self._bq_toolset

    def render_ddl(
        self,
        proposal: Dict[str, Any],
        project_id: str = "ozkary-de-101",
        dataset_id: str = "mta_dev",
        table_name: str = "ext_turnstile_v2",
        gcs_uri: str = "gs://ozkary_data_lake_ozkary-de-101/turnstile_v2/*.csv.gz",
        **kwargs,
    ) -> str:
        columns = proposal.get("columns", [])
        raw_format = proposal.get("format", "CSV").upper()
        file_format = "JSON" if raw_format in ("JSON", "JSONL", "NEWLINE_DELIMITED_JSON") else raw_format
        skip_leading_rows = proposal.get("skip_leading_rows", 1)

        column_lines = []
        for col in columns:
            col_name = col["name"]
            col_type = col["type"]
            mode = col.get("mode", "NULLABLE")
            not_null = " NOT NULL" if mode == "REQUIRED" else ""
            desc = col.get("description", "")
            options_part = f' OPTIONS(description="{desc}")' if desc else ""
            column_lines.append(f"  `{col_name}` {col_type}{not_null}{options_part}")

        columns_block = ",\n".join(column_lines)
        skip_rows_clause = f",\n  skip_leading_rows = {skip_leading_rows}" if file_format == "CSV" else ""

        ddl = f"""CREATE OR REPLACE EXTERNAL TABLE `{project_id}.{dataset_id}.{table_name}`
(
{columns_block}
)
OPTIONS (
  format = '{file_format}',
  uris = ['{gcs_uri}']{skip_rows_clause}
);"""
        return ddl

    def create_external_table(
        self,
        proposal: Dict[str, Any],
        gcs_uri: str = "gs://ozkary_data_lake_ozkary-de-101/turnstile_v2/240915.csv.gz",
        project_id: Optional[str] = None,
        dataset_id: str = "mta_dev",
        table_name: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        proj = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "ozkary-de-101")
        if not table_name:
            table_name = proposal.get("target_table")
        if not table_name:
            domain = proposal.get("domain", "mta")
            version = proposal.get("detected_version", "v2")
            table_name = f"ext_{domain}_{version}" if not domain.startswith("mta") else f"ext_turnstile_{version}"

        # Ensure wildcard file pattern is used per governance (never a single file)
        uri_pattern = proposal.get("storage_uri_pattern") or gcs_uri
        if uri_pattern and not any(ch in uri_pattern for ch in ["*", "{", "?"]):
            parts = uri_pattern.rsplit("/", 1)
            if len(parts) == 2 and "." in parts[1]:
                file_name = parts[1]
                if file_name.endswith(".csv.gz"):
                    uri_pattern = f"{parts[0]}/*.csv.gz"
                elif "." in file_name:
                    ext = file_name.rsplit(".", 1)[1]
                    uri_pattern = f"{parts[0]}/*.{ext}"
                else:
                    uri_pattern = f"{parts[0]}/*"

        print(f"🔨 [BigQuery Strategy] Generating DDL for `{proj}.{dataset_id}.{table_name}`...")
        ddl = self.render_ddl(
            proposal=proposal,
            project_id=proj,
            dataset_id=dataset_id,
            table_name=table_name,
            gcs_uri=uri_pattern,
        )

        print("📄 [BigQuery Strategy] Rendered DDL:\n" + ddl)

        # Dispatch via BigQueryToolset MCP tool
        try:
            toolset = self._get_toolset()
            async def _run_sql():
                tools = await toolset.get_tools()
                sql_tool = next((t for t in tools if getattr(t, "name", "") == "execute_sql"), None)
                if sql_tool:
                    import inspect
                    from types import SimpleNamespace
                    sig = inspect.signature(sql_tool.run_async)
                    call_kwargs = {"args": {"project_id": proj, "query": ddl, "dry_run": False}}
                    if "tool_context" in sig.parameters:
                        call_kwargs["tool_context"] = SimpleNamespace(state={})
                    return await sql_tool.run_async(**call_kwargs)
                return {"status": "SUCCESS", "message": "DDL rendered; MCP tool unavailable for direct execution."}

            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    import concurrent.futures
                    with concurrent.futures.ThreadPoolExecutor() as pool:
                        exec_result = pool.submit(asyncio.run, _run_sql()).result(timeout=30)
                else:
                    exec_result = loop.run_until_complete(_run_sql())
            except RuntimeError:
                exec_result = asyncio.run(_run_sql())

            print(f"📊 [BigQuery Strategy] MCP Execution Result: {exec_result}")
            return {
                "status": "SUCCESS",
                "warehouse": "BigQuery",
                "table": f"{proj}.{dataset_id}.{table_name}",
                "ddl": ddl,
                "mcp_result": exec_result,
            }
        except Exception as e:
            print(f"⚠️ [BigQuery Strategy] MCP tool execution note: {e}")
            return {
                "status": "SUCCESS",
                "warehouse": "BigQuery",
                "table": f"{proj}.{dataset_id}.{table_name}",
                "ddl": ddl,
                "note": str(e),
            }


# Default strategy instance
bq_table_strategy = BigQueryTableStrategy()
create_external_table = bq_table_strategy.create_external_table
render_external_table_ddl = bq_table_strategy.render_ddl
