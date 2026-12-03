export type Role = "admin" | "officer" | "approver" | "auditor";

export interface User { id: number; email: string; full_name: string; role: Role; is_active: boolean; created_at: string; last_login_at: string | null }
export interface Org {
  id: number; name: string; slug: string; currency: string; timezone: string; is_demo: boolean;
  maker_checker_threshold_minor: number; sla_hours: number; settings: { matching?: Record<string, number> }; created_at: string;
}
export interface Session { user: User; org: Org; permissions: string[] }
export interface Page { page: number; per_page: number; total: number }
export interface List<T> extends Page { items: T[] }

export interface Source { id: number; name: string; source_type: "mpesa" | "bank" | "ledger"; mapping_json: Record<string, unknown>; currency: string; is_active: boolean; is_demo: boolean }
export interface ImportBatch {
  id: number; source_id: number; filename: string; content_hash: string; status: string; total_rows: number;
  accepted_rows: number; rejected_rows: number; duplicate_rows: number; warning_count: number; errors_json: { row: number; error: string }[]; created_at: string; is_demo: boolean;
}
export interface ImportSummary { batch_id: number; status: string; filename: string; total_rows: number; accepted: number; rejected: number; duplicates: number; warnings: number; errors: { row: number; error: string }[]; duplicate_file: boolean }
export interface RawRow { row_number: number; raw: Record<string, unknown>; error: string | null }
export interface Txn {
  id: number; source_id: number; batch_id: number | null; ext_ref: string; amount_minor: number; currency: string; occurred_at: string;
  counterparty: string; narration: string; account_ref: string; kind: string; reconciliation_status: string; is_demo: boolean;
}
export interface Leg { transaction_id: number; side: string; active: boolean }
export interface MatchGroup {
  id: number; run_id: number | null; stage: number; rule_id: string; match_type: string; score: number; status: string;
  evidence: Record<string, unknown>; decided_by: number | null; created_at: string; legs: Leg[]; transactions?: Txn[];
}
export interface ReconStats { [k: string]: number }
export interface ExceptionRec {
  id: number; type: string; status: string; txn_id: number | null; related_txn_id: number | null; amount_minor: number; currency: string;
  title: string; detail: Record<string, unknown>; assignee_id: number | null; due_at: string | null;
  proposal_json: { action: string; amount_minor: number; note: string; txn_ids?: number[] } | null;
  ai_json: AiResult | null; created_at: string; updated_at: string; closed_at: string | null; age_hours: number | null; sla_breached: boolean;
}
export interface AiResult {
  mode: string; model: string; advisory: boolean; disclaimer: string; generated_at: string;
  result: { likely_cause: string; candidate_ids: number[]; confidence: number; reasoning: string; low_confidence: boolean; fallback_reason?: string };
}
export interface ExceptionDetail extends ExceptionRec {
  transactions: Txn[];
  events: { id: number; actor_id: number | null; event_type: string; from_status: string | null; to_status: string | null; payload: Record<string, unknown>; created_at: string }[];
  comments: { id: number; user_id: number; body: string; created_at: string }[];
  attachments: { id: number; filename: string; size_bytes: number; sha256: string; uploaded_by: number; created_at: string }[];
  approvals: Approval[];
  posting: { id: number; action: string; amount_minor: number; posted_by: number; posted_at: string } | null;
}
export interface Approval {
  id: number; exception_id: number; maker_id: number; checker_id: number | null; action: string; amount_minor: number;
  requires_checker: boolean; status: string; note: string; decision_note: string; created_at: string; decided_at: string | null;
  exception_title?: string; exception_type?: string; can_decide?: boolean;
}
export interface AuditEntry { id: number; seq: number; actor_email: string; action: string; entity_type: string; entity_id: string; before_json: unknown; after_json: unknown; ts: string; prev_hash: string; hash: string }
export interface ChainResult { ok: boolean; checked: number; first_bad_seq: number | null; reason: string; head_hash: string }
export interface Dashboard {
  currency: string;
  totals: { transactions: number; matched: number; proposed: number; unmatched: number; match_rate_count: number; match_rate_value: number };
  exceptions: { open: number; overdue: number; value_at_risk_minor: number; by_type: Record<string, { count: number; value_minor: number }>; by_age: Record<string, { count: number; value_minor: number }>; by_status: Record<string, number> };
  trend: { date: string; imported: number; matched_groups: number; exceptions_raised: number }[];
}
export interface CheckOffRow { employer_ref: string; employer_name: string; period: string; employees: number; expected_minor: number; received_minor: number; variance_minor: number; remittances: number; status: string }
export interface Notification { id: number; channel: string; recipient: string; subject: string; status: string; attempts: number; last_error: string; created_at: string; sent_at: string | null }
export interface NotifSetting { id: number; channel: string; recipient: string; events: string[]; enabled: boolean }
export interface ReportSchedule { id: number; report_type: string; channel: string; recipients: string[]; hour_local: number; enabled: boolean; last_run_date: string | null }
export interface ApiKey { id: number; name: string; prefix: string; scopes: string[]; expires_at: string | null; revoked_at: string | null; last_used_at: string | null; created_at: string }
export interface Webhook { id: number; url: string; events: string[]; is_active: boolean; created_at: string }
export interface WebhookDelivery { id: number; event_type: string; status: string; attempts: number; last_status_code: number | null; last_error: string; next_attempt_at: string; created_at: string }
export interface AliasSug { id: number; alias: string; canonical: string; status: string }
export interface RefRuleSug { id: number; ref_a: string; ref_b: string; status: string }
export interface OnboardingStatus { is_demo: boolean; next: string | null; steps: { key: string; title: string; done: boolean; href: string }[] }
