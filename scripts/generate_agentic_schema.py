"""Generates ORM models and the Alembic migration for the agentic tables from ONE spec, so they cannot drift.

    python scripts/generate_agentic_schema.py

Writes src/finsight/agentic/models.py and migrations/versions/0010_agentic_research_platform.py.
The generated files are committed; re-run only when the spec below changes (and then add a NEW migration instead
of editing 0010 once it has been applied anywhere).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USER = ("users.id", "CASCADE")
USER_NULL = ("users.id", "SET NULL")

# column: (name, type, options)  type: s<N> | text | json | float | int | bool | dt | date
# options: pk, null, idx, uniq, fk=(target, ondelete), default=<python expr string>
ID = ("id", "s36", {"pk": True, "default": "new_id"})
CREATED = ("created_at", "dt", {"default": "now"})

TABLES: dict[str, dict] = {
    "agentic_research_runs": {"cls": "AgenticResearchRun", "cols": [
        ID, ("user_id", "s36", {"fk": USER, "idx": True}), ("status", "s32", {"idx": True}), ("research_depth", "s40", {}), ("ticker", "s16", {"null": True, "idx": True}),
        ("research_question", "text", {}), ("request", "json", {}), ("data_cutoff", "dt", {}), ("autonomy_level", "int", {"default": "1"}),
        ("cost_usd", "float", {"default": "0.0"}), ("cost_limit_usd", "float", {"null": True}), ("warnings", "json", {"default": "list"}),
        ("missing_data", "json", {"default": "list"}), ("flags", "json", {"default": "dict"}), ("errors", "json", {"default": "list"}),
        ("report_id", "s64", {"null": True}), ("job_id", "s36", {"null": True, "idx": True}), ("cancel_requested", "bool", {"default": "False"}),
        ("idempotency_key", "s128", {"null": True}), CREATED, ("updated_at", "dt", {"default": "now"}), ("completed_at", "dt", {"null": True})],
        "extra": ["UniqueConstraint('user_id', 'idempotency_key', name='uq_agentic_run_owner_idempotency')", "Index('ix_agentic_run_user_created', 'user_id', 'created_at')"]},
    "agentic_node_runs": {"cls": "AgenticNodeRun", "cols": [
        ID, ("run_id", "s36", {"fk": ("agentic_research_runs.id", "CASCADE"), "idx": True}), ("node", "s80", {}), ("outcome", "s24", {}), ("message", "text", {"default": "''"}),
        ("attempts", "int", {"default": "0"}), ("started_at", "dt", {}), ("finished_at", "dt", {})],
        "extra": ["UniqueConstraint('run_id', 'node', name='uq_agentic_node_run')"]},
    "agentic_agent_settings": {"cls": "AgenticAgentSetting", "cols": [
        ("agent_id", "s64", {"pk": True}), ("enabled", "bool", {"default": "False"}), ("active_prompt_version", "s32", {"null": True}),
        ("updated_by", "s36", {"fk": USER_NULL, "null": True}), ("updated_at", "dt", {"default": "now"})]},
    "agentic_prompt_versions": {"cls": "AgenticPromptVersion", "cols": [
        ID, ("agent_id", "s64", {"idx": True}), ("prompt_id", "s80", {}), ("prompt_version", "s32", {}), ("system_instruction", "text", {}),
        ("output_schema_version", "s32", {}), ("permitted_tool_list", "json", {"default": "list"}), ("prohibited_actions", "json", {"default": "list"}),
        ("release_status", "s24", {}), ("effective_timestamp", "dt", {}), ("change_note", "text", {"default": "''"}),
        ("created_by", "s36", {"fk": USER_NULL, "null": True}), CREATED],
        "extra": ["UniqueConstraint('agent_id', 'prompt_version', name='uq_agentic_prompt_version')"]},
    "agentic_agent_executions": {"cls": "AgenticAgentExecution", "cols": [
        ("id", "s36", {"pk": True}), ("run_id", "s36", {"fk": ("agentic_research_runs.id", "CASCADE"), "idx": True}), ("agent_id", "s64", {"idx": True}),
        ("prompt_version", "s32", {}), ("status", "s24", {}), ("attempts", "int", {"default": "0"}), ("iterations", "int", {"default": "0"}),
        ("error_code", "s64", {"null": True}), ("error_message", "text", {"null": True}), ("input_tokens", "int", {"default": "0"}), ("output_tokens", "int", {"default": "0"}),
        ("cost_usd", "float", {"null": True}), ("duration_seconds", "float", {"default": "0.0"}), ("injection_findings", "json", {"default": "list"}),
        ("started_at", "dt", {}), ("finished_at", "dt", {})]},
    "agentic_tool_calls": {"cls": "AgenticToolCall", "cols": [
        ID, ("execution_id", "s36", {"fk": ("agentic_agent_executions.id", "CASCADE"), "idx": True}), ("agent_id", "s64", {}), ("tool", "s80", {"idx": True}),
        ("arguments", "json", {"default": "dict"}), ("ok", "bool", {}), ("error_code", "s64", {"null": True}), ("duration_seconds", "float", {"default": "0.0"}),
        ("result_summary", "text", {"null": True}), CREATED]},
    "agentic_evidence_items": {"cls": "AgenticEvidenceItem", "cols": [
        ID, ("evidence_id", "s64", {}), ("run_id", "s36", {"fk": ("agentic_research_runs.id", "CASCADE"), "idx": True}), ("source_id", "s80", {}), ("chunk_id", "s120", {"null": True}),
        ("title", "s300", {"null": True}), ("url", "s1000", {"null": True}), ("provider", "s80", {"null": True}), ("kind", "s40", {"null": True}),
        ("source_tier", "int", {"null": True}), ("published_at", "s40", {"null": True}), ("text", "text", {}), ("text_sha256", "s64", {}),
        ("score", "float", {"null": True}), ("verified", "bool", {"default": "False"}), CREATED],
        "extra": ["UniqueConstraint('run_id', 'evidence_id', name='uq_agentic_evidence_run_evidence')"]},
    "agentic_reports": {"cls": "AgenticReport", "cols": [
        ID, ("run_id", "s36", {"fk": ("agentic_research_runs.id", "CASCADE"), "idx": True}), ("version", "int", {}), ("status", "s32", {}), ("report", "json", {}), CREATED],
        "extra": ["UniqueConstraint('run_id', 'version', name='uq_agentic_report_version')"]},
    "agentic_human_decisions": {"cls": "AgenticHumanDecision", "cols": [
        ID, ("run_id", "s36", {"fk": ("agentic_research_runs.id", "CASCADE"), "idx": True}), ("decision", "s16", {}), ("comment", "text", {"default": "''"}),
        ("reviewer_id", "s36", {"fk": USER}), CREATED]},
    "agentic_monitoring_subscriptions": {"cls": "AgenticMonitoringSubscription", "cols": [
        ID, ("run_id", "s36", {"fk": ("agentic_research_runs.id", "SET NULL"), "null": True, "idx": True}), ("user_id", "s36", {"fk": USER, "idx": True}),
        ("subject", "s64", {"idx": True}), ("monitors", "json", {"default": "list"}), ("active", "bool", {"default": "True"}),
        ("last_checked_at", "dt", {"null": True}), CREATED]},
    "agentic_monitoring_alerts": {"cls": "AgenticMonitoringAlert", "cols": [
        ID, ("subscription_id", "s36", {"fk": ("agentic_monitoring_subscriptions.id", "CASCADE"), "idx": True}), ("kind", "s40", {"idx": True}),
        ("severity", "s16", {}), ("message", "text", {}), ("payload", "json", {"default": "dict"}), ("dedupe_key", "s128", {"null": True}),
        ("acknowledged", "bool", {"default": "False"}), CREATED],
        "extra": ["UniqueConstraint('subscription_id', 'dedupe_key', name='uq_agentic_alert_dedupe')"]},
    "agentic_market_quotes": {"cls": "AgenticMarketQuote", "cols": [
        ID, ("symbol", "s32", {"idx": True}), ("price", "float", {}), ("as_of", "dt", {}), ("resolution", "s24", {}), ("provider", "s40", {}),
        ("previous_close", "float", {"null": True}), ("volume", "float", {"null": True}), ("currency", "s8", {"default": "'USD'"}),
        ("fetched_at", "dt", {"default": "now"}), ("usable_for_paper_pricing", "bool", {"default": "False"}), ("quality_issue", "s200", {"null": True})],
        "extra": ["Index('ix_agentic_quote_symbol_asof', 'symbol', 'as_of')"]},
    "agentic_observations": {"cls": "AgenticObservation", "cols": [
        ID, ("subject", "s80", {"idx": True}), ("field", "s60", {}), ("value_num", "float", {"null": True}), ("value_text", "text", {"null": True}),
        ("event_time", "dt", {}), ("source_published_at", "dt", {"null": True}), ("first_available_at", "dt", {}), ("vintage", "s40", {"null": True}),
        ("source", "s60", {}), ("source_url", "s1000", {"null": True}), ("currency", "s16", {"null": True}), ("adjusted", "bool", {"default": "False"}),
        ("revision_of", "s64", {"null": True}), ("content_hash", "s64", {"uniq": True})],
        "extra": ["Index('ix_agentic_obs_pit', 'subject', 'field', 'event_time', 'first_available_at')"]},
    "agentic_news_items": {"cls": "AgenticNewsItem", "cols": [
        ID, ("url_hash", "s64", {"uniq": True}), ("title", "s500", {}), ("url", "s1000", {}), ("source", "s200", {"default": "''"}), ("published_at", "dt", {"idx": True}),
        ("summary", "text", {"default": "''"}), ("provider", "s60", {}), ("sentiment", "float", {"null": True}), ("event_labels", "json", {"default": "list"}),
        ("subject", "s64", {"null": True, "idx": True}), ("fetched_at", "dt", {"default": "now"})]},
    "agentic_source_registry": {"cls": "AgenticSource", "cols": [
        ("key", "s200", {"pk": True}), ("tier", "int", {}), ("description", "s200", {}), ("allowed", "bool", {"default": "True"}), ("notes", "text", {"default": "''"}),
        ("updated_by", "s36", {"fk": USER_NULL, "null": True}), ("updated_at", "dt", {"default": "now"})]},
    "agentic_settings": {"cls": "AgenticSetting", "cols": [
        ("key", "s80", {"pk": True}), ("value", "json", {}), ("updated_by", "s36", {"fk": USER_NULL, "null": True}), ("updated_at", "dt", {"default": "now"})]},
    "agentic_autonomy_audit": {"cls": "AgenticAutonomyAudit", "cols": [
        ID, ("previous_level", "int", {}), ("new_level", "int", {}), ("actor_id", "s36", {"fk": USER_NULL, "null": True}), ("actor_roles", "json", {"default": "list"}),
        ("reason", "text", {}), ("digest", "s64", {}), CREATED]},
    "agentic_schedules": {"cls": "AgenticSchedule", "cols": [
        ID, ("name", "s120", {}), ("kind", "s40", {"idx": True}), ("interval_minutes", "int", {}), ("enabled", "bool", {"default": "False"}), ("config", "json", {"default": "dict"}),
        ("last_run_at", "dt", {"null": True}), ("last_status", "s24", {"null": True}), ("last_message", "text", {"null": True}),
        ("created_by", "s36", {"fk": USER}), CREATED]},
    "agentic_watchlists": {"cls": "AgenticWatchlist", "cols": [
        ID, ("user_id", "s36", {"fk": USER, "idx": True}), ("name", "s120", {}), ("symbols", "json", {"default": "list"}), CREATED],
        "extra": ["UniqueConstraint('user_id', 'name', name='uq_agentic_watchlist_name')"]},
    "agentic_paper_proposals": {"cls": "AgenticPaperProposal", "cols": [
        ID, ("run_id", "s36", {"fk": ("agentic_research_runs.id", "SET NULL"), "null": True, "idx": True}),
        ("account_id", "s36", {"fk": ("paper_accounts.id", "CASCADE"), "null": True, "idx": True}), ("symbol", "s32", {"idx": True}), ("side", "s8", {}),
        ("quantity", "float", {}), ("reference_price", "float", {}), ("quote_time", "dt", {}), ("status", "s24", {"idx": True}), ("risk_preview", "json", {"default": "dict"}),
        ("created_by", "s36", {"fk": USER}), ("decided_by", "s36", {"fk": USER_NULL, "null": True}), ("decided_at", "dt", {"null": True}), CREATED]},
    "agentic_paper_marks": {"cls": "AgenticPaperMark", "cols": [
        ID, ("paper_account_id", "s36", {"fk": ("paper_accounts.id", "CASCADE"), "idx": True}), ("as_of", "dt", {}), ("market_value", "float", {}), ("cash", "float", {}),
        ("equity", "float", {}), ("positions", "json", {"default": "list"}), ("skipped", "json", {"default": "list"}), CREATED]},
    "agentic_eval_results": {"cls": "AgenticEvalResult", "cols": [
        ID, ("suite", "s80", {"idx": True}), ("case_id", "s80", {}), ("passed", "bool", {}), ("details", "json", {"default": "dict"}), ("code_version", "s40", {"null": True}),
        ("run_by", "s36", {"fk": USER_NULL, "null": True}), CREATED]},
    "agentic_notifications": {"cls": "AgenticNotification", "cols": [
        ID, ("user_id", "s36", {"fk": USER, "idx": True}), ("kind", "s40", {}), ("title", "s200", {}), ("body", "text", {"default": "''"}), ("link", "s300", {"null": True}),
        ("read", "bool", {"default": "False"}), CREATED]},
}

SA = {"text": "sa.Text()", "json": "sa.JSON()", "float": "sa.Float()", "int": "sa.Integer()", "bool": "sa.Boolean()", "dt": "sa.DateTime(timezone=True)", "date": "sa.Date()"}
ORM = {"text": ("str", "Text"), "json": ("dict", "JSON"), "float": ("float", "Float"), "int": ("int", "Integer"), "bool": ("bool", "Boolean"), "dt": ("datetime", "DateTime(timezone=True)")}
DEFAULTS = {"new_id": "new_id", "now": "_now", "list": "list", "dict": "dict"}


def sa_type(t: str) -> str:
    return f"sa.String({t[1:]})" if t[0] == "s" and t[1:].isdigit() else SA[t]


def orm_type(t: str, name: str) -> tuple[str, str]:
    if t[0] == "s" and t[1:].isdigit():
        return "str", f"String({t[1:]})"
    py, sat = ORM[t]
    if t == "json" and name in ("monitors", "symbols", "warnings", "missing_data", "errors", "permitted_tool_list", "prohibited_actions", "injection_findings", "actor_roles", "positions", "skipped", "event_labels"):
        py = "list"
    return py, sat


def gen_models() -> str:
    out = ['"""GENERATED by scripts/generate_agentic_schema.py. Do not edit by hand; change the spec and regenerate."""',
           "from datetime import UTC, datetime",
           "from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint",
           "from sqlalchemy.orm import Mapped, mapped_column",
           "from finsight.infrastructure.database.base import Base",
           "from finsight.infrastructure.database.mixins import new_id", "", "",
           "def _now() -> datetime:", "    return datetime.now(UTC)", "", ""]
    names = []
    for table, spec in TABLES.items():
        names.append(spec["cls"])
        out += [f"class {spec['cls']}(Base):", f'    __tablename__ = "{table}"']
        for name, t, o in spec["cols"]:
            py, sat = orm_type(t, name)
            args = [sat]
            if "fk" in o:
                args.append(f'ForeignKey("{o["fk"][0]}", ondelete="{o["fk"][1]}")')
            if o.get("pk"):
                args.append("primary_key=True")
            if o.get("idx"):
                args.append("index=True")
            if o.get("uniq"):
                args.append("unique=True")
            if o.get("default") and not o.get("null"):
                d = o["default"]
                args.append(f"default={DEFAULTS.get(d, d)}")
            if o.get("null"):
                args.append("nullable=True")
                py += " | None"
            out.append(f"    {name}: Mapped[{py}] = mapped_column({', '.join(args)})")
        if spec.get("extra"):
            out.append("    __table_args__ = (" + ", ".join(spec["extra"]) + ",)")
        out += ["", ""]
    out.append("AGENTIC_MODELS = (" + ", ".join(names) + ",)")
    return "\n".join(out) + "\n"


def gen_migration() -> str:
    out = ['"""GENERATED by scripts/generate_agentic_schema.py: agentic research platform tables (no existing table is modified)."""',
           "from alembic import op", "import sqlalchemy as sa", "",
           'revision = "0010_agentic_research_platform"', 'down_revision = "0009_phase5_outcome_lineage"', "branch_labels = None", "depends_on = None", "", "",
           "def upgrade() -> None:"]
    index_ops: list[str] = []
    for table, spec in TABLES.items():
        out.append(f'    op.create_table(\n        "{table}",')
        for name, t, o in spec["cols"]:
            args = [f'"{name}"', sa_type(t)]
            if "fk" in o:
                args.append(f'sa.ForeignKey("{o["fk"][0]}", ondelete="{o["fk"][1]}")')
            if o.get("pk"):
                args.append("primary_key=True")
            args.append("nullable=" + ("True" if o.get("null") else "False")) if not o.get("pk") else None
            if o.get("uniq"):
                args.append("unique=True")
            out.append(f"        sa.Column({', '.join(args)}),")
            if o.get("idx"):
                index_ops.append(f'    op.create_index("ix_{table}_{name}", "{table}", ["{name}"])')
        for ex in spec.get("extra", []):
            if ex.startswith("UniqueConstraint"):
                inner = ex[len("UniqueConstraint("):-1]
                out.append(f"        sa.UniqueConstraint({inner}),")
            else:
                inner = ex[len("Index("):-1]
                nm, *cols = [c.strip() for c in inner.split(",")]
                index_ops.append(f"    op.create_index({nm}, \"{table}\", [{', '.join(cols)}])")
        out.append("    )")
    out += index_ops, ""
    out = [x for part in out for x in (part if isinstance(part, list) else [part])]
    out += ["", "def downgrade() -> None:"]
    for table in reversed(list(TABLES)):
        out.append(f'    op.drop_table("{table}")')
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    (ROOT / "src/finsight/agentic/models.py").write_text(gen_models())
    (ROOT / "migrations/versions/0010_agentic_research_platform.py").write_text(gen_migration())
    print("generated", len(TABLES), "tables")
