"""
Operational Calibration & Process Drift HITL Gate (`OperationalDriftGate`).

Dedicated Human-in-the-Loop (HITL) guardrail for cleanroom manufacturing operations.
Unlike `skill_agent/hook_binder.py` (which is tailored for warehouse schema drift),
this class contains zero hardcoded operational strings or thresholds:
  - Operational steps, gate title, warning banner, and prompts are loaded from
    `skills/spc_diagnosis/SKILL.md` (`SpcSkillConfig`).
  - Incident diagnosis, failure cluster classification, and governed SOP steps
    come directly from the RAG SOP lookup results (`RemediationRequest`).
"""

import sys
from typing import Callable, List, Optional, Set
from rag_agent.models import RemediationRequest, SpcSkillConfig


class OperationalHITLApprovalDenied(Exception):
    """Raised when an operator rejects a physical device recalibration or maintenance action."""

    pass


class OperationalDriftGate:
    """
    Manages Human-in-the-Loop (HITL) operator review for physical cleanroom
    equipment calibration and remediation actions.
    """

    def __init__(
        self,
        approval_handler: Optional[Callable[[RemediationRequest], bool]] = None,
    ):
        self.approval_handler = approval_handler
        self.approved_tickets: Set[str] = set()

    def build_ticket_id(self, request: RemediationRequest, skill_config: SpcSkillConfig) -> str:
        """Builds the standardized maintenance ticket identifier using the skill's ticket prefix."""
        prefix = skill_config.hitl_governance.ticket_prefix
        return f"{prefix}-{request.window_id}-{request.device_id}"

    def requires_hitl_approval(self, request: RemediationRequest, skill_config: SpcSkillConfig) -> bool:
        """
        Determines whether the matched cluster requires HITL operator approval
        strictly based on `hitl_governance.hitl_required_clusters` in `SKILL.md`.
        """
        required_clusters = set(skill_config.hitl_governance.hitl_required_clusters)
        return bool(request.cluster_id and request.cluster_id in required_clusters)

    def format_operational_drift_preview(
        self,
        request: RemediationRequest,
        skill_config: SpcSkillConfig,
        ticket_id: str,
    ) -> str:
        """
        Renders the operator review banner dynamically from `SpcSkillConfig` (loaded from SKILL.md)
        and `RemediationRequest` (populated from the SOP lookup results).
        """
        hitl_cfg = skill_config.hitl_governance
        spc_cfg = skill_config.spc_rules
        material = request.material or skill_config.manufacturing_hierarchy.material

        sop_steps: List[str] = [
            step.strip()
            for step in request.remediation_sop.split(".")
            if step.strip()
        ]

        lines = [
            "=" * 72,
            f"🛡️  [HITL OPERATIONAL GATE] {hitl_cfg.gate_title}",
            "=" * 72,
            f"Bounded Context:  {skill_config.bounded_context} ({skill_config.name} v{skill_config.version})",
            f"Active Window:    {request.window_id}  |  Matched Episode: {request.matched_window_id} ({request.similarity_score * 100:.1f}%)",
            f"Hierarchy:        {request.bay_id} -> {request.process_name} -> {request.device_id} ({material})",
            f"Failure Cluster:  {request.cluster_id} ({request.cluster_name})",
            f"SOP Publication:  {request.publication_id}",
            f"SPC Baseline:     nominal={spc_cfg.nominal_mean}, LCL={spc_cfg.lcl}, UCL={spc_cfg.ucl}, run_limit={spc_cfg.run_limit}",
            "",
            "Diagnosed Root Cause (from SOP Publication Lookup):",
            f"  • {request.root_cause}",
            "",
            f"Operational Steps (from {request.publication_id} & Skill Governance):",
            f"  • [{hitl_cfg.autonomous_action_type}] Feed rate throttled to {spc_cfg.safe_throttle_feed_rate_pct}% [EXECUTED]",
        ]

        for step in sop_steps:
            lines.append(f"  • {step}.")

        lines.extend([
            "",
            f"Pending Maintenance Ticket: {ticket_id}",
            "=" * 72,
            f"⚠️  WARNING: {hitl_cfg.warning_banner}",
            "=" * 72,
        ])
        return "\n".join(lines)

    def request_approval(
        self,
        request: RemediationRequest,
        skill_config: SpcSkillConfig,
        auto_approve: bool = False,
    ) -> str:
        """
        Displays the skill- and SOP-driven operational drift preview and pauses
        for explicit human operator confirmation before dispatching the ticket.
        """
        ticket_id = self.build_ticket_id(request, skill_config)
        preview = self.format_operational_drift_preview(request, skill_config, ticket_id)
        print(preview)

        if self.approval_handler is not None:
            approved = self.approval_handler(request)
            if not approved:
                raise OperationalHITLApprovalDenied(skill_config.hitl_governance.rejection_message)
            print(f"✅ [HITL] Operational ticket '{ticket_id}' approved by handler.")
            self.approved_tickets.add(ticket_id)
            return ticket_id

        if auto_approve:
            print(f"⏩ [HITL] Auto-approval enabled. Dispatching ticket '{ticket_id}'.")
            self.approved_tickets.add(ticket_id)
            return ticket_id

        try:
            sys.stdout.write(f"👉 {skill_config.hitl_governance.approval_prompt}")
            sys.stdout.flush()
            response = sys.stdin.readline().strip().lower()
            if response in ("yes", "y"):
                print(f"✅ [HITL] Approved by operator. Dispatching ticket '{ticket_id}'.")
                self.approved_tickets.add(ticket_id)
                return ticket_id
            print("🛑 [HITL] Rejected by operator. Aborting physical recalibration.")
            raise OperationalHITLApprovalDenied(
                f"{skill_config.hitl_governance.rejection_message} (Operator response: '{response}')"
            )
        except (KeyboardInterrupt, EOFError):
            print("\n🛑 [HITL] Approval prompt interrupted. Halting.")
            raise OperationalHITLApprovalDenied(skill_config.hitl_governance.rejection_message)


operational_drift_gate = OperationalDriftGate()
