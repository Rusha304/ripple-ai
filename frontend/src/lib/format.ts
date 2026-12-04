import type { Channel, EntityType, EvidenceLabel, RelationType } from "./types"

export const MICRO = 1_000_000

export function score(micro: number | null | undefined, digits = 2): string {
  if (micro === null || micro === undefined) return "—"
  return (micro / MICRO).toFixed(digits)
}

export function pct(micro: number | null | undefined): string {
  if (micro === null || micro === undefined) return "—"
  return `${Math.round((micro / MICRO) * 100)}%`
}

export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—"
  if (v < 1) return `${v.toFixed(2)} ms`
  if (v < 1000) return `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`
  return `${(v / 1000).toFixed(v < 10_000 ? 2 : 1)} s`
}

export function usd(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—"
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(v)
}

export function num(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—"
  return new Intl.NumberFormat("en-US").format(v)
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "—"
  const d = new Date(iso)
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "—"
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return "just now"
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

export const ENTITY_LABEL: Record<EntityType, string> = {
  department: "Department",
  team: "Team",
  system: "System",
  application: "Application",
  api: "API",
  database: "Database",
  process: "Process",
  policy: "Policy",
  contract: "Contract",
  vendor: "Vendor",
  compliance_requirement: "Compliance requirement",
  financial_operation: "Financial operation",
  data_pipeline: "Data pipeline",
}

export const RELATION_LABEL: Record<RelationType, string> = {
  DEPENDS_ON: "depends on",
  OWNED_BY: "owned by",
  USES: "uses",
  READS_FROM: "reads from",
  WRITES_TO: "writes to",
  GOVERNED_BY: "governed by",
  INTEGRATES_WITH: "integrates with",
  PROVIDES_SERVICE_TO: "provides service to",
  REQUIRES_APPROVAL_FROM: "requires approval from",
  CONSTRAINED_BY: "constrained by",
}

export const CHANNEL_LABEL: Record<Channel, string> = {
  AVAIL: "Availability",
  DATA: "Data",
  CONTRACT: "Interface",
  COMPLIANCE: "Compliance",
  OWNERSHIP: "Ownership",
}

export const CHANNEL_HELP: Record<Channel, string> = {
  AVAIL: "Becomes unavailable or degraded because something it needs is gone",
  DATA: "Receives changed data or behaviour",
  CONTRACT: "Consumes an interface that changes and must adapt",
  COMPLIANCE: "Governed by an obligation that changes and must comply",
  OWNERSHIP: "Needs a new owner or approver",
}

export const CHANNEL_COLOR: Record<Channel, string> = {
  AVAIL: "var(--ch-avail)",
  DATA: "var(--ch-data)",
  CONTRACT: "var(--ch-contract)",
  COMPLIANCE: "var(--ch-compliance)",
  OWNERSHIP: "var(--ch-ownership)",
}

export const KIND_LABEL: Record<string, string> = {
  REMOVE: "Remove / decommission",
  MODIFY_INTERFACE: "Change interface",
  MODIFY_BEHAVIOR: "Change behaviour or data",
  REPLACE: "Replace",
  POLICY_CHANGE: "Change policy or contract",
  ORG_CHANGE: "Organisational change",
  REMOVE_RELATIONSHIP: "Remove a dependency",
  ADD_ENTITY: "Add an entity",
  ADD_RELATIONSHIP: "Add a dependency",
}

export const LABEL_HELP: Record<EvidenceLabel, string> = {
  verified: "Every entity named is part of a computed graph finding the claim cites",
  supported: "Cites real source passages whose wording matches; relevance is lexical, not proof",
  inferred: "References are valid but do not demonstrate the claim, or it cites nothing",
  unsupported: "A reference, entity, quote or number did not check out",
}

export function bandColor(band: string | null | undefined): string {
  switch (band) {
    case "low":
      return "var(--sev-low)"
    case "moderate":
      return "var(--sev-moderate)"
    case "high":
      return "var(--sev-high)"
    case "critical":
      return "var(--sev-critical)"
    default:
      return "var(--sev-unknown)"
  }
}

export function scoreColor(micro: number): string {
  if (micro >= 750_000) return "var(--sev-critical)"
  if (micro >= 500_000) return "var(--sev-high)"
  if (micro >= 250_000) return "var(--sev-moderate)"
  return "var(--sev-low)"
}

export function titleCase(s: string): string {
  return s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())
}
