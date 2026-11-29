"""
Strongly Typed Domain Models for Wafer Preparation Process Control (`prepare_wafer`).

Defines Pydantic models for:
  - Skill configuration loaded from `skills/spc_diagnosis/SKILL.md` (`SpcSkillConfig`,
    `DomainGovernanceConfig`, `ManufacturingHierarchyConfig`, `SpcRulesConfig`, `HitlGovernanceConfig`).
  - Robot/Equipment Telemetry input (`TelemetryWindow`) where `signature_vector` is provided
    by the robot and `feature_vector` is computed by `evaluate_spc_window`.
  - SPC evaluation output (`SpcEvaluationResult`).
  - Episodic vector memory / SOP lookup match (`IncidentEpisodeMatch`).
  - Operational remediation request (`RemediationRequest`) combining the active telemetry
    window with the matched SOP publication lookup details.
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class DomainGovernanceConfig(BaseModel):
    """BigQuery and GCS data governance configuration from SKILL.md."""

    cloud_project: str
    dataset: str
    episodes_table: str
    clusters_table: str
    publications_table: str
    events_view: str
    clusters_view: str
    publications_view: str
    query_procedure: str
    gcs_logs_uri: str = ""
    gcs_clus_uri: str = ""
    gcs_ops_uri: str = ""

    @property
    def procedure_fqn(self) -> str:
        return f"`{self.cloud_project}.{self.dataset}.{self.query_procedure}`"


class ManufacturingHierarchyConfig(BaseModel):
    """Industrial hierarchy configuration (Bay -> Process -> Device) from SKILL.md."""

    bay_id: str
    process_name: str
    devices: List[str]
    material: str


class SpcRulesConfig(BaseModel):
    """Statistical Process Control (SPC) mathematical rules from SKILL.md."""

    nominal_mean: float
    lcl: float
    ucl: float
    run_limit: int
    similarity_threshold: float
    safe_throttle_feed_rate_pct: int


class HitlGovernanceConfig(BaseModel):
    """Human-in-the-Loop (HITL) operational drift gate configuration from SKILL.md."""

    gate_title: str
    autonomous_action_type: str
    ticket_prefix: str
    hitl_required_clusters: List[str]
    approval_prompt: str
    warning_banner: str
    rejection_message: str


class WorkerRoleConfig(BaseModel):
    """Configuration for an individual worker agent's role and execution instructions from SKILL.md."""

    role_name: str
    instruction: str


class WorkflowRolesConfig(BaseModel):
    """Workflow roles defined in SKILL.md for the prepare_wafer multi-agent graph."""

    telemetry_monitor: WorkerRoleConfig
    episodic_memory: WorkerRoleConfig
    diagnostic_remediation: WorkerRoleConfig


class SpcSkillConfig(BaseModel):
    """Root strongly typed configuration parsed from `skills/spc_diagnosis/SKILL.md`."""

    name: str
    version: str = "1.0.0"
    bounded_context: str = "cleanroom_fab"
    domain_governance: DomainGovernanceConfig
    manufacturing_hierarchy: ManufacturingHierarchyConfig
    spc_rules: SpcRulesConfig
    hitl_governance: HitlGovernanceConfig
    failure_clusters: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    workflow_roles: WorkflowRolesConfig


class TelemetryWindow(BaseModel):
    """
    Strongly typed 10-minute rolling wafer/eyepiece telemetry window emitted by cleanroom equipment.

    During live operation, the robot/device emits `signature_vector` (raw sensor readings) without
    `feature_vector`. `evaluate_spc_window` computes the 5D statistical `feature_vector`
    `[mean, std_dev, min, max, tail_slope]` and populates it on this model for RAG recall.
    """

    window_id: int = Field(
        ...,
        description="Numeric UTC timestamp episode identifier in YYYYMMDDHHMMSS format (e.g. 20261018154500).",
    )
    bay_id: str = Field(
        ...,
        description="Cleanroom manufacturing bay identifier (e.g. 'OPTICS-01').",
    )
    process_name: str = Field(
        ...,
        description="Fab unit process workflow name (e.g. 'prepare_wafer').",
    )
    device_id: str = Field(
        ...,
        description="Wafer stepper or metrology device identifier (e.g. 'WAFER-STEPPER-04').",
    )
    material: str = Field(
        ...,
        description="Substrate material identifier (e.g. 'AR_EYEPIECE_WAFER').",
    )
    signature_vector: List[float] = Field(
        ...,
        min_length=3,
        description="10-minute rolling sensor readings emitted by the cleanroom equipment.",
    )
    feature_vector: Optional[List[float]] = Field(
        default=None,
        description="5D statistical feature vector [mean, std_dev, min, max, tail_slope] computed by evaluate_spc_window.",
    )


class SpcEvaluationResult(BaseModel):
    """Strongly typed result of evaluating a TelemetryWindow against SPC rules."""

    window_id: int
    bay_id: str
    process_name: str
    device_id: str
    material: str
    breach_state: str
    drift_detected: bool
    mean: float
    std_dev: float
    lcl: float
    ucl: float
    lcl_breaches: List[float]
    ucl_breaches: List[float]
    upward_trend_run: List[float]
    signature_vector: List[float]
    feature_vector: List[float]


class IncidentEpisodeMatch(BaseModel):
    """Strongly typed historical incident match joined with governed SOP publication details."""

    window_id: int
    bay_id: str
    process_name: str
    device_id: str
    material: str
    cluster_id: str
    publication_id: str
    cluster_name: str
    similarity_score: float
    verified: bool
    injection_detected: bool = False
    root_cause: str
    remediation_sop: str
    xml_sandboxed: str


class RemediationRequest(BaseModel):
    """
    Strongly typed remediation request combining the active telemetry window metadata
    with the matched historical episode and governed SOP publication lookup details.
    """

    window_id: int = Field(
        default=0,
        description="Active numeric timestamp window identifier (YYYYMMDDHHMMSS).",
    )
    bay_id: str = Field(
        default="",
        description="Cleanroom bay identifier from the active telemetry window.",
    )
    process_name: str = Field(
        default="prepare_wafer",
        description="Fab unit process name from the active telemetry window.",
    )
    device_id: str = Field(
        default="",
        description="Target equipment identifier from the active telemetry window.",
    )
    material: Optional[str] = Field(
        default=None,
        description="Substrate material identifier from the active telemetry window.",
    )
    matched_window_id: int = Field(
        default=0,
        description="Matched historical episode numeric window_id from RAG recall.",
    )
    cluster_id: str = Field(
        default="",
        description="Matched failure cluster ID from the SOP lookup (e.g. 'CLUSTER_B_CALIBRATION').",
    )
    publication_id: str = Field(
        default="",
        description="Governed SOP publication ID from the SOP lookup (e.g. 'SOP-CAL-204').",
    )
    cluster_name: str = Field(
        default="",
        description="Human-readable failure cluster name from the SOP lookup.",
    )
    similarity_score: float = Field(
        default=1.0,
        description="Cosine similarity score (0.0 to 1.0) from RAG recall.",
    )
    root_cause: str = Field(
        default="",
        description="Diagnosed root cause from the governed SOP publication lookup.",
    )
    remediation_sop: str = Field(
        default="",
        description="Governed operational remediation steps from the SOP publication lookup.",
    )
    auto_approve: bool = Field(
        default=False,
        description="Whether to auto-approve the HITL operational drift gate in non-interactive runs.",
    )
