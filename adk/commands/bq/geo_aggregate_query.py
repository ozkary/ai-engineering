"""
BigQuery Geo-Aggregation Query & Report Rendering Command Strategy.
Implements WarehouseQueryStrategy by delegating SQL execution to the core
ExecuteSqlCommand (`commands/bq/execute_sql.py`) and rendering tabular/executive
reports (analogous to Looker's query & report layer).
"""

import os
import sys
from typing import Dict, Any, Optional, List

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from commands.base import WarehouseQueryStrategy  # noqa: E402
from commands.bq.execute_sql import (  # noqa: E402
    BigQuerySqlStrategy,
    ExecuteSqlCommand,
    execute_sql_command,
)
from tools.bq.toolset import BigQueryToolset  # noqa: E402


class BigQueryGeoAggregateStrategy(WarehouseQueryStrategy):
    """
    Geo-aggregation SQL query conduit and Looker-style report renderer.
    Delegates raw SQL template rendering and execution to the injected `ExecuteSqlCommand`.
    """

    def __init__(
        self,
        bq_toolset: Optional[BigQueryToolset] = None,
        sql_command: Optional[ExecuteSqlCommand] = None,
    ):
        """
        Initializes the BigQuery Geo-Aggregate Query Strategy.

        Args:
            bq_toolset: Optional pre-configured BigQueryToolset instance.
            sql_command: Optional injected ExecuteSqlCommand instance.
        """
        self._bq_toolset = bq_toolset
        if sql_command is not None:
            self.sql_command = sql_command
        elif bq_toolset is not None:
            self.sql_command = ExecuteSqlCommand(
                sql_strategy=BigQuerySqlStrategy(bq_toolset=bq_toolset)
            )
        else:
            self.sql_command = execute_sql_command

    def render_query(
        self,
        sql_template: str = "",
        **params,
    ) -> str:
        """
        Renders a parameterized SQL query template via the core SQL strategy.

        Args:
            sql_template: SQL query template string.
            **params: Template parameters to interpolate.

        Returns:
            Rendered SQL query string.
        """
        return self.sql_command.sql_strategy.render_query(
            sql_template=sql_template,
            **params,
        )

    def execute_query(
        self,
        query: str,
        project_id: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Executes an analytical SQL query against BigQuery via the injected `ExecuteSqlCommand`.

        Args:
            query: SQL query string to execute.
            project_id: Optional GCP project ID.

        Returns:
            Dict conforming to {"status": bool, "message": str, "data": Any}
        """
        proj = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "ozkary-de-101")
        return self.sql_command.execute_sql(
            query=query,
            project_id=proj,
            **kwargs,
        )

    @staticmethod
    def render_report(
        title: str,
        metadata: Dict[str, Any],
        sections: Optional[Dict[str, List[str]]] = None,
    ) -> str:
        """
        Generic Looker-style report container renderer.
        Formats key-value metadata and bulleted analytical sections into a clean text bulletin.

        Args:
            title: Report banner title.
            metadata: Key-value summary attributes.
            sections: Named sections mapping to lists of bullet strings.

        Returns:
            Formatted report string.
        """
        lines = [
            "=" * 80,
            f"📊 {title}",
            "=" * 80,
        ]
        for key, val in metadata.items():
            lines.append(f"{key:<22}: {val}")

        for section_title, items in (sections or {}).items():
            lines.append(f"\n{section_title.upper()}:")
            for item in items:
                lines.append(f"  - {item}")

        lines.append("=" * 80)
        return "\n".join(lines)


def run_geo_aggregate_query(
    query: str,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Convenience interface for executing a SQL query through the BigQuery geo-aggregate strategy.
    """
    strategy = BigQueryGeoAggregateStrategy()
    return strategy.execute_query(query=query, project_id=project_id)
