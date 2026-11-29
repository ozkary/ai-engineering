"""
Wafer Preparation Process Control Workflow (`prepare_wafer`).

Composes specialized `WorkerAgent` instances into a 3-stage process control pipeline
for AR Eyepiece & Optical Wafer preparation (`Bay` -> `Process: prepare_wafer` -> `Device`):
  1. TelemetryMonitorWorker: Casts incoming telemetry to `TelemetryWindow`, evaluates SPC rules
     from `SKILL.md`, and computes the 5D statistical `feature_vector`.
  2. EpisodicMemoryWorker: Invokes Command (`sp_query_incident_episodes` over `vw_*` views)
     and XML sandboxes episodes (`IncidentEpisodeMatch`).
  3. DiagnosticRemediationWorker: Casts `RemediationRequest` with the SOP lookup details,
     throttles device feed rate, and triggers `OperationalDriftGate`.
"""

import os
import sys
from typing import Optional
from google.adk.workflow import START, Workflow

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from worker_agent import WorkerAgent  # noqa: E402
from rag_agent.models import SpcSkillConfig  # noqa: E402
from rag_agent.telemetry_tools import (  # noqa: E402
    _load_spc_skill_config,
    evaluate_spc_window,
    execute_plc_remediation,
    query_incident_episodes,
)


def build_prepare_wafer_workflow(
    instruction: str = "",
    skill_config: Optional[SpcSkillConfig] = None,
) -> Workflow:
    """
    Builds the `prepare_wafer` ADK Workflow graph using `WorkerAgent` nodes,
    parameterizing worker role instructions dynamically from `skills/spc_diagnosis/SKILL.md`.

    Args:
        instruction: Cryptographically verified system instruction text.
        skill_config: Optional pre-loaded `SpcSkillConfig` instance.

    Returns:
        google.adk.workflow.Workflow instance named `prepare_wafer`.

    Raises:
        RuntimeError: If the skill configuration or workflow_roles is missing.
    """
    config = skill_config or _load_spc_skill_config()
    if not config or not config.workflow_roles:
        raise RuntimeError(
            "⚠️ Missing required 'workflow_roles' in SpcSkillConfig (skills/spc_diagnosis/SKILL.md). "
            "Workflow cannot be constructed without skill-defined worker roles."
        )

    roles = config.workflow_roles

    telemetry_monitor_worker = WorkerAgent(
        name="TelemetryMonitorWorker",
        instruction=(
            f"{instruction}\n\n"
            f"## YOUR EXCLUSIVE ROLE: {roles.telemetry_monitor.role_name}\n"
            f"{roles.telemetry_monitor.instruction.strip()}"
        ).strip(),
        tools=[evaluate_spc_window],
        output_key="spc_anomaly_state",
    ).agent

    episodic_memory_worker = WorkerAgent(
        name="EpisodicMemoryWorker",
        instruction=(
            f"{instruction}\n\n"
            f"## YOUR EXCLUSIVE ROLE: {roles.episodic_memory.role_name}\n"
            f"{roles.episodic_memory.instruction.strip()}"
        ).strip(),
        tools=[query_incident_episodes],
        output_key="recalled_episodes",
    ).agent

    diagnostic_remediation_worker = WorkerAgent(
        name="DiagnosticRemediationWorker",
        instruction=(
            f"{instruction}\n\n"
            f"## YOUR EXCLUSIVE ROLE: {roles.diagnostic_remediation.role_name}\n"
            f"{roles.diagnostic_remediation.instruction.strip()}"
        ).strip(),
        tools=[execute_plc_remediation],
        output_key="diagnostic_resolution",
    ).agent

    return Workflow(
        name="prepare_wafer",
        description=(
            "Wafer preparation process control workflow (Bay -> Process: prepare_wafer -> Device) "
            "for AR eyepiece and optical wafer SPC anomaly detection, BigQuery vector memory recall, "
            "and HITL-governed remediation."
        ),
        edges=[
            (START, telemetry_monitor_worker),
            (telemetry_monitor_worker, episodic_memory_worker),
            (episodic_memory_worker, diagnostic_remediation_worker),
        ],
    )
