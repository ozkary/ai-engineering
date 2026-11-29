"""
RAG Agent: Wafer Preparation Process Control (`prepare_wafer`) with Episodic Vector Memory.

Inherits from `SkillAgent` (which extends `SecuredToolAgent`) to enforce:
  - Cryptographic HMAC-SHA256 prompt and skill signature verification (.signed.md)
  - Domain-Driven Design (DDD) skill mounting (`skills/spc_diagnosis/SKILL.md`)
  - Delegation to `build_prepare_wafer_workflow` (`rag_agent/workflows/prepare_wafer.py`)
"""

import os
import sys
from typing import Any, List, Optional
from dotenv import load_dotenv

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ADK_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, ".."))
if ADK_ROOT not in sys.path:
    sys.path.insert(0, ADK_ROOT)

load_dotenv(os.path.join(CURRENT_DIR, ".env"), override=True)

from skill_agent.agent import SkillAgent  # noqa: E402
from rag_agent.telemetry_tools import (  # noqa: E402
    evaluate_spc_window,
    execute_plc_remediation,
    query_incident_episodes,
)
from rag_agent.workflows import build_prepare_wafer_workflow  # noqa: E402


class RagAgent(SkillAgent):
    """
    Enterprise Wafer Process Control RAG Agent extending SkillAgent.
    Inherits prompt loading, signature verification, and skill mounting from BaseAgent/SkillAgent.
    """

    def __init__(
        self,
        skills: Optional[List[str]] = None,
        commands: Optional[List[Any]] = None,
        **kwargs,
    ):
        kwargs.setdefault("name", "rag_agent")
        prompt_path = os.path.join(CURRENT_DIR, "prompts", "rag_agent_instructions.md")
        sig_path = os.path.join(CURRENT_DIR, "prompts", "rag_agent_instructions.signed.md")
        os.environ["SYSTEM_PROMPT_FILE"] = prompt_path
        os.environ["SYSTEM_PROMPT_SIGNATURE_FILE"] = sig_path

        resolved_skills = skills if skills is not None else ["spc_diagnosis"]
        resolved_commands = commands if commands is not None else [
            evaluate_spc_window,
            query_incident_episodes,
            execute_plc_remediation,
        ]

        super().__init__(skills=resolved_skills, commands=resolved_commands, **kwargs)
        self.active_workflow = build_prepare_wafer_workflow(instruction=self.instruction)


# =============================================================================
# CLI and ADK Framework Discovery Instances (`uv run adk run` / `uv run adk web`)
# =============================================================================
rag_agent_instance = RagAgent()
rag_agent = rag_agent_instance.active_workflow
root_agent = rag_agent
