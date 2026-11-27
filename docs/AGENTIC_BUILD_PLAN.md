# Agentic build plan and verification matrix (Parts 24–36)

Status date: 2026-11-27. This file says what exists, how it is connected, and what has actually been verified.
**Nothing is marked LIVE_VERIFIED.** The build environment had no network, no API keys, and no FastAPI/SQLAlchemy/Celery/Redis/LangGraph runtime.
Code that needs those was written and syntax/lint checked, then labelled `IMPLEMENTED_UNTESTED` below. Run the checks in section 7 on your machine.

## 1. Design decisions

- **Own graph engine, LangGraph-compatible shape.** `src/finsight/agentic/graph.py` is an executable 29-node workflow with parallel collection, conditional
  branches, a checkpoint after each stage, resume and cancellation. It does not import `langgraph`; binding to LangGraph's native checkpointer is a separate, unclaimed step.
- **Provider-neutral agent protocol.** An agent replies with JSON (`tool` or `final`). `AnthropicMessagesProvider` is the first adapter; any model that emits JSON can implement `LLMProvider`.
- **Works without any LLM key.** Collection, evidence storage, verification, the rule-based thesis, deterministic risk, report and human review all run without a model.
  With no key the `parallel_specialist_analysis` node reports UNAVAILABLE. Nothing is fabricated to fill it.
- **Deny by default.** All 16 agents start disabled. Each agent has an exact tool allowlist, checked before every call (refused calls still count against the budget).
  Privileged tools (`submit_paper_order`, `approve_hypothesis`, `promote_model`, `change_risk_threshold`, `change_autonomy_level`, `create_financial_transaction`) are on no allowlist.
  The orchestrator and scheduler are not LLM agents and have no tools.
- **No synthetic data on the live screen.** A missing key or provider outage returns `NOT_CONFIGURED`/`UNAVAILABLE` (HTTP 503), never demo prices.
  Offline fixtures live in `evalkit.py` and are used only by tests and the evaluation suite.
- **Point-in-time.** Every observation carries `event_time`, `source_published_at`, `first_available_at`; `as_of()` hides data first available after the cutoff. SEC facts use the filing date, FRED uses ALFRED vintages.
- **Untrusted text.** Tool results and evidence are scanned and wrapped as untrusted data. Instructions inside them are never followed.
- **No chain-of-thought.** Only structured outputs, tool names, token counts and status are stored or returned.
- **Autonomy** defaults to Level 1. Only an ADMIN human can change it (audited). Level 3 only creates PENDING paper proposals, never orders; the scheduler has no order port.
- **Honest heuristics.** `lexical_overlap_v1` (claim support is lexical, not semantic entailment), `keyword_rule_v1`, `regex_v1`, `descriptive_technical_v1`; default embeddings are hashed lexical features.

## 2. Milestones

| # | Milestone | Status |
|---|---|---|
| M1 | Runtime core: contracts, tool registry/allowlists, prompts, injection guard, LLM adapter, executor, validator, run state, 29-node graph, autonomy | Done, unit tested |
| M2 | Persistence: migration `0010` (23 tables), ORM models generated from one spec, DB checkpoint/run/evidence/report/audit/monitoring stores, platform gateway | Written; **not run** (no SQLAlchemy/Alembic here) |
| M3 | REST + SSE routes (section 5) with roles, ownership, audit records | Written, lint clean; **not run** |
| M4 | Market data: Alpha Vantage + Polygon with failover, quote validation, bar quality checks | Written, unit tested with mocked HTTP |
| M5 | News (Alpha Vantage + GDELT), SEC EDGAR (filings, XBRL, 8-K), FRED/ALFRED, earnings calendar, corporate actions | Written, unit tested with mocked HTTP |
| M6 | Tool implementations | 96 of 111 declared tools are implemented, 2 more need a Polygon key (section 4) |
| M7 | Celery tasks, beat tick (no-op unless enabled **and** Level 2+), scheduled jobs, mark-to-market from validated quotes only | Written, lint clean; **not run** |
| M8 | Frontend: Agentic Research, Live Market Data, Agent Control (section 6) | Written; bundles; rendered against a mock API (screenshots only) |
| M9 | Evaluation suite: 9 offline cases through the real pipeline, stored results, API and UI | Done, unit tested |
| M10 | Compose `beat` service, `.env.example`, docs. Live verification and LangGraph-native binding | Compose/env written; live verification is yours |

## 3. Entity mapping (Part 29)

Existing tables are reused: `research_workflow_checkpoints` (run checkpoints), `job_records`, `audit_events`, `roles`, `paper_accounts`/`paper_positions` (mark price only), `prediction_outcomes` (read only), `sec_company_records`.
Migration `0010_agentic_research_platform` (down-revision `0009_phase5_outcome_lineage`; historical migrations untouched) adds:

| Table | Holds |
|---|---|
| agentic_research_runs / agentic_node_runs | request, status, cutoff, cost; one row per executed node |
| agentic_agent_settings / agentic_prompt_versions | admin enable flags; versioned prompts |
| agentic_agent_executions / agentic_tool_calls | per-agent status, tokens, cost, injection findings; tool name, ok, error code (no arguments' secrets, no reasoning) |
| agentic_evidence_items | text, URL, provider, source tier, publish time, SHA-256, score, verified flag |
| agentic_reports / agentic_human_decisions | versioned reports; approve/reject with comment |
| agentic_monitoring_subscriptions / agentic_monitoring_alerts | what to watch; deduplicated alerts |
| agentic_market_quotes / agentic_observations | validated quotes; point-in-time observations |
| agentic_news_items / agentic_source_registry | normalised news; source tier registry |
| agentic_settings / agentic_autonomy_audit | autonomy level; hashed change history |
| agentic_schedules / agentic_watchlists | scheduled jobs; watchlists |
| agentic_paper_proposals / agentic_paper_marks | PENDING proposals (never orders); mark-to-market snapshots |
| agentic_eval_results / agentic_notifications | evaluation results; in-app notifications |

## 4. Tools

111 distinct tools are declared across the 16 allowlists.
- Implemented without a database: 69 (market, news, SEC, FRED, earnings, analytics, evidence, report, plus `calculate_drawdown`, `calculate_transaction_costs`, `compare_benchmark`, `inspect_liquidity`).
- Implemented through the platform gateway (needs the database): 27 (feature, experiment, risk, governance, paper, outcome, drift lookups).
- Conditional: `get_dividend_events`, `get_corporate_actions` need `POLYGON_API_KEY`.
- **NOT_IMPLEMENTED (13):** `run_backtest`, `evaluate_walk_forward`, `compare_baselines`, `run_parameter_sensitivity`, `select_model_candidates`, `execute_training_job`, `record_mlflow_run`,
  `inspect_feature_importance`, `get_experiment_data`, `get_strategy_config`, `create_promotion_request`, `create_rollback_proposal`, `save_report_version`.
  They exist as declared allowlist entries; calling one returns `TOOL_NOT_IMPLEMENTED`. Use the Experiment Lab and Strategy pages for those capabilities today; wiring them to agents is the next step.

## 5. API (53 routes added; all under `/api/v1`)

| Method | Path |
|---|---|
| GET | `/api/v1/agentic/status` |
| POST | `/api/v1/agentic/runs` |
| GET | `/api/v1/agentic/runs` |
| GET | `/api/v1/agentic/runs/{run_id}` |
| GET | `/api/v1/agentic/runs/{run_id}/events` |
| POST | `/api/v1/agentic/runs/{run_id}/cancel` |
| POST | `/api/v1/agentic/runs/{run_id}/resume` |
| POST | `/api/v1/agentic/runs/{run_id}/decision` |
| GET | `/api/v1/agentic/runs/{run_id}/report` |
| GET | `/api/v1/agentic/runs/{run_id}/report/versions` |
| GET | `/api/v1/agentic/runs/{run_id}/evidence` |
| GET | `/api/v1/agentic/runs/{run_id}/executions` |
| GET | `/api/v1/agentic/autonomy` |
| PUT | `/api/v1/agentic/autonomy` |
| GET | `/api/v1/agentic/paper-proposals` |
| POST | `/api/v1/agentic/paper-proposals/{proposal_id}/decision` |
| GET | `/api/v1/agentic/watchlists` |
| POST | `/api/v1/agentic/watchlists` |
| DELETE | `/api/v1/agentic/watchlists/{watchlist_id}` |
| GET | `/api/v1/agentic/notifications` |
| POST | `/api/v1/agentic/notifications/{notification_id}/read` |
| GET | `/api/v1/agentic/evaluation/cases` |
| POST | `/api/v1/agentic/evaluation/run` |
| GET | `/api/v1/agentic/evaluation/results` |
| GET | `/api/v1/agentic/usage` |
| GET | `/api/v1/agents` |
| GET | `/api/v1/agents/{agent_id}` |
| GET | `/api/v1/agents/{agent_id}/prompts` |
| PUT | `/api/v1/agents/{agent_id}/enabled` |
| GET | `/api/v1/agents/{agent_id}/executions` |
| GET | `/api/v1/market-data/health` |
| GET | `/api/v1/market-data/quote/{symbol}` |
| GET | `/api/v1/market-data/bars/{symbol}` |
| GET | `/api/v1/market-data/status` |
| GET | `/api/v1/market-data/indicators/{symbol}` |
| GET | `/api/v1/news/{symbol}` |
| GET | `/api/v1/companies/{symbol}` |
| GET | `/api/v1/companies/{symbol}/fundamentals` |
| GET | `/api/v1/companies/{symbol}/earnings` |
| GET | `/api/v1/macro/series/{series_id}` |
| GET | `/api/v1/macro/yields` |
| GET | `/api/v1/macro/calendar` |
| GET | `/api/v1/outcomes/market-outcome` |
| GET | `/api/v1/monitoring/subscriptions` |
| POST | `/api/v1/monitoring/subscriptions` |
| DELETE | `/api/v1/monitoring/subscriptions/{subscription_id}` |
| GET | `/api/v1/monitoring/alerts` |
| POST | `/api/v1/monitoring/alerts/{alert_id}/acknowledge` |
| GET | `/api/v1/automation/schedules` |
| POST | `/api/v1/automation/schedules` |
| PATCH | `/api/v1/automation/schedules/{schedule_id}` |
| DELETE | `/api/v1/automation/schedules/{schedule_id}` |
| POST | `/api/v1/automation/schedules/{schedule_id}/run-now` |

Access: ADMIN/RESEARCH_ANALYST/QUANT_RESEARCHER start runs; all roles read; only ADMIN changes autonomy and agent enablement; ADMIN/QUANT_RESEARCHER manage schedules; ADMIN/PORTFOLIO_ANALYST decide paper proposals.
`/agentic/runs/{id}/events` is Server-Sent Events carrying node names, outcomes and short status messages only.

## 6. Frontend functions and their endpoints

Submit research (`POST /agentic/runs`) · progress with SSE · cancel · resume · human review · report · evidence/provenance · agent executions and cost · agent registry · agent prompts · enable/disable agents ·
autonomy level and history · live quote and bars · indicators · provider health · news · company filings · fundamentals · macro series and yields · outcome check · watchlists · monitoring subscriptions and alerts ·
schedules · paper proposals · evaluation · usage · notifications. Every one reads from an endpoint above; none contains placeholder data.

## 7. Verification matrix

Statuses: NOT_IMPLEMENTED, IMPLEMENTED_UNTESTED, UNIT_TESTED, INTEGRATION_TESTED, LIVE_VERIFIED, BLOCKED.

| Component | Status | Evidence / what is missing |
|---|---|---|
| Agent runtime, allowlists, validator, injection guard | UNIT_TESTED | `tests/unit/agentic` (107 tests) |
| 29-node graph, checkpoint/resume, cancel | UNIT_TESTED | in-memory store; DB store untested |
| Pipeline end to end (all nodes, human pause/resume, no-key degradation, failure modes) | UNIT_TESTED | scripted provider fixtures, not live |
| Claude API adapter | UNIT_TESTED | HTTP mocked; no live call made |
| Market data (Alpha Vantage, Polygon), news (Alpha Vantage, GDELT), SEC EDGAR, FRED/ALFRED, earnings | UNIT_TESTED | mocked HTTP; **LIVE_VERIFIED: no** (needs your keys) |
| Point-in-time and data-cutoff clamping | UNIT_TESTED | |
| Evaluation suite (9 cases) | UNIT_TESTED | offline fixtures only |
| Scheduler logic (due, validation, quote validation, mark-to-market maths, monitoring checks) | UNIT_TESTED | pure functions |
| Claim-excerpt fix (verify against full chunk) | UNIT_TESTED | `tests/unit/test_claim_check_uses_full_chunk.py`; the suite's other research tests need FastAPI and were not run |
| Migration `0010` | IMPLEMENTED_UNTESTED | generated from the same spec as the ORM models; run `alembic upgrade head` |
| DB stores and platform gateway | IMPLEMENTED_UNTESTED | |
| REST + SSE API | IMPLEMENTED_UNTESTED | `backend/tests/test_agentic_api.py` is written for your environment |
| Celery tasks, beat tick, scheduled jobs, mark-to-market writes | IMPLEMENTED_UNTESTED | |
| Frontend pages | IMPLEMENTED_UNTESTED | bundled and rendered against a mock; not run against the real API; type-checked only against stubs |
| LangGraph-native persistence | NOT_IMPLEMENTED | own engine only |
| Semantic embeddings | IMPLEMENTED_UNTESTED | pre-existing optional path; default is lexical |
| 13 quantitative-lab tools (section 4) | NOT_IMPLEMENTED | |
| Automated drift schedule | NOT_IMPLEMENTED | the job reports SKIPPED; use Feedback & Monitoring |
| Docker deployment (with `beat`) | IMPLEMENTED_UNTESTED | |
| Any provider or model call | LIVE_VERIFIED: none | |

Offline checks run in this environment: `ruff` clean on all new Python; `python3 -m pytest tests/unit/agentic tests/unit/test_claim_check_uses_full_chunk.py -c /dev/null --rootdir=. ` with `PYTHONPATH=src:tests/unit/agentic` (107 passed); frontend bundle builds.

## 8. First run on your machine

1. `cp .env.example .env`; set at least `SECRET_KEY`/database values, then any of `ANTHROPIC_API_KEY`, `ALPHAVANTAGE_API_KEY`, `POLYGON_API_KEY`, `FRED_API_KEY`, and a real `SEC_EDGAR_USER_AGENT` contact.
2. `alembic upgrade head` (applies `0010`), then `pytest` (includes `backend/tests/test_agentic_api.py`).
3. `docker compose up` (starts api, worker, **beat**, frontend). Open Agent Control, probe providers on Live Market Data, then enable agents one at a time.
4. Raise autonomy to Level 2 only when you want scheduled jobs, and set `AGENTIC_SCHEDULER_ENABLED=true`.
5. To promote a row of the matrix to LIVE_VERIFIED, run it against the real provider and record the date and evidence here.
