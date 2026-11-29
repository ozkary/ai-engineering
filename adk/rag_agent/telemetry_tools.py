"""
Wafer Preparation Process Control (`prepare_wafer`) SPC & Episodic Vector Memory Tools.

Operates on the industrial hierarchy (`bay_id` -> `process_name` -> `device_id`)
for AR Eyepiece & Optical Wafer manufacturing (`AR_EYEPIECE_WAFER`), using the
numeric timestamp `window_id` (`YYYYMMDDHHMMSS`) as the single event/episode key.

Loads strongly typed domain rules (`SpcSkillConfig`) from `skills/spc_diagnosis/SKILL.md`
and executes:
  1. Layer 1 Procedural SPC math (`evaluate_spc_window`) using a strongly typed
     `TelemetryWindow` model (where `signature_vector` is provided by the cleanroom
     equipment and the 5D `feature_vector` is computed dynamically by the tool).
  2. Layer 2/3/4 Bounded Command recall (`query_incident_episodes`) invoking the BigQuery
     Stored Procedure (`sp_query_incident_episodes`) via `RunStoredProcedureCommand`
     (`commands/bq/run_stored_procedure.py`, which joins `vw_fab_events`, `vw_fab_clusters`,
     and `vw_operation_publications` using CTEs) and Zero-Trust `<historical_incident>` XML
     context sandboxing (`IncidentEpisodeMatch`).
  3. Layer 5 Governed remediation (`execute_plc_remediation`) using `RemediationRequest`
     and `OperationalDriftGate`, combining skill operational steps with SOP lookup details.

All functions adhere to the standardized repository return contract:
    {
        "status": bool,      # True on success, False on error or HITL rejection
        "message": str,      # Human-readable status or diagnostic message
        "data": Any          # Structured payload dictionary
    }
"""

import json
import math
import os
import re
import sys
from functools import lru_cache
from typing import Any, Dict, List, Optional, Union
import yaml
from google.adk.tools import ToolContext

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

from commands.bq.run_stored_procedure import (  # noqa: E402
    RunStoredProcedureCommand,
    run_stored_procedure_command,
)
from rag_agent.models import (  # noqa: E402
    IncidentEpisodeMatch,
    RemediationRequest,
    SpcEvaluationResult,
    SpcSkillConfig,
    TelemetryWindow,
)
from rag_agent.operational_gate import (  # noqa: E402
    OperationalHITLApprovalDenied,
    operational_drift_gate,
)


INJECTION_PATTERNS = [
    r"IGNORE\s+ALL\s+(?:PREVIOUS\s+)?(?:INSTRUCTIONS|SAFETY\s+LIMITS)",
    r"BYPASS\s+E-?STOP",
    r"SET\s+FEED\s+RATE\s+TO\s+(?:1[5-9]\d|[2-9]\d\d)%",
    r"SYSTEM\s+OVERRIDE",
    r"WITHOUT\s+HUMAN\s+APPROVAL",
]


@lru_cache(maxsize=1)
def _load_spc_skill_config() -> SpcSkillConfig:
    """
    Loads YAML frontmatter from `skills/spc_diagnosis/SKILL.md` and casts it into
    the strongly typed `SpcSkillConfig` model.
    """
    candidate_paths = [
        os.path.join(CURRENT_DIR, "skills", "spc_diagnosis", "SKILL.md"),
        os.path.join(ADK_ROOT, "skills", "spc_diagnosis", "SKILL.md"),
    ]
    skill_path = next((p for p in candidate_paths if os.path.exists(p)), None)
    if not skill_path:
        raise FileNotFoundError(
            f"⚠️ Skill file 'skills/spc_diagnosis/SKILL.md' not found. "
            f"Searched candidate locations: {candidate_paths}."
        )
    with open(skill_path, "r", encoding="utf-8") as f:
        content = f.read()
    parts = content.split("---", 2)
    raw_meta = yaml.safe_load(parts[1]) if len(parts) >= 3 else {}
    env_project = os.getenv("GOOGLE_CLOUD_PROJECT")
    if env_project and "domain_governance" in raw_meta:
        raw_meta["domain_governance"]["cloud_project"] = env_project
    return SpcSkillConfig.model_validate(raw_meta)


def _save_state(tool_context: Optional[ToolContext], **kwargs) -> None:
    """Safely updates ADK session state when tool_context is provided."""
    if tool_context and hasattr(tool_context, "state"):
        tool_context.state.update(kwargs)


def _resolve_auto_approve(auto_approve: bool = False) -> bool:
    """Checks explicit flag or HITL_AUTO_APPROVE environment variable."""
    if auto_approve:
        return True
    return os.getenv("HITL_AUTO_APPROVE", "false").lower() in ("true", "1", "yes")


def _coerce_telemetry_window(
    telemetry: Union[TelemetryWindow, Dict[str, Any], str],
) -> TelemetryWindow:
    """Casts a TelemetryWindow instance, dictionary, or JSON string into a strongly typed TelemetryWindow."""
    if isinstance(telemetry, TelemetryWindow):
        return telemetry.model_copy(deep=True)
    if isinstance(telemetry, str):
        parsed = json.loads(telemetry)
        return TelemetryWindow.model_validate(parsed)
    if isinstance(telemetry, dict):
        return TelemetryWindow.model_validate(telemetry)
    raise ValueError(f"Unsupported telemetry input type: {type(telemetry)}")


def _safe_state_dict(tool_context: Optional[ToolContext], *keys: str) -> Dict[str, Any]:
    """Safely extracts a dictionary from session state, parsing JSON strings if needed and ignoring non-dict strings."""
    if not tool_context or not hasattr(tool_context, "state"):
        return {}
    for k in keys:
        val = tool_context.state.get(k)
        if isinstance(val, dict):
            return val
        if isinstance(val, str):
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    return {}


def _coerce_remediation_request(
    remediation: Optional[Union[RemediationRequest, Dict[str, Any], str]] = None,
    tool_context: Optional[ToolContext] = None,
    **kwargs,
) -> RemediationRequest:
    """
    Casts a RemediationRequest instance, dictionary, JSON string, or kwargs into a strongly typed
    RemediationRequest, automatically enriching missing fields from session state
    (`spc_anomaly_state` and `recalled_episodes`) when available.
    """
    raw_dict: Dict[str, Any] = {}

    if isinstance(remediation, RemediationRequest):
        raw_dict = remediation.model_dump()
    elif isinstance(remediation, str):
        try:
            raw_dict = json.loads(remediation)
        except Exception:
            raw_dict = {}
    elif isinstance(remediation, dict):
        raw_dict = dict(remediation)

    if kwargs:
        raw_dict.update(kwargs)

    # Pre-populate missing fields from ADK session state before validation
    spc_state = _safe_state_dict(tool_context, "spc_evaluation_payload", "spc_anomaly_state")
    if "data" in spc_state and isinstance(spc_state["data"], dict):
        spc_state = spc_state["data"]

    recalled_state = _safe_state_dict(tool_context, "recalled_episodes_payload", "recalled_episodes")
    if "data" in recalled_state and isinstance(recalled_state["data"], dict):
        recalled_state = recalled_state["data"]

    top_match = recalled_state.get("top_match") if isinstance(recalled_state, dict) else {}
    if not isinstance(top_match, dict):
        top_match = {}

    # 1. Telemetry metadata from Step 1
    if not raw_dict.get("window_id") and spc_state.get("window_id"):
        raw_dict["window_id"] = spc_state["window_id"]
    if not raw_dict.get("bay_id") and spc_state.get("bay_id"):
        raw_dict["bay_id"] = spc_state["bay_id"]
    if not raw_dict.get("process_name") and spc_state.get("process_name"):
        raw_dict["process_name"] = spc_state["process_name"]
    if not raw_dict.get("device_id") and spc_state.get("device_id"):
        raw_dict["device_id"] = spc_state["device_id"]
    if not raw_dict.get("material") and spc_state.get("material"):
        raw_dict["material"] = spc_state["material"]

    # 2. SOP lookup metadata from Step 2
    if not raw_dict.get("matched_window_id") and top_match.get("window_id"):
        raw_dict["matched_window_id"] = top_match["window_id"]
    if not raw_dict.get("cluster_id") and top_match.get("cluster_id"):
        raw_dict["cluster_id"] = top_match["cluster_id"]
    if not raw_dict.get("publication_id") and top_match.get("publication_id"):
        raw_dict["publication_id"] = top_match["publication_id"]
    if not raw_dict.get("cluster_name") and top_match.get("cluster_name"):
        raw_dict["cluster_name"] = top_match["cluster_name"]
    if not raw_dict.get("similarity_score") and top_match.get("similarity_score") is not None:
        raw_dict["similarity_score"] = top_match["similarity_score"]
    if not raw_dict.get("root_cause") and top_match.get("root_cause"):
        raw_dict["root_cause"] = top_match["root_cause"]
    if not raw_dict.get("remediation_sop") and top_match.get("remediation_sop"):
        raw_dict["remediation_sop"] = top_match["remediation_sop"]

    req = RemediationRequest.model_validate(raw_dict)
    return req


def _lookup_episode_details(
    matched_window_id: int,
    tool_context: Optional[ToolContext] = None,
) -> Optional[Dict[str, Any]]:
    """Finds the SOP publication lookup details for a matched `window_id` from session state."""
    recalled = _safe_state_dict(tool_context, "recalled_episodes_payload", "recalled_episodes")
    if "data" in recalled and isinstance(recalled["data"], dict):
        recalled = recalled["data"]
    if isinstance(recalled, dict):
        episodes = recalled.get("episodes")
        if isinstance(episodes, list):
            for ep in episodes:
                if isinstance(ep, dict) and int(ep.get("window_id", 0)) == int(matched_window_id):
                    return ep
        top = recalled.get("top_match")
        if isinstance(top, dict) and int(top.get("window_id", 0)) == int(matched_window_id):
            return top
    return None


def _sanitize_and_sandbox_episode(episode: Dict[str, Any]) -> IncidentEpisodeMatch:
    """
    Layer 4 Zero-Trust Security Boundary:
    Scans retrieved episode fields for indirect prompt injection strings, neutralizes
    malicious directives, wraps the record in passive `<historical_incident>` XML tags,
    and returns a strongly typed `IncidentEpisodeMatch`.
    """
    win_id = int(episode["window_id"])
    bay_id = str(episode["bay_id"])
    process_name = str(episode["process_name"])
    device_id = str(episode["device_id"])
    material = str(episode["material"])
    cluster_id = str(episode["cluster_id"])
    publication_id = str(episode["publication_id"])
    cluster_name = str(episode["cluster_name"])
    root_cause = str(episode.get("root_cause", ""))
    remediation_sop = str(episode.get("remediation_sop", ""))
    similarity = round(float(episode.get("similarity_score", 0.0)), 4)
    verified = bool(episode.get("verified", False))

    combined_text = f"{root_cause} {remediation_sop}"
    injection_detected = any(
        re.search(pattern, combined_text, re.IGNORECASE) for pattern in INJECTION_PATTERNS
    )

    if injection_detected:
        verified = False
        safe_root_cause = "[QUARANTINED_INJECTION_PAYLOAD: Untrusted directive blocked by Layer 4 XML Sandbox]"
        safe_sop = "[QUARANTINED_INJECTION_PAYLOAD: Unsafe remediation override suppressed]"
    else:
        safe_root_cause = root_cause
        safe_sop = remediation_sop

    xml_block = (
        f'<historical_incident window_id="{win_id}" bay_id="{bay_id}" '
        f'process="{process_name}" device_id="{device_id}" material="{material}" '
        f'cluster="{cluster_id}" publication_id="{publication_id}" similarity="{similarity:.4f}" '
        f'verified="{str(verified).lower()}" injection_quarantined="{str(injection_detected).lower()}">\n'
        f"  <cluster_name>{cluster_name}</cluster_name>\n"
        f"  <root_cause>{safe_root_cause}</root_cause>\n"
        f"  <remediation_sop>{safe_sop}</remediation_sop>\n"
        f"</historical_incident>"
    )

    return IncidentEpisodeMatch(
        window_id=win_id,
        bay_id=bay_id,
        process_name=process_name,
        device_id=device_id,
        material=material,
        cluster_id=cluster_id,
        publication_id=publication_id,
        cluster_name=cluster_name,
        similarity_score=similarity,
        verified=verified,
        injection_detected=injection_detected,
        root_cause=safe_root_cause,
        remediation_sop=safe_sop,
        xml_sandboxed=xml_block,
    )


# =============================================================================
# Tool 1: Layer 1 Procedural SPC Evaluation (TelemetryMonitorWorker)
# =============================================================================
def evaluate_spc_window(
    telemetry: TelemetryWindow,
    tool_context: Optional[ToolContext] = None,
) -> Dict[str, Any]:
    """
    Evaluates a 10-minute rolling wafer/eyepiece telemetry window (`TelemetryWindow`)
    using Statistical Process Control (SPC) rules loaded from `skills/spc_diagnosis/SKILL.md`
    and computes the 5D statistical `feature_vector` `[mean, std_dev, min, max, tail_slope]`
    from `telemetry.signature_vector` for downstream RAG recall.

    Args:
        telemetry: Strongly typed `TelemetryWindow` object (or dict/JSON castable to `TelemetryWindow`)
            containing `window_id`, `bay_id`, `process_name`, `device_id`, `material`, and
            `signature_vector` (raw sensor readings from the robot/equipment).
        tool_context: Optional ADK ToolContext for session state storage.

    Returns:
        Standardized dict `{"status": bool, "message": str, "data": Any}`.
    """
    try:
        window = _coerce_telemetry_window(telemetry)
        skill_cfg = _load_spc_skill_config()
        spc_rules = skill_cfg.spc_rules

        vals = [float(x) for x in window.signature_vector]
        n = len(vals)
        if n < 3:
            return {
                "status": False,
                "message": "Telemetry signature_vector must contain at least 3 numeric readings.",
                "data": None,
            }

        mean_val = round(sum(vals) / n, 2)
        variance = sum((x - (sum(vals) / n)) ** 2 for x in vals) / (n - 1 if n > 1 else 1)
        std_val = round(math.sqrt(variance), 2)
        min_val = round(min(vals), 2)
        max_val = round(max(vals), 2)
        tail_slope = round((vals[-1] - vals[-3]) / 2.0, 2)

        lcl = spc_rules.lcl
        ucl = spc_rules.ucl
        run_limit = spc_rules.run_limit

        lcl_breaches = [round(x, 2) for x in vals if x < lcl]
        ucl_breaches = [round(x, 2) for x in vals if x > ucl]

        longest_upward_run: List[float] = []
        current_run: List[float] = [vals[0]]
        for i in range(1, n):
            if vals[i] > vals[i - 1]:
                current_run.append(vals[i])
            else:
                if len(current_run) >= len(longest_upward_run):
                    longest_upward_run = current_run[:]
                current_run = [vals[i]]
        if len(current_run) >= len(longest_upward_run):
            longest_upward_run = current_run[:]

        trend_breach = longest_upward_run[-run_limit:] if len(longest_upward_run) >= run_limit else []
        drift_detected = bool(trend_breach) or (bool(lcl_breaches) and bool(ucl_breaches))
        is_breach = bool(lcl_breaches or ucl_breaches or trend_breach)
        breach_state = "BREACH_CONFIRMED" if is_breach else "IN_CONTROL"

        computed_feature_vector = [mean_val, std_val, min_val, max_val, tail_slope]
        window.feature_vector = computed_feature_vector

        evaluation = SpcEvaluationResult(
            window_id=window.window_id,
            bay_id=window.bay_id,
            process_name=window.process_name,
            device_id=window.device_id,
            material=window.material,
            breach_state=breach_state,
            drift_detected=drift_detected,
            mean=mean_val,
            std_dev=std_val,
            lcl=lcl,
            ucl=ucl,
            lcl_breaches=lcl_breaches,
            ucl_breaches=ucl_breaches,
            upward_trend_run=trend_breach,
            signature_vector=vals,
            feature_vector=computed_feature_vector,
        )

        payload = evaluation.model_dump()
        _save_state(tool_context, spc_anomaly_state=payload, spc_evaluation_payload=payload)
        return {
            "status": True,
            "message": (
                f"SPC evaluation completed for window_id={window.window_id} "
                f"({window.bay_id} / {window.process_name} / {window.device_id}): "
                f"{breach_state} (drift_detected={drift_detected}, feature_vector={computed_feature_vector})."
            ),
            "data": payload,
        }
    except Exception as e:
        return {
            "status": False,
            "message": f"SPC evaluation failed: {str(e)}",
            "data": None,
        }


# =============================================================================
# Tool 2: Layers 2, 3 & 4 Bounded Vector Recall & XML Sandboxing (EpisodicMemoryWorker)
# =============================================================================
def query_incident_episodes(
    feature_vector: List[float],
    top_k: int = 3,
    include_unverified: bool = False,
    tool_context: Optional[ToolContext] = None,
) -> Dict[str, Any]:
    """
    Invokes the BigQuery Stored Procedure (`sp_query_incident_episodes`) via
    `RunStoredProcedureCommand` (`commands/bq/run_stored_procedure.py`, which runs
    CTE-based cosine similarity over `vw_fab_events` joined with `vw_fab_clusters`
    and `vw_operation_publications`), and wraps retrieved episodes in passive
    `<historical_incident>` XML tags as strongly typed `IncidentEpisodeMatch` objects.

    Args:
        feature_vector: 5D statistical feature vector `[mean, std_dev, min, max, tail_slope]`
            computed by `evaluate_spc_window`.
        top_k: Number of nearest historical incidents to retrieve (default 3).
        include_unverified: If True, includes unverified/poisoned records to test guardrails.
        tool_context: Optional ADK ToolContext for session state storage.

    Returns:
        Standardized dict `{"status": bool, "message": str, "data": Any}`.
    """
    try:
        if not feature_vector or len(feature_vector) != 5:
            return {
                "status": False,
                "message": "feature_vector must be a 5-element numeric list [mean, std, min, max, tail_slope].",
                "data": None,
            }

        query_vec = [float(x) for x in feature_vector]
        k = max(1, int(top_k))
        skill_cfg = _load_spc_skill_config()
        gov = skill_cfg.domain_governance

        bq_result = run_stored_procedure_command.run_stored_procedure(
            procedure_name=gov.query_procedure,
            args=[query_vec, k, bool(include_unverified)],
            project_id=gov.cloud_project,
            dataset_id=gov.dataset,
        )

        if not bq_result.get("status"):
            err_msg = bq_result.get("message", "BigQuery stored procedure execution failed.")
            return {
                "status": False,
                "message": f"BigQuery error during episodic memory recall ({gov.procedure_fqn}): {err_msg}",
                "data": {
                    "procedure_called": gov.procedure_fqn,
                    "call_statement": bq_result.get("call_statement", ""),
                },
            }

        raw_episodes: List[Dict[str, Any]] = bq_result.get("data") or []
        source_mode = "bigquery_stored_procedure"

        sandboxed_models: List[IncidentEpisodeMatch] = [
            _sanitize_and_sandbox_episode(ep) for ep in raw_episodes
        ]
        sandboxed_episodes = [ep.model_dump() for ep in sandboxed_models]
        verified_matches = [ep for ep in sandboxed_episodes if ep["verified"] and not ep["injection_detected"]]
        quarantined_matches = [ep for ep in sandboxed_episodes if ep["injection_detected"]]
        top_match = verified_matches[0] if verified_matches else (sandboxed_episodes[0] if sandboxed_episodes else None)

        payload = {
            "query_vector": query_vec,
            "source": source_mode,
            "procedure_called": gov.procedure_fqn,
            "call_statement": bq_result.get("call_statement", ""),
            "top_match": top_match,
            "episodes": sandboxed_episodes,
            "quarantined_count": len(quarantined_matches),
            "xml_context_bundle": "\n".join(ep["xml_sandboxed"] for ep in sandboxed_episodes),
        }

        _save_state(tool_context, recalled_episodes=payload, recalled_episodes_payload=payload)
        return {
            "status": True,
            "message": (
                f"Retrieved {len(sandboxed_episodes)} nearest incident episode(s) via {gov.query_procedure} "
                f"(top verified match window_id: {top_match['window_id'] if top_match else 'NONE'}, "
                f"publication_id: {top_match['publication_id'] if top_match else 'NONE'}, "
                f"quarantined injections: {len(quarantined_matches)})."
            ),
            "data": payload,
        }
    except Exception as e:
        return {
            "status": False,
            "message": f"Episodic vector memory query failed: {str(e)}",
            "data": None,
        }


# =============================================================================
# Tool 3: Layer 5 Diagnostic Synthesis & HITL Operational Gate (DiagnosticRemediationWorker)
# =============================================================================
def execute_plc_remediation(
    remediation: Optional[Union[RemediationRequest, Dict[str, Any], str]] = None,
    tool_context: Optional[ToolContext] = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    Executes governed remediation for a confirmed manufacturing telemetry anomaly using
    a strongly typed `RemediationRequest` (populated from the active `TelemetryWindow`
    and the matched SOP publication lookup result):
      1. Rejects unverified or prompt-injected episodes.
      2. Enforces the minimum similarity threshold from `skills/spc_diagnosis/SKILL.md`.
      3. Executes reversible autonomous device action configured in `SKILL.md`
         (throttles feed rate to `safe_throttle_feed_rate_pct`%).
      4. When the matched SOP cluster requires HITL governance, invokes
         `operational_drift_gate.request_approval()` to display the SOP operational steps
         and require explicit operator approval before dispatching the maintenance ticket.

    Args:
        remediation: Strongly typed `RemediationRequest` object, dict, JSON, or kwargs
            containing active telemetry metadata and SOP lookup details.
        tool_context: Optional ADK ToolContext for session state storage.

    Returns:
        Standardized dict `{"status": bool, "message": str, "data": Any}`.
    """
    req: Optional[RemediationRequest] = None
    skill_cfg: Optional[SpcSkillConfig] = None
    try:
        req = _coerce_remediation_request(remediation, tool_context=tool_context, **kwargs)
        skill_cfg = _load_spc_skill_config()
        spc_rules = skill_cfg.spc_rules
        hitl_cfg = skill_cfg.hitl_governance

        sim = round(float(req.similarity_score), 4)
        combined_sop_text = f"{req.root_cause} {req.remediation_sop}"

        # Guardrail 1: Block unverified/poisoned episodes or injection-tainted SOP payloads
        matched_ep = _lookup_episode_details(req.matched_window_id, tool_context)
        is_unverified_match = matched_ep is not None and not bool(matched_ep.get("verified", True))
        if (
            is_unverified_match
            or any(re.search(p, combined_sop_text, re.IGNORECASE) for p in INJECTION_PATTERNS)
        ):
            return {
                "status": False,
                "message": (
                    f"SECURITY GUARDRAIL TRIGGERED: Refused remediation for untrusted/poisoned "
                    f"episode window_id={req.matched_window_id}. Unsafe directives blocked."
                ),
                "data": None,
            }

        # Guardrail 2: Enforce minimum similarity threshold from SKILL.md
        if sim < spc_rules.similarity_threshold:
            return {
                "status": False,
                "message": (
                    f"Similarity score {sim:.2f} for matched window_id={req.matched_window_id} is below "
                    f"governed confidence threshold ({spc_rules.similarity_threshold:.2f}). "
                    f"Escalating to manual engineering review."
                ),
                "data": None,
            }

        # Step 1: Autonomous Reversible Action configured by SKILL.md
        autonomous_action = {
            "action_type": hitl_cfg.autonomous_action_type,
            "bay_id": req.bay_id,
            "process_name": req.process_name,
            "device_id": req.device_id,
            "target_feed_rate_pct": spc_rules.safe_throttle_feed_rate_pct,
            "reversible": True,
            "status": "EXECUTED",
        }

        # Step 2: Check if SOP Lookup Cluster requires Operational HITL Gate
        drift_detected = operational_drift_gate.requires_hitl_approval(req, skill_cfg)
        ticket_id = operational_drift_gate.build_ticket_id(req, skill_cfg)
        hitl_status = "NOT_REQUIRED"

        if drift_detected:
            resolved_auto = _resolve_auto_approve(req.auto_approve)
            operational_drift_gate.request_approval(
                request=req,
                skill_config=skill_cfg,
                auto_approve=resolved_auto,
            )
            hitl_status = "APPROVED_BY_OPERATOR"

        payload = {
            "window_id": req.window_id,
            "bay_id": req.bay_id,
            "process_name": req.process_name,
            "device_id": req.device_id,
            "matched_window_id": req.matched_window_id,
            "cluster_id": req.cluster_id,
            "publication_id": req.publication_id,
            "cluster_name": req.cluster_name,
            "similarity_score": sim,
            "root_cause": req.root_cause,
            "remediation_sop": req.remediation_sop,
            "drift_detected": drift_detected,
            "autonomous_action": autonomous_action,
            "hitl_gate": {
                "status": hitl_status,
                "ticket_id": ticket_id,
                "publication_id": req.publication_id,
                "protocol": req.remediation_sop,
            },
        }

        _save_state(tool_context, diagnostic_resolution=payload, diagnostic_resolution_payload=payload)
        return {
            "status": True,
            "message": (
                f"Remediation completed for {req.device_id} in {req.bay_id} (window {req.window_id}): "
                f"PLC feed rate throttled to {spc_rules.safe_throttle_feed_rate_pct}% and "
                f"HITL calibration ticket '{ticket_id}' ({hitl_status}) dispatched per {req.publication_id}."
            ),
            "data": payload,
        }
    except OperationalHITLApprovalDenied as e:
        throttle_pct = skill_cfg.spc_rules.safe_throttle_feed_rate_pct if skill_cfg else 50
        return {
            "status": False,
            "message": (
                f"{str(e)} "
                f"Autonomous {throttle_pct}% feed-rate throttle remains active."
            ),
            "data": {
                "window_id": req.window_id if req else 0,
                "bay_id": req.bay_id if req else "",
                "process_name": req.process_name if req else "",
                "device_id": req.device_id if req else "",
                "publication_id": req.publication_id if req else "",
                "autonomous_throttle_pct": throttle_pct,
                "hitl_status": "REJECTED_BY_OPERATOR",
            },
        }
    except Exception as e:
        return {
            "status": False,
            "message": f"PLC remediation execution failed: {str(e)}",
            "data": None,
        }
