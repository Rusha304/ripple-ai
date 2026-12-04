import { useQuery } from "@tanstack/react-query"
import { AlertTriangle, ArrowLeft, Printer } from "lucide-react"
import { Link, useParams } from "react-router"
import { EmptyState, ErrorState, EvidenceLabelBadge, LoadingBlock, PageHeader, Section, SourceBadge } from "@/components/common"
import { Button } from "@/components/ui/button"
import { api } from "@/lib/api"
import { titleCase } from "@/lib/format"
import type { Assessment, GraphPayload, PlanTask } from "@/lib/types"

const PHASES: Array<[PlanTask["phase"], string, string]> = [
  ["prerequisite", "Before you start", "Approvals, compliance checks and safeguards that must be in place first."],
  ["adapt", "Adapt dependents", "In dependency order: a dependency adapts before the things that rely on it."],
  ["execute", "Make the change", "Only once everything above is complete."],
  ["verify", "Validation checkpoints", "Downstream entities to verify after the change."],
  ["follow_up", "Rollback and follow-up", "Conditions that should trigger a rollback."],
]

export default function PlannerPage() {
  const { id } = useParams()
  const q = useQuery({ queryKey: ["assessment", id], queryFn: () => api.get<Assessment>(`/assessments/${id}`) })
  const graph = useQuery({ queryKey: ["graph"], queryFn: () => api.get<GraphPayload>("/graph") })
  if (q.isLoading) return <LoadingBlock rows={10} className="p-8" />
  if (q.isError || !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const a = q.data
  const plan = a.result.plan
  const names: Record<string, string> = Object.fromEntries((graph.data?.nodes ?? []).map((n) => [n.id, n.name]))
  for (const c of a.result.impact.changed) names[c.id] = c.name
  const order = new Map(plan.tasks.map((t, i) => [t.id, i + 1]))
  const ai = a.ai?.narrative?.mitigations ?? []

  return (
    <div>
      <PageHeader
        eyebrow={<Link to={`/assessments/${a.id}`} className="inline-flex items-center gap-1 hover:underline"><ArrowLeft className="size-3" /> Assessment #{a.id}</Link>}
        title="Implementation plan"
        description={a.title}
        actions={<Button variant="outline" onClick={() => window.print()}><Printer /> Print</Button>}
      />
      <div className="space-y-6 p-8">
        {plan.manual_resolution_required && (
          <div className="flex items-start gap-3 rounded-lg border border-sev-high/40 bg-sev-high/5 px-4 py-3 text-sm" role="alert">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-sev-high" />
            <span>Some entities depend on each other in a cycle, so no automatic order exists for them. The plan marks those steps for a coordinated decision.</span>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><SourceBadge source="graph" /> follows mechanically from recorded relationships</span>
          <span className="inline-flex items-center gap-1.5"><SourceBadge source="rule" /> fixed recommendation triggered by a graph fact</span>
          <span className="inline-flex items-center gap-1.5"><SourceBadge source="ai" /> model suggestion, validated and labelled</span>
        </div>

        {plan.adaptation_stages.length > 0 && (
          <Section title="Adaptation order" description="Computed by topological sorting of the dependency subgraph. Entities in one box must be handled together.">
            <ol className="flex flex-wrap items-stretch gap-2">
              {plan.adaptation_stages.map((stage, i) => (
                <li key={i} className="flex items-center gap-2">
                  {i > 0 && <span className="text-muted-foreground">→</span>}
                  <div className={`rounded-md border px-3 py-1.5 text-sm ${stage.length > 1 ? "border-sev-high/50 bg-sev-high/5" : ""}`}>
                    <div className="text-[10.5px] text-muted-foreground">Stage {i + 1}{stage.length > 1 && " · cycle"}</div>
                    {stage.map((s) => <div key={s} className="font-medium">{names[s] ?? s}</div>)}
                  </div>
                </li>
              ))}
            </ol>
          </Section>
        )}

        {PHASES.map(([phase, title, desc]) => {
          const tasks = plan.tasks.filter((t) => t.phase === phase)
          if (!tasks.length) return null
          return (
            <Section key={phase} title={title} description={desc} dense>
              <ol className="divide-y">
                {tasks.map((t) => (
                  <li key={t.id} className="flex gap-4 px-4 py-3">
                    <span className="tnum mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold">{order.get(t.id)}</span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{t.title}</span>
                        <SourceBadge source={t.source} />
                        {t.requires_manual_resolution && <span className="rounded bg-sev-high/10 px-1.5 py-0.5 text-[11px] font-semibold text-sev-high">Manual decision</span>}
                      </div>
                      <p className="mt-0.5 text-sm text-muted-foreground">{t.detail}</p>
                      <div className="mt-1.5 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
                        {t.responsible.length > 0 && <span>Responsible: <b className="font-medium text-foreground">{t.responsible.join(", ")}</b></span>}
                        {t.depends_on.length > 0 && <span>After: {t.depends_on.map((d) => `#${order.get(d)}`).join(", ")}</span>}
                        {t.entities.length > 0 && t.kind !== "rollback" && <span>Concerns: {t.entities.slice(0, 5).map((e) => names[e] ?? e).join(", ")}{t.entities.length > 5 && "…"}</span>}
                      </div>
                    </div>
                  </li>
                ))}
              </ol>
            </Section>
          )
        })}

        <div className="grid gap-6 xl:grid-cols-2">
          <Section title="Rollback conditions">
            {plan.rollback_conditions.length === 0 ? <p className="text-sm text-muted-foreground">No rollback trigger was derived.</p> : (
              <ul className="list-disc space-y-1 pl-5 text-sm">{plan.rollback_conditions.map((r) => <li key={r}>{r}</li>)}</ul>
            )}
          </Section>
          <Section title="Unresolved questions">
            {plan.open_questions.length === 0 ? <p className="text-sm text-muted-foreground">None.</p> : (
              <ul className="space-y-2 text-sm">{plan.open_questions.map((qq) => <li key={qq.code}><b className="font-medium">{titleCase(qq.code)}:</b> {qq.question}</li>)}</ul>
            )}
          </Section>
        </div>

        <Section title={<span className="inline-flex items-center gap-2">AI-suggested mitigations <SourceBadge source="ai" /></span>}
          description="Kept separate from the graph-derived plan. Each is labelled by how well it checked out against the computed findings.">
          {ai.length === 0 ? (
            <EmptyState title={a.ai?.status === "pending" ? "The model is still working" : "No AI suggestions"} description={a.ai?.reason ?? undefined} />
          ) : (
            <ul className="space-y-2">{ai.map((m, i) => (
              <li key={i} className="flex items-start gap-2 text-sm"><EvidenceLabelBadge label={m.label} reasons={m.reasons} /><span>{m.action}</span></li>
            ))}</ul>
          )}
        </Section>
      </div>
    </div>
  )
}
