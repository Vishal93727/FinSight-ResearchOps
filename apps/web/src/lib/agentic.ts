import { API_BASE } from './api';

export type Capabilities = Record<string, boolean>;
export type AgenticStatus = {
  autonomy_level: number; capabilities: Capabilities; enabled_agents: string[]; scheduler_enabled: boolean; llm_model: string;
  source_tiers: Record<string, string>; research_policy: string[]; note: string;
};
export type RunSummary = {
  id: string; status: string; research_depth: string; ticker: string | null; research_question: string; data_cutoff: string; autonomy_level: number;
  cost_usd: number; report_id: string | null; warnings: unknown[]; missing_data: unknown[]; created_at: string; updated_at: string; completed_at: string | null;
};
export type NodeRow = { node: string; outcome: string; message: string; attempts: number; started_at: string; finished_at: string };
export type RunDetail = {
  run_id: string; status: string; request: Record<string, unknown>; data_cutoff: string; cost_usd: number; cost_limit_usd: number | null;
  warnings: string[]; missing_data: string[]; errors: { code: string; message: string }[]; flags: Record<string, unknown>;
  agent_statuses: Record<string, string>; nodes: NodeRow[]; human_review: Record<string, unknown> | null; data_sources: Record<string, unknown> | null;
};
export type Finding = { evidence_id: string; statement: string; source: string | null; url: string | null; source_tier: number | null; published_at: string | null };
export type Report = {
  run_id: string; status: string; generated_at: string; data_cutoff: string; subject: Record<string, unknown>; question: string; depth: string; executive_summary: string;
  findings: Finding[]; agent_claims: { claim: string; support: string; evidence_ids?: string[] }[];
  thesis: { mode?: string; method?: string; bullish?: string[]; bearish?: string[]; catalysts?: string[]; invalidation_conditions?: string[] } | null;
  market_context: { indicators?: Record<string, unknown> | null; last_bar?: Record<string, unknown> | null; provider?: string | null } | null;
  risk: Record<string, unknown> | null; provenance: { node: string; outcome: string; message: string; retrieved_at?: string | null; provider?: string | null }[];
  missing_data: string[]; warnings: string[]; limitations: string[]; disclaimer: string; node_outcomes: Record<string, string>;
};
export type EvidenceRow = { evidence_id: string; title: string; url: string | null; provider: string | null; kind: string; source_tier: number | null; published_at: string | null; excerpt: string; text_sha256: string; score: number; verified: boolean };
export type ToolCallRow = { tool: string; ok: boolean; error_code: string | null; duration_seconds: number };
export type ExecutionRow = {
  execution_id: string; agent_id: string; prompt_version: string; status: string; attempts: number; iterations: number; error_code: string | null; input_tokens: number;
  output_tokens: number; cost_usd: number | null; duration_seconds: number; injection_findings: unknown; tool_calls: ToolCallRow[];
};
export type AgentRow = {
  agent_id: string; name: string; description: string; responsibilities: string[]; prompt_version: string; model: string; allowed_tools: string[]; prohibited_actions: string[];
  limits: { max_tool_calls: number; max_iterations: number; timeout_seconds: number }; execution_mode: string; enabled: boolean; missing_dependencies: string[]; runnable: boolean;
};
export type Watchlist = { id: string; name: string; symbols: string[] };

export type ProgressEvent = { status: string; cost_usd: number; nodes: { node: string; outcome: string; message: string }[]; warnings: number };

/** Streams run progress with fetch (EventSource cannot send the Authorization header). Resolves when the server ends the stream. */
export async function streamRunProgress(runId: string, token: string, onProgress: (event: ProgressEvent) => void, signal: AbortSignal): Promise<void> {
  const response = await fetch(`${API_BASE}/agentic/runs/${runId}/events`, { headers: { Authorization: `Bearer ${token}`, Accept: 'text/event-stream' }, signal });
  if (!response.ok || !response.body) throw new Error(`Progress stream unavailable (${response.status})`);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let cut = buffer.indexOf('\n\n');
    while (cut >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const name = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (name === 'progress' && data) onProgress(JSON.parse(data) as ProgressEvent);
      if (name === 'end' || name === 'error' || name === 'timeout') return;
      cut = buffer.indexOf('\n\n');
    }
  }
}

export const TERMINAL_STATUSES = ['COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED', 'CANCELLED', 'AWAITING_HUMAN_REVIEW'];
export const num = (value: number | null | undefined, digits = 2) => (value === null || value === undefined || Number.isNaN(value) ? '—' : value.toLocaleString(undefined, { maximumFractionDigits: digits }));
export const when = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : '—');
export const errorText = (err: unknown) => (err instanceof Error ? err.message : 'Request failed');
