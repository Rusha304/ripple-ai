import { useQuery } from "@tanstack/react-query"
import { ArrowRight, FilePlus2, Sparkles } from "lucide-react"
import { Link } from "react-router"
import { BandBadge, EmptyState, EntityLink, ErrorState, Hint, LoadingBlock, Metric, PageHeader, Section } from "@/components/common"
import { Button } from "@/components/ui/button"
import { Progress } from "@/components/ui/progress"
import { api } from "@/lib/api"
import { ago, ENTITY_LABEL, KIND_LABEL, num, titleCase } from "@/lib/format"
import type { AssessmentRow, EntityType, SpofInfo } from "@/lib/types"

interface Dashboard {
  graph_version: number
  entities: number
  relationships: number
  entities_by_type: Record<EntityType, number>
  relationship_status: Record<string, number>
  coverage: {
    operational_entities: number
    with_owner: number
    with_criticality: number
    with_redundancy_assessed: number
    relationships_with_strength: number
    confirmed_relationships: number
  }
  spofs: SpofInfo[]
  recent_assessments: AssessmentRow[]
  assessment_counts: { total: number; pending_review: number; approved: number; rejected: number }
  critical_risks: AssessmentRow[]
  open_reviews: Record<string, number>
  documents: Record<string, number>
  versions: Array<{ version: number; kind: string; actor: string; reason: string; created_at: string; summary: Record<string, number> }>
}

function CoverageRow({ label, have, total, help }: { label: string; have: number; total: number; help: string }) {
  const p = total ? Math.round((have / total) * 100) : 0
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-sm">
        <span className="inline-flex items-center gap-1.5">{label} <Hint>{help}</Hint></span>
        <span className="tnum text-muted-foreground">{num(have)} / {num(total)} · {p}%</span>
      </div>
      <Progress value={p} className="h-1.5" aria-label={`${label} ${p}%`} />
    </div>
  )
}

export default function DashboardPage() {
  const q = useQuery({ queryKey: ["dashboard"], queryFn: () => api.get<Dashboard>("/dashboard") })
  const d = q.data
  const openReviews = d ? Object.values(d.open_reviews).reduce((a, b) => a + b, 0) : 0

  return (
    <div>
      <PageHeader
        title="Overview"
        description="The state of the organisational knowledge graph and the changes under assessment."
        actions={
          <Button asChild>
            <Link to="/assess/new"><FilePlus2 /> New assessment</Link>
          </Button>
        }
      />
      {q.isLoading && <LoadingBlock rows={8} className="p-8" />}
      {q.isError && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
      {d && (
        <div className="space-y-6 p-8">
          <Section>
            <div className="grid grid-cols-2 gap-6 md:grid-cols-3 xl:grid-cols-6">
              <Metric label="Entities" value={num(d.entities)} hint={`graph version ${d.graph_version}`} />
              <Metric label="Relationships" value={num(d.relationships)} hint={`${num(d.relationship_status.confirmed ?? 0)} confirmed`} />
              <Metric label="Documents" value={num(d.documents.documents ?? 0)} hint={`${num(d.documents.passages ?? 0)} passages indexed`} />
              <Metric label="Open review items" value={num(openReviews)} hint={<Link to="/ingestion?tab=review" className="hover:underline">Review queue</Link>} />
              <Metric label="Awaiting approval" value={num(d.assessment_counts.pending_review)} hint={`${num(d.assessment_counts.total)} assessments in total`} />
              <Metric label="Single points of failure" value={num(d.spofs.length)} tone={d.spofs.length ? "var(--sev-high)" : undefined}
                hint={`${d.spofs.filter((s) => s.status === "unassessed").length} with unassessed redundancy`} />
            </div>
          </Section>

          {d.assessment_counts.total === 0 && (
            <div className="flex items-center justify-between gap-4 rounded-lg border border-primary/25 bg-accent/60 px-5 py-4">
              <div className="flex items-start gap-3">
                <Sparkles className="mt-0.5 size-4 text-primary" />
                <div>
                  <div className="text-sm font-medium">Start with the flagship scenario</div>
                  <div className="text-sm text-muted-foreground">
                    Replace the Legacy Billing System and see what it touches across invoicing, payments, reporting, refunds, contracts and controls.
                  </div>
                </div>
              </div>
              <Button asChild variant="outline">
                <Link to="/assess/new?preset=flagship">Open it <ArrowRight /></Link>
              </Button>
            </div>
          )}

          <div className="grid gap-6 xl:grid-cols-[1.15fr_1fr]">
            <div className="space-y-6">
              <Section title="Graph coverage" description="How complete the organisational data is. Gaps widen risk intervals rather than counting as zero.">
                <div className="space-y-4">
                  <CoverageRow label="Owner recorded" have={d.coverage.with_owner} total={d.coverage.operational_entities}
                    help="Operational entities with an OWNED_BY relationship to a team or department." />
                  <CoverageRow label="Criticality recorded" have={d.coverage.with_criticality} total={d.coverage.operational_entities}
                    help="Operational entities with a criticality level." />
                  <CoverageRow label="Redundancy assessed" have={d.coverage.with_redundancy_assessed} total={d.coverage.operational_entities}
                    help="Operational entities whose failover status is known (none, partial or full)." />
                  <CoverageRow label="Dependency strength known" have={d.coverage.relationships_with_strength} total={d.relationships}
                    help="Relationships with a recorded strength. Unknown strengths are analysed at full strength and flagged." />
                  <CoverageRow label="Relationships confirmed" have={d.coverage.confirmed_relationships} total={d.relationships}
                    help="Relationships from systems of record or confirmed by a person, rather than inferred from prose." />
                </div>
              </Section>

              <Section title="Single points of failure" dense
                description="Entities whose loss would take down two or more critical processes, without declared redundancy.">
                {d.spofs.length === 0 ? (
                  <EmptyState title="No single points of failure found" />
                ) : (
                  <table className="w-full text-sm">
                    <thead className="text-left text-xs text-muted-foreground">
                      <tr className="border-b"><th className="px-4 py-2 font-medium">Entity</th><th className="px-4 py-2 font-medium">Redundancy</th><th className="px-4 py-2 font-medium text-right">Critical processes</th></tr>
                    </thead>
                    <tbody>
                      {d.spofs.map((s) => (
                        <tr key={s.id} className="border-b last:border-0">
                          <td className="px-4 py-2"><EntityLink id={s.id} name={s.name} type={s.type} /></td>
                          <td className="px-4 py-2">
                            <span className={s.status === "confirmed" ? "text-sev-critical" : "text-sev-moderate"}>
                              {s.status === "confirmed" ? "None" : "Not assessed"}
                            </span>
                          </td>
                          <td className="tnum px-4 py-2 text-right">{s.processes.length}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Section>

              <Section title="Entities by type">
                <div className="grid grid-cols-2 gap-x-6 gap-y-1.5 text-sm sm:grid-cols-3">
                  {Object.entries(d.entities_by_type).sort((a, b) => b[1] - a[1]).map(([t, n]) => (
                    <div key={t} className="flex justify-between gap-2">
                      <Link className="truncate text-muted-foreground hover:text-foreground hover:underline" to={`/graph?type=${t}`}>{ENTITY_LABEL[t as EntityType]}</Link>
                      <span className="tnum">{n}</span>
                    </div>
                  ))}
                </div>
              </Section>
            </div>

            <div className="space-y-6">
              <Section title="Recent assessments" dense actions={<Link to="/assessments" className="text-xs text-primary hover:underline">All</Link>}>
                {d.recent_assessments.length === 0 ? (
                  <EmptyState title="No assessments yet" description="Assess a proposed change to see its downstream impact." />
                ) : (
                  <ul className="divide-y">
                    {d.recent_assessments.map((a) => (
                      <li key={a.id}>
                        <Link to={`/assessments/${a.id}`} className="flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-muted/50">
                          <div className="min-w-0">
                            <div className="truncate text-sm font-medium">{a.title}</div>
                            <div className="text-xs text-muted-foreground">
                              {KIND_LABEL[a.spec.kind] ?? a.spec.kind} · {a.created_by} · {ago(a.created_at)} · {titleCase(a.status)}
                            </div>
                          </div>
                          <BandBadge band={a.risk_band} score={a.risk_score} />
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </Section>

              {d.critical_risks.length > 0 && (
                <Section title="High and critical risks" dense>
                  <ul className="divide-y">
                    {d.critical_risks.map((a) => (
                      <li key={a.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                        <Link to={`/assessments/${a.id}`} className="truncate text-sm hover:underline">{a.title}</Link>
                        <BandBadge band={a.risk_band} score={a.risk_score} />
                      </li>
                    ))}
                  </ul>
                </Section>
              )}

              <Section title="Open review items" dense actions={<Link to="/ingestion?tab=review" className="text-xs text-primary hover:underline">Review</Link>}>
                {openReviews === 0 ? (
                  <EmptyState title="Nothing waiting for review" />
                ) : (
                  <ul className="divide-y text-sm">
                    {Object.entries(d.open_reviews).map(([k, n]) => (
                      <li key={k} className="flex justify-between px-4 py-2"><span>{titleCase(k)}</span><span className="tnum">{n}</span></li>
                    ))}
                  </ul>
                )}
              </Section>

              <Section title="Recent graph activity" dense>
                <ul className="divide-y text-sm">
                  {d.versions.map((v) => (
                    <li key={v.version} className="flex items-start justify-between gap-3 px-4 py-2">
                      <div className="min-w-0">
                        <div className="truncate">{v.reason}</div>
                        <div className="text-xs text-muted-foreground">{titleCase(v.kind)} by {v.actor} · {ago(v.created_at)}</div>
                      </div>
                      <span className="tnum shrink-0 text-xs text-muted-foreground">v{v.version}</span>
                    </li>
                  ))}
                </ul>
              </Section>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
