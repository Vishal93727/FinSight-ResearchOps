"""AgentResultValidator: structural and evidential checks on a produced AgentOutput."""
from __future__ import annotations

from finsight.agentic.contracts import AgentContext, AgentDefinition, AgentOutput, EvidenceItem
from finsight.agentic.errors import AgentError, AgentErrorCode


class AgentResultValidator:
    def problems(self, output: AgentOutput, definition: AgentDefinition, context: AgentContext,
                 evidence: tuple[EvidenceItem, ...]) -> list[str]:
        known = {item.evidence_id: item for item in evidence}
        issues: list[str] = []
        if output.agent_id != definition.agent_id:
            issues.append("agent_id does not match the executing agent")
        if output.research_run_id != context.research_run_id or output.execution_id != context.execution_id:
            issues.append("run/execution identifiers do not match the context")
        for index, claim in enumerate(output.factual_claims):
            unknown = [e for e in claim.evidence_ids if e not in known]
            if unknown:
                issues.append(f"factual_claims[{index}] cites unknown evidence {unknown}")
                continue
            cited_sources = {known[e].source_id for e in claim.evidence_ids}
            stray = [s for s in claim.source_ids if s not in cited_sources]
            if stray:
                issues.append(f"factual_claims[{index}] lists sources {stray} that its evidence does not come from")
            if claim.quote and not any(claim.quote in known[e].text for e in claim.evidence_ids):
                issues.append(f"factual_claims[{index}] quote is not verbatim in its cited evidence")
        for index, item in enumerate(output.analytical_interpretations):
            unknown = [e for e in item.basis_evidence_ids if e not in known]
            if unknown:
                issues.append(f"analytical_interpretations[{index}] cites unknown evidence {unknown}")
        for name, ids in (("evidence_ids", output.evidence_ids),):
            unknown = [e for e in ids if e not in known]
            if unknown:
                issues.append(f"{name} contains unknown evidence {unknown}")
        for conflict in output.conflicts:
            unknown = [e for e in conflict.evidence_ids if e not in known]
            if unknown:
                issues.append(f"a conflict cites unknown evidence {unknown}")
        if not output.executive_summary.strip():
            issues.append("executive_summary is empty")
        return issues

    def validate(self, output: AgentOutput, definition: AgentDefinition, context: AgentContext,
                 evidence: tuple[EvidenceItem, ...]) -> None:
        issues = self.problems(output, definition, context, evidence)
        if issues:
            raise AgentError(AgentErrorCode.OUTPUT_VALIDATION_FAILED, "; ".join(issues), retryable=True)
