// Shapes returned by the Ripple API. Scores are micro-units (1_000_000 = 1.0) unless noted.

export type EntityType =
  | "department" | "team" | "system" | "application" | "api" | "database" | "process" | "policy"
  | "contract" | "vendor" | "compliance_requirement" | "financial_operation" | "data_pipeline"

export type RelationType =
  | "DEPENDS_ON" | "OWNED_BY" | "USES" | "READS_FROM" | "WRITES_TO" | "GOVERNED_BY" | "INTEGRATES_WITH"
  | "PROVIDES_SERVICE_TO" | "REQUIRES_APPROVAL_FROM" | "CONSTRAINED_BY"

export type Channel = "AVAIL" | "DATA" | "CONTRACT" | "COMPLIANCE" | "OWNERSHIP"
export type Tier = "impacted" | "at_risk_if_unmitigated"
export type VerificationStatus = "confirmed" | "inferred_rule" | "inferred_ai" | "conflicting"
export type EvidenceLabel = "verified" | "supported" | "inferred" | "unsupported"

export interface User {
  id: number
  username: string
  display_name: string
  role: "admin" | "analyst" | "reviewer"
  permissions: string[]
}

export interface GraphNode {
  id: string
  name: string
  type: EntityType
  criticality: string | null
  redundancy: string
  attributes: Record<string, unknown>
  class: "operational" | "governance" | "org"
  degree?: number
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  type: RelationType
  strength: number | null // 0..1
  criticality: string | null
  status: VerificationStatus
  evidence_count: number
}

export interface GraphPayload {
  version: number
  nodes: GraphNode[]
  edges: GraphEdge[]
}

export interface EvidenceRow {
  id: number
  relationship_id: string | null
  entity_id: string | null
  document_version_id: number | null
  document_id?: string
  version_no?: number
  passage_id: string | null
  char_start: number | null
  char_end: number | null
  quote: string
  method: string
  polarity: "supports" | "refutes"
  valid_from: number
  valid_to: number | null
  passage?: { text: string; document_id: string; title: string; is_current: boolean } | null
}

export interface EntityDetail extends GraphNode {
  row_version: number
  aliases: string[]
  description: string
  outgoing: GraphEdge[]
  incoming: GraphEdge[]
  evidence: EvidenceRow[]
  history: Array<Record<string, unknown>>
  spof: SpofInfo | null
  redirected_from: string | null
}

export interface RelationshipDetail {
  id: string
  source_id: string
  target_id: string
  type: RelationType
  strength: number | null
  criticality: string | null
  status: VerificationStatus
  manually_confirmed: boolean
  description: string
  row_version: number
  evidence: EvidenceRow[]
  history: Array<Record<string, unknown>>
}

export interface PathStep {
  node: string
  channel: Channel | null
  score: number
  edge: string | null
  relation: RelationType | null
}

export interface ImpactedEntity {
  id: string
  name: string
  type: EntityType
  criticality: string | null
  tier: Tier
  channel: Channel
  score: number
  hops: number
  min_hops: number
  direct: boolean
  path: PathStep[]
  inputs_impacted: number
  inputs_total: number
  alternative_predecessors: string[]
  path_flags: string[]
}

export interface SpofInfo {
  id: string
  name: string
  type: EntityType
  status: "confirmed" | "unassessed"
  redundancy: string
  processes: string[]
  max_score: number
}

export interface Notice {
  code: string
  severity: "info" | "warning"
  message: string
  entities: string[]
}

export interface ImpactResult {
  engine_version: string
  rules_version: string
  graph_version: number
  change: { kind: string; targets: string[]; replacement: string | null; description: string }
  changed: Array<{ id: string; name: string; type: EntityType }>
  added: string[]
  impacted: ImpactedEntity[]
  departments: Array<{ id: string; name: string; entities: string[]; max_score: number; tiers: Tier[] }>
  processes: string[]
  stakeholders: Array<{ id: string; name: string; type: EntityType; roles: string[]; entities: string[]; max_score: number }>
  approvals: Array<{ approver: string; approver_name: string; for_entity: string; reason: string; edge: string }>
  governance: Array<{ id: string; name: string; type: EntityType; applies_to: string[]; via_owner_scope: string[]; relation_ids: string[]; max_score: number }>
  cycles: Array<{ nodes: string[]; cycle: string[]; edges: string[] }>
  spofs: SpofInfo[]
  structural: { new_relationships: string[]; new_cycles: Array<{ nodes: string[] }>; new_spofs: string[]; resolved_spofs: string[] } | null
  limits: {
    max_depth: number; min_impact: number; max_visited: number; compliance_max_hops: number
    depth_truncated: number; depth_truncated_best: number; visit_truncated: boolean; omitted_upper_bound: number
  }
  notices: Notice[]
  stats: { labels_pushed: number; labels_popped: number; dominated: number; below_threshold: number; edges_scanned: number; entities_reached: number }
}

export interface RiskFactor {
  key: string
  label: string
  weight: number
  status: "known" | "partial" | "unknown"
  value: number | null
  low: number
  high: number
  explanation: string
  inputs: string[]
}

export interface RiskAssessment {
  config_version: string
  score: number | null
  low: number
  high: number
  band: string
  band_high: string
  coverage: number
  factors: RiskFactor[]
  confidence: {
    level: "high" | "medium" | "low" | "none"; confirmed_share: number; total: number; confirmed: number
    inferred: number; conflicting: number; unknown_strength: number; factor_coverage: number; explanation: string
  }
  financial: {
    usd_per_day: number | null; note: string
    items: Array<{ entity: string; attribute: string; amount_usd: number; impact: number; exposure_usd: number }>
  }
  disclaimer: string
}

export interface PlanTask {
  id: string
  phase: "prerequisite" | "adapt" | "execute" | "verify" | "follow_up"
  kind: string
  title: string
  detail: string
  entities: string[]
  responsible: string[]
  depends_on: string[]
  source: "graph" | "rule" | "ai"
  requires_manual_resolution: boolean
  evidence: string[]
}

export interface ImplementationPlan {
  tasks: PlanTask[]
  adaptation_stages: string[][]
  rollback_conditions: string[]
  open_questions: Array<{ code: string; question: string; entities: string[] }>
  manual_resolution_required: boolean
  notes: string[]
}

export interface PolicyConflict {
  entity: string
  entity_name: string
  metric: string
  explanation: string
  obligations: Array<{ governing_item: string; governing_name: string; value: number; unit: string; days: number; quote: string; passage_id: string | null; document_id: string }>
}

export interface TraceOp {
  name: string
  category: "deterministic" | "ai" | "io" | "cache"
  selected: boolean
  reason: string
  status: string
  duration_ms: number | null
  details?: Record<string, unknown>
}

export interface Trace {
  request_class?: string
  interpretation?: { method: string; kind: string; targets: string[]; replacement: string | null; signals: string[]; notes: string[] }
  operations: TraceOp[]
  cache: Record<string, unknown>
  llm?: { calls: number; cached_calls?: number; prompt_tokens?: number; completion_tokens?: number; duration_ms?: number }
  graph_stats?: Record<string, number>
  timing?: { deterministic_ms: number }
  budget?: { seconds: number; max_llm_calls: number }
  total_ms: number
  ai_ms?: number
}

export interface AiClaim { text: string; references: string[]; label: EvidenceLabel; reasons: string[]; entities: string[] }

export interface AiResult {
  status: "pending" | "ok" | "partial" | "unavailable" | "skipped" | "error"
  reason?: string | null
  model?: string
  digest?: string
  duration_ms?: number
  calls?: Array<{ task: string; cached: boolean; duration_ms: number; prompt_tokens?: number; completion_tokens?: number }>
  errors?: Array<{ task: string; error: string; detail: string }>
  policy?: {
    status: string; reason?: string; not_assessable?: string[]
    findings: Array<{ kind: string; governing_item: string | null; governing_name: string; affected: string[]; concern: string; quote: string; reference: string; passage_id: string | null; document_id: string | null; label: EvidenceLabel; reasons: string[] }>
    passages?: Array<{ ref: string; passage_id: string; document_id: string; title: string; text: string; reason: string }>
  }
  narrative?: {
    status: string; summary: string; summary_check: { label: EvidenceLabel; reasons: string[] }
    claims: AiClaim[]
    mitigations: Array<{ action: string; entities: string[]; references: string[]; label: EvidenceLabel; reasons: string[] }>
    open_questions: string[]
    findings: Array<{ id: string; text: string }>
  }
}

export interface SimulationResult {
  base_version: number
  base_fingerprint: string
  isolation_verified: boolean
  result_hash: string
  duration_ms?: number
  recommendation: { strategy: string; ranking: string[]; basis: string }
  strategies: StrategyResult[]
}

export interface StrategyResult {
  key: string
  name: string
  description: string
  assumptions: Record<string, unknown>
  phases: Array<{
    name: string; description: string; ops: Array<Record<string, unknown>>
    impacted: number; material_impacted: number; at_risk: number; max_score: number
    risk_score: number | null; risk_low: number; risk_high: number; risk_band: string
    departments: string[]; broken_dependencies: string[]; new_cycles: string[][]; new_spofs: string[]
    governance: string[]; mitigations: string[]
    top_impacted: Array<{ id: string; name: string; score: number; channel: Channel; tier: Tier }>
  }>
  comparison: {
    phases: number; peak_impacted: number; peak_material_impacted: number; distinct_impacted: number
    peak_risk: number; peak_risk_high: number; peak_risk_band: string; cutovers_without_fallback: number
    broken_dependencies: number; added_relationships: number; removed_relationships: number
    new_cycles: string[][]; new_spofs: string[]; resolved_spofs: string[]; compliance_checks: string[]
    mitigation_actions: number
    before: { entities: number; relationships: number; spofs: number; cycles: number }
    after: { entities: number; relationships: number; spofs: number; cycles: number }
  }
}

export interface AssessmentRow {
  id: number
  change_request_id: number
  graph_version: number
  status: "pending_review" | "approved" | "rejected"
  risk_score: number | null
  risk_band: string
  created_by: string
  created_at: string
  result_hash: string
  engine_version: string
  title: string
  spec: { kind: string; targets: string[]; replacement: string | null; description: string }
}

export interface Assessment extends AssessmentRow {
  description: string
  constraints: Record<string, unknown>
  graph_fingerprint: string
  config_hash: string
  request_hash: string
  row_version: number
  result: {
    request: { spec: ImpactResult["change"]; replacement: Record<string, unknown> | null }
    impact: ImpactResult
    risk: RiskAssessment
    plan: ImplementationPlan
    obligation_conflicts: PolicyConflict[]
    simulation: SimulationResult | null
  }
  ai: AiResult | null
  trace: Trace
  reviews: Array<{ id: number; actor: string; decision: string; comment: string; created_at: string }>
}

export interface ReviewItem {
  id: number
  kind: string
  status: string
  title: string
  payload: Record<string, unknown>
  document_version_id: number | null
  created_at: string
  resolved_at: string | null
  resolved_by: string | null
  resolution: Record<string, unknown> | null
}

export interface DocumentRow {
  id: string
  filename: string
  title: string
  created_at: string
  current_version_id: number | null
  synthetic: boolean
  version_no: number | null
  status: string | null
  sha256: string | null
  size_bytes: number | null
  media_type: string | null
  uploaded_at: string | null
  stats: Record<string, number> | null
  security_flags: Array<Record<string, unknown>> | null
}

export interface Job {
  id: number
  document_version_id: number
  status: "queued" | "running" | "succeeded" | "failed" | "interrupted"
  stage: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  error: string | null
  stats: Record<string, number>
  base_version: number | null
  committed_version: number | null
  filename?: string
}

export interface AiStatus {
  available: boolean
  model: string
  reason?: string
  digest?: string
  server_version?: string
  parameters?: string
  quantization?: string
  breaker?: string
}

export interface Percentiles { n: number; median?: number; p95?: number; max?: number }
