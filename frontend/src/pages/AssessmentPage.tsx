import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, ClipboardList, FlaskConical, Info, Loader2, RefreshCw, XCircle } from "lucide-react"
import { Fragment, useMemo, useState } from "react"
import { Link, useParams } from "react-router"
import {
  BandBadge, ChannelBadge, EmptyState, EntityLink, ErrorState, EvidenceLabelBadge, Hint, KeyValue, LoadingBlock,
  Metric, Mono, PageHeader, PathView, ScoreBar, Section, Spinner,
} from "@/components/common"
import { type CanvasEdge, type CanvasNode, GraphCanvas, GraphLegend } from "@/components/graph/GraphCanvas"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { ApiError, api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { bandColor, ENTITY_LABEL, KIND_LABEL, ms, num, pct, score, titleCase, usd, when } from "@/lib/format"
import type { Assessment, GraphPayload, ImpactedEntity, RiskFactor } from "@/lib/types"

export default function AssessmentPage() {
  const { id } = useParams()
  const q = useQuery({
    queryKey: ["assessment", id],
    queryFn: () => api.get<Assessment>(`/assessments/${id}`),
    refetchInterval: (query) => (query.state.data?.ai?.status === "pending" ? 2000 : false),
  })
  const graph = useQuery({ queryKey: ["graph"], queryFn: () => api.get<GraphPayload>("/graph") })
  const a = q.data
  const names = useMemo(() => {
    const m: Record<string, string> = Object.fromEntries((graph.data?.nodes ?? []).map((n) => [n.id, n.name]))
    for (const c of a?.result.impact.changed ?? []) m[c.id] = c.name
    for (const i of a?.result.impact.impacted ?? []) m[i.id] = i.name
    return m
  }, [graph.data, a])

  if (q.isLoading) return <LoadingBlock rows={10} className="p-8" />
  if (q.isError || !a) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const { impact, risk, plan } = a.result
  const impacted = impact.impacted.filter((i) => i.tier === "impacted")
  const atRisk = impact.impacted.filter((i) => i.tier !== "impacted")

  return (
    <div>
      <PageHeader
        eyebrow={<>Assessment #{a.id} · {KIND_LABEL[impact.change.kind] ?? impact.change.kind}</>}
        title={a.title}
        description={<>Graph version {a.graph_version} · created by {a.created_by} {when(a.created_at)} · <span className="capitalize">{titleCase(a.status)}</span></>}
        actions={
          <>
            {a.result.simulation && <Button variant="outline" asChild><a href="#strategies"><FlaskConical /> Strategies</a></Button>}
            <Button asChild><Link to={`/assessments/${a.id}/plan`}><ClipboardList /> Implementation plan</Link></Button>
          </>
        }
      />
      <div className="space-y-6 p-8">
        <Section>
          <div className="grid grid-cols-2 gap-6 md:grid-cols-3 xl:grid-cols-6">
            <div>
              <div className="flex items-center gap-1.5 text-xs text-muted-foreground">Risk index <Hint>{risk.disclaimer}</Hint></div>
              <div className="tnum mt-0.5 text-2xl font-semibold" style={{ color: bandColor(risk.band) }}>{score(risk.score)}</div>
              <div className="text-xs text-muted-foreground">range {score(risk.low)}–{score(risk.high)} · <span className="capitalize">{risk.band}</span></div>
            </div>
            <Metric label="Evidence confidence" value={<span className="capitalize">{risk.confidence.level}</span>} hint={`${pct(risk.confidence.confirmed_share)} of findings fully confirmed`} />
            <Metric label="Impacted" value={num(impacted.length)} hint={`${impacted.filter((i) => i.direct).length} direct · ${atRisk.length} more at risk`} />
            <Metric label="Departments" value={num(impact.departments.length)} hint={impact.departments.slice(0, 3).map((d) => d.name).join(", ")} />
            <Metric label="Financial exposure" value={risk.financial.usd_per_day === null ? <span className="text-base text-muted-foreground">No inputs</span> : `${usd(risk.financial.usd_per_day)}`} hint={risk.financial.usd_per_day === null ? "not estimated without recorded figures" : "per day, recorded figures only"} />
            <Metric label="Approvals required" value={num(new Set(impact.approvals.map((x) => x.approver)).size)} hint={Array.from(new Set(impact.approvals.map((x) => x.approver_name))).join(", ") || "none recorded"} />
          </div>
        </Section>

        {impact.notices.filter((n) => n.severity === "warning").map((n) => (
          <div key={n.code + n.message} className="flex items-start gap-3 rounded-lg border border-sev-moderate/40 bg-sev-moderate/5 px-4 py-3 text-sm" role="alert">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-sev-moderate" /><span>{n.message}</span>
          </div>
        ))}

        <Tabs defaultValue="overview">
          <TabsList className="flex-wrap">
            <TabsTrigger value="overview">Overview</TabsTrigger>
            <TabsTrigger value="impacts">Impacts ({impact.impacted.length})</TabsTrigger>
            <TabsTrigger value="graph">Propagation graph</TabsTrigger>
            <TabsTrigger value="governance">Governance &amp; people</TabsTrigger>
            {a.result.simulation && <TabsTrigger value="strategies">Strategies</TabsTrigger>}
            <TabsTrigger value="trace">Execution trace</TabsTrigger>
            <TabsTrigger value="review">Review &amp; reproduce</TabsTrigger>
          </TabsList>
          <TabsContent value="overview" className="mt-4"><Overview a={a} names={names} /></TabsContent>
          <TabsContent value="impacts" className="mt-4"><ImpactTable items={impact.impacted} names={names} /></TabsContent>
          <TabsContent value="graph" className="mt-4"><PropagationGraph a={a} graph={graph.data} names={names} /></TabsContent>
          <TabsContent value="governance" className="mt-4"><Governance a={a} names={names} /></TabsContent>
          {a.result.simulation && <TabsContent value="strategies" className="mt-4" id="strategies"><StrategiesSummary a={a} /></TabsContent>}
          <TabsContent value="trace" className="mt-4"><TraceView a={a} /></TabsContent>
          <TabsContent value="review" className="mt-4"><ReviewPanel a={a} onChanged={() => q.refetch()} /></TabsContent>
        </Tabs>
        <p className="text-xs text-muted-foreground">
          Result hash <Mono>{a.result_hash.slice(0, 16)}</Mono> · engine {a.engine_version} · config <Mono>{a.config_hash.slice(0, 12)}</Mono> · plan has {plan.tasks.length} tasks
        </p>
      </div>
    </div>
  )
}

function FactorRow({ f }: { f: RiskFactor }) {
  const w = (v: number) => `${(v / 1_000_000) * 100}%`
  return (
    <tr className="border-b align-top last:border-0">
      <td className="py-2.5 pr-3">
        <div className="font-medium">{f.label}</div>
        <div className="text-xs text-muted-foreground">weight {pct(f.weight)}</div>
      </td>
      <td className="w-48 py-2.5 pr-3">
        {f.status === "unknown" ? (
          <span className="text-xs font-medium text-sev-moderate">Unknown — counts as 0–1</span>
        ) : (
          <div>
            <div className="relative h-2 rounded-full bg-muted">
              {f.low !== f.high && <div className="absolute inset-y-0 rounded-full bg-primary/20" style={{ left: w(f.low), width: `calc(${w(f.high)} - ${w(f.low)})` }} />}
              <div className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-primary" style={{ left: w(f.value ?? 0) }} />
            </div>
            <div className="tnum mt-1 text-xs text-muted-foreground">{score(f.value)}{f.low !== f.high && ` (${score(f.low)}–${score(f.high)})`}{f.status === "partial" && " · partial inputs"}</div>
          </div>
        )}
      </td>
      <td className="py-2.5 text-xs text-muted-foreground">{f.explanation}</td>
    </tr>
  )
}

function Overview({ a, names }: { a: Assessment; names: Record<string, string> }) {
  const { risk, impact, plan } = a.result
  return (
    <div className="grid gap-6 xl:grid-cols-[1.25fr_1fr]">
      <div className="space-y-6">
        <Section title="Risk factor breakdown" description="Each factor is normalised to 0–1. Unknown factors are left out of the index and widen its range; they never count as zero.">
          <table className="w-full text-sm"><tbody>{risk.factors.map((f) => <FactorRow key={f.key} f={f} />)}</tbody></table>
          <div className="mt-3 flex items-start gap-2 rounded-md bg-muted/60 p-3 text-xs text-muted-foreground"><Info className="mt-0.5 size-3.5 shrink-0" />{risk.disclaimer} {pct(risk.coverage)} of the weight has inputs.</div>
        </Section>
        <Section title="Evidence confidence" description="How much of the finding set rests on confirmed relationships with known strength. Independent of severity.">
          <p className="text-sm">{risk.confidence.explanation}</p>
          <div className="mt-3 grid grid-cols-4 gap-3 text-center text-xs">
            {[["Confirmed", risk.confidence.confirmed], ["Inferred", risk.confidence.inferred], ["Conflicting", risk.confidence.conflicting], ["Unknown strength", risk.confidence.unknown_strength]].map(([k, v]) => (
              <div key={String(k)} className="rounded-md border p-2"><div className="tnum text-lg font-semibold">{v}</div><div className="text-muted-foreground">{k}</div></div>
            ))}
          </div>
        </Section>
        {risk.financial.items.length > 0 && (
          <Section title="Financial exposure" description={risk.financial.note}>
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground"><tr><th className="pb-1 font-medium">Source</th><th className="pb-1 font-medium">Recorded</th><th className="pb-1 font-medium">Impact</th><th className="pb-1 text-right font-medium">At stake / day</th></tr></thead>
              <tbody>{risk.financial.items.map((x) => (
                <tr key={x.entity + x.attribute} className="border-t"><td className="py-1.5">{names[x.entity] ?? x.entity} <span className="text-xs text-muted-foreground">{titleCase(x.attribute)}</span></td><td className="tnum">{usd(x.amount_usd)}</td><td className="tnum">{score(x.impact)}</td><td className="tnum text-right">{usd(x.exposure_usd)}</td></tr>
              ))}</tbody>
            </table>
          </Section>
        )}
      </div>
      <div className="space-y-6">
        <AiNarrative a={a} />
        <Section title="Missing information" description="Answer these before relying on the result.">
          {plan.open_questions.length === 0 ? <p className="text-sm text-muted-foreground">Nothing material is missing.</p> : (
            <ul className="space-y-2 text-sm">
              {plan.open_questions.map((qq) => (
                <li key={qq.code} className="flex gap-2"><span className="mt-1.5 size-1.5 shrink-0 rounded-full bg-sev-moderate" />
                  <span>{qq.question}{qq.entities.length > 0 && <span className="text-xs text-muted-foreground"> ({qq.entities.slice(0, 4).map((e) => names[e] ?? e).join(", ")}{qq.entities.length > 4 ? "…" : ""})</span>}</span></li>
              ))}
            </ul>
          )}
        </Section>
        {impact.notices.filter((n) => n.severity === "info").length > 0 && (
          <Section title="Analysis notes">
            <ul className="space-y-1.5 text-sm text-muted-foreground">{impact.notices.filter((n) => n.severity === "info").map((n) => <li key={n.code}>{n.message}</li>)}</ul>
          </Section>
        )}
        <Section title="Analysis limits" description="Bounds applied to the search and what they cut off.">
          <KeyValue items={[
            ["Maximum depth", `${impact.limits.max_depth} hops${impact.limits.depth_truncated ? ` · ${impact.limits.depth_truncated} continuations not followed (strongest ${score(impact.limits.depth_truncated_best)})` : " · nothing cut off"}`],
            ["Impact threshold", `${score(impact.limits.min_impact)} (exact: weaker paths cannot strengthen later)`],
            ["Entity budget", impact.limits.visit_truncated ? `stopped at ${impact.limits.max_visited}; omitted entities score ≤ ${score(impact.limits.omitted_upper_bound)}` : `${impact.limits.max_visited} (not reached)`],
            ["Search work", `${num(impact.stats.labels_popped)} states expanded · ${num(impact.stats.edges_scanned)} edges scanned`],
          ]} />
        </Section>
      </div>
    </div>
  )
}

function AiNarrative({ a }: { a: Assessment }) {
  const ai = a.ai
  const n = ai?.narrative
  return (
    <Section title={<span className="inline-flex items-center gap-2">AI explanation <span className="rounded bg-muted px-1.5 py-0.5 text-[10.5px] font-semibold tracking-wide text-muted-foreground uppercase">AI</span></span>}
      description="Generated by a local model from the deterministic results and validated against them. Labels show how each statement checked out.">
      {(!ai || ai.status === "pending") && <Spinner label="The model is writing the explanation. The deterministic results above are already final." />}
      {ai && ["skipped", "unavailable", "error"].includes(ai.status) && (
        <p className="text-sm text-muted-foreground">{ai.status === "skipped" ? "Not run" : ai.status === "unavailable" ? "Model unavailable" : "Model error"}: {ai.reason ?? ai.errors?.map((e) => e.detail).join("; ") ?? "no reason given"}. Everything else on this page is computed without AI.</p>
      )}
      {n && (
        <div className="space-y-4">
          <div>
            <div className="mb-1.5 flex items-center gap-2"><span className="text-xs font-medium text-muted-foreground">Summary</span><EvidenceLabelBadge label={n.summary_check.label} reasons={n.summary_check.reasons} /></div>
            <p className="text-sm leading-relaxed">{n.summary}</p>
          </div>
          {n.claims.length > 0 && (
            <div>
              <div className="mb-1.5 text-xs font-medium text-muted-foreground">Claims</div>
              <ul className="space-y-2">{n.claims.map((c, i) => (
                <li key={i} className="flex items-start gap-2 text-sm"><EvidenceLabelBadge label={c.label} reasons={c.reasons} /><span>{c.text} {c.references.length > 0 && <span className="text-xs text-muted-foreground">[{c.references.join(", ")}]</span>}</span></li>
              ))}</ul>
            </div>
          )}
          {n.mitigations.length > 0 && (
            <div>
              <div className="mb-1.5 text-xs font-medium text-muted-foreground">Suggested mitigations</div>
              <ul className="space-y-2">{n.mitigations.map((m, i) => (
                <li key={i} className="flex items-start gap-2 text-sm"><EvidenceLabelBadge label={m.label} reasons={m.reasons} /><span>{m.action}</span></li>
              ))}</ul>
            </div>
          )}
          {n.open_questions.length > 0 && <div><div className="mb-1 text-xs font-medium text-muted-foreground">Questions the model raised</div><ul className="list-disc pl-5 text-sm">{n.open_questions.map((x) => <li key={x}>{x}</li>)}</ul></div>}
          <div className="text-xs text-muted-foreground">{ai?.model} · {ai?.calls?.filter((c) => !c.cached).length ?? 0} model calls · {ms(ai?.duration_ms)}</div>
        </div>
      )}
    </Section>
  )
}

function ImpactTable({ items, names }: { items: ImpactedEntity[]; names: Record<string, string> }) {
  const [tier, setTier] = useState("all")
  const [kind, setKind] = useState("all")
  const [q, setQ] = useState("")
  const [open, setOpen] = useState<Set<string>>(new Set())
  const shown = items.filter((i) =>
    (tier === "all" || i.tier === tier) && (kind === "all" || (kind === "direct" ? i.direct : !i.direct)) &&
    (!q || i.name.toLowerCase().includes(q.toLowerCase())))
  if (!items.length) return <EmptyState title="Nothing is impacted above the threshold" />
  return (
    <Section dense>
      <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
        <Input className="w-56" placeholder="Filter by name…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter impacted entities" />
        <Select value={tier} onValueChange={setTier}><SelectTrigger className="w-48" aria-label="Tier"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="all">All tiers</SelectItem><SelectItem value="impacted">Impacted</SelectItem><SelectItem value="at_risk_if_unmitigated">At risk if unmitigated</SelectItem></SelectContent></Select>
        <Select value={kind} onValueChange={setKind}><SelectTrigger className="w-40" aria-label="Direct or indirect"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="all">Direct and indirect</SelectItem><SelectItem value="direct">Direct only</SelectItem><SelectItem value="indirect">Indirect only</SelectItem></SelectContent></Select>
        <span className="ml-auto text-xs text-muted-foreground">{shown.length} shown</span>
      </div>
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr className="border-b"><th className="w-8" /><th className="px-3 py-2 font-medium">Entity</th><th className="px-3 py-2 font-medium">How</th><th className="px-3 py-2 font-medium">Score</th><th className="px-3 py-2 font-medium">Reach</th>
            <th className="px-3 py-2 font-medium"><span className="inline-flex gap-1">Inputs hit <Hint>How many of the things this entity relies on are themselves affected. Several independent hits make the finding more robust.</Hint></span></th><th className="px-3 py-2 font-medium">Evidence</th></tr>
        </thead>
        <tbody>
          {shown.map((i) => {
            const isOpen = open.has(i.id)
            return (
              <Fragment key={i.id}>
                <tr className="cursor-pointer border-b hover:bg-muted/40" onClick={() => { const n = new Set(open); if (isOpen) n.delete(i.id); else n.add(i.id); setOpen(n) }}>
                  <td className="pl-3 text-muted-foreground">{isOpen ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}</td>
                  <td className="px-3 py-2"><div className="font-medium">{i.name}</div><div className="text-xs text-muted-foreground">{ENTITY_LABEL[i.type]}{i.criticality && ` · ${i.criticality}`}{i.tier !== "impacted" && " · at risk if unmitigated"}</div></td>
                  <td className="px-3 py-2"><ChannelBadge channel={i.channel} /></td>
                  <td className="px-3 py-2"><ScoreBar value={i.score} /></td>
                  <td className="px-3 py-2 text-xs">{i.direct ? <span className="font-medium">Direct</span> : `${i.min_hops} hops`}</td>
                  <td className="tnum px-3 py-2 text-xs">{i.inputs_total ? `${i.inputs_impacted} of ${i.inputs_total}` : "—"}</td>
                  <td className="px-3 py-2 text-xs">{i.path_flags.length === 0 ? <span className="text-sev-low">Confirmed</span> : <span className="text-sev-moderate">{i.path_flags.map(titleCase).join(", ")}</span>}</td>
                </tr>
                {isOpen && (
                  <tr className="border-b bg-muted/25"><td /><td colSpan={6} className="px-3 py-3">
                    <div className="mb-1 text-xs font-medium text-muted-foreground">Strongest path</div>
                    <PathView path={i.path} names={names} />
                    {i.alternative_predecessors.length > 0 && <div className="mt-2 text-xs text-muted-foreground">Also reached through: {i.alternative_predecessors.map((p) => names[p] ?? p).join(", ")}</div>}
                  </td></tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </Section>
  )
}

function PropagationGraph({ a, graph, names }: { a: Assessment; graph?: GraphPayload; names: Record<string, string> }) {
  const [sel, setSel] = useState<string | null>(null)
  const { nodes, edges } = useMemo<{ nodes: CanvasNode[]; edges: CanvasEdge[] }>(() => {
    const impact = a.result.impact
    const types = Object.fromEntries((graph?.nodes ?? []).map((n) => [n.id, n.type]))
    const ns: CanvasNode[] = impact.changed.map((c) => ({ id: c.id, label: c.name, type: c.type, role: impact.added.includes(c.id) ? "added" : "changed" }))
    for (const i of impact.impacted) ns.push({ id: i.id, label: i.name, type: i.type, role: i.tier === "impacted" ? "impacted" : "at_risk", channel: i.channel, score: i.score })
    const ids = new Set(ns.map((n) => n.id))
    const es = new Map<string, CanvasEdge>()
    for (const i of impact.impacted) {
      for (let k = 1; k < i.path.length; k++) {
        const prev = i.path[k - 1]!, cur = i.path[k]!
        if (!ids.has(prev.node)) { ids.add(prev.node); ns.push({ id: prev.node, label: names[prev.node] ?? prev.node, type: types[prev.node] ?? "system" }) }
        const e = graph?.edges.find((x) => x.id === cur.edge)
        const id = cur.edge ?? `${prev.node}>${cur.node}`
        es.set(id, { id, source: e?.source ?? prev.node, target: e?.target ?? cur.node, type: cur.relation ?? "DEPENDS_ON", status: e?.status, emphasis: true })
      }
    }
    return { nodes: ns, edges: Array.from(es.values()) }
  }, [a, graph, names])
  const selected = a.result.impact.impacted.find((i) => i.id === sel)
  return (
    <Section dense title="How the change propagates" description="Only the changed entities, everything they reach, and the strongest paths between them. Node size reflects impact score."
      actions={<GraphLegend mode="impact" />}>
      <div className="grid grid-cols-[1fr_320px]">
        <GraphCanvas nodes={nodes} edges={edges} selected={sel} onSelectNode={setSel} height={600} layout="concentric" ariaLabel="Impact propagation graph" />
        <div className="border-l p-4 text-sm">
          {selected ? (
            <div className="space-y-3">
              <div><div className="text-xs text-muted-foreground">{ENTITY_LABEL[selected.type]}</div><div className="text-base font-semibold">{selected.name}</div></div>
              <div className="flex flex-wrap gap-2"><ChannelBadge channel={selected.channel} /><ScoreBar value={selected.score} /></div>
              <PathView path={selected.path} names={names} />
              <EntityLink id={selected.id} name="Open in graph explorer" />
            </div>
          ) : <p className="text-muted-foreground">Select an entity to see the path that reaches it.</p>}
        </div>
      </div>
    </Section>
  )
}

function Governance({ a, names }: { a: Assessment; names: Record<string, string> }) {
  const { impact } = a.result
  const ai = a.ai?.policy
  return (
    <div className="grid gap-6 xl:grid-cols-2">
      <Section title="Departments affected" dense>
        {impact.departments.length === 0 ? <EmptyState title="No department recorded for the affected entities" /> : (
          <table className="w-full text-sm"><tbody>{impact.departments.map((d) => (
            <tr key={d.id} className="border-b last:border-0"><td className="px-4 py-2 font-medium">{d.name}</td><td className="px-4 py-2 text-xs text-muted-foreground">{d.entities.length} entities</td><td className="px-4 py-2"><ScoreBar value={d.max_score} /></td></tr>
          ))}</tbody></table>
        )}
      </Section>
      <Section title="Required approvals" dense description="From recorded REQUIRES_APPROVAL_FROM relationships.">
        {impact.approvals.length === 0 ? <EmptyState title="No approvals recorded for the affected entities" /> : (
          <ul className="divide-y text-sm">{impact.approvals.map((x) => (
            <li key={x.edge + x.for_entity} className="px-4 py-2"><b>{x.approver_name}</b> for {names[x.for_entity] ?? x.for_entity}<div className="text-xs text-muted-foreground">{x.reason}</div></li>
          ))}</ul>
        )}
      </Section>
      <Section title="Policies, contracts and requirements in scope" dense>
        {impact.governance.length === 0 ? <EmptyState title="None recorded" description="Either nothing governs these entities or the links are undocumented." /> : (
          <ul className="divide-y text-sm">{impact.governance.map((g) => (
            <li key={g.id} className="px-4 py-2.5">
              <div className="flex items-center justify-between gap-2"><EntityLink id={g.id} name={g.name} type={g.type} /><ScoreBar value={g.max_score} width={56} /></div>
              <div className="mt-0.5 text-xs text-muted-foreground">Applies to {g.applies_to.map((x) => names[x] ?? x).join(", ")}{g.via_owner_scope.length > 0 && ` (${g.via_owner_scope.length} through their owning team or department)`}</div>
            </li>
          ))}</ul>
        )}
      </Section>
      <Section title="Stakeholders" dense>
        <ul className="divide-y text-sm">{impact.stakeholders.map((s) => (
          <li key={s.id} className="flex items-start justify-between gap-2 px-4 py-2">
            <div><div className="font-medium">{s.name}</div><div className="text-xs text-muted-foreground">{s.roles.map(titleCase).join(", ")} · {s.entities.length} entities</div></div>
            <span className="text-xs text-muted-foreground">{ENTITY_LABEL[s.type]}</span>
          </li>
        ))}</ul>
      </Section>
      <Section title="Conflicting obligations" description="Found deterministically by comparing numeric periods in the governing documents." className="xl:col-span-2">
        {a.result.obligation_conflicts.length === 0 ? <p className="text-sm text-muted-foreground">No conflicting periods among the governing items in scope.</p> : (
          <ul className="space-y-3">{a.result.obligation_conflicts.map((c) => (
            <li key={c.entity + c.metric} className="rounded-md border border-sev-high/40 p-3 text-sm">
              <div className="font-medium">{c.explanation}</div>
              <ul className="mt-2 space-y-1.5">{c.obligations.map((o, i) => (
                <li key={i} className="text-xs"><b>{o.governing_name}</b>: <q>{o.quote}</q></li>
              ))}</ul>
            </li>
          ))}</ul>
        )}
      </Section>
      <Section className="xl:col-span-2" title={<span className="inline-flex items-center gap-2">Policy and contract review <span className="rounded bg-muted px-1.5 py-0.5 text-[10.5px] font-semibold tracking-wide text-muted-foreground uppercase">AI</span></span>}
        description="The model reads only the passages retrieved for the governing items in scope. Each finding must quote its source; quotes are checked word for word.">
        {!ai && (a.ai?.status === "pending" ? <Spinner label="Reviewing policy text…" /> : <p className="text-sm text-muted-foreground">{a.ai?.reason ?? (impact.governance.length ? "Not run." : "No governing item in scope, so no policy text needed interpreting.")}</p>)}
        {ai && ai.status !== "ok" && <p className="text-sm text-muted-foreground">{ai.reason}</p>}
        {ai && ai.findings.length > 0 && (
          <ul className="space-y-3">{ai.findings.map((f, i) => (
            <li key={i} className="rounded-md border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2"><EvidenceLabelBadge label={f.label} reasons={f.reasons} /><span className="font-medium">{f.governing_name}</span><span className="text-xs text-muted-foreground">{titleCase(f.kind)} · {f.reference}</span></div>
              <p className="mt-1.5">{f.concern}</p>
              <blockquote className="mt-1.5 border-l-2 border-primary/40 pl-3 text-xs text-muted-foreground">{f.quote}</blockquote>
            </li>
          ))}</ul>
        )}
      </Section>
      {(impact.cycles.length > 0 || impact.spofs.length > 0) && (
        <Section title="Structural risks among affected entities" className="xl:col-span-2">
          <div className="grid gap-6 md:grid-cols-2">
            <div><div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Dependency cycles</div>
              {impact.cycles.length === 0 ? <p className="text-sm text-muted-foreground">None</p> : impact.cycles.map((c) => <p key={c.nodes.join()} className="text-sm">{[...c.cycle, c.cycle[0]].map((n) => names[n!] ?? n).join(" → ")}</p>)}</div>
            <div><div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Single points of failure</div>
              {impact.spofs.length === 0 ? <p className="text-sm text-muted-foreground">None</p> : impact.spofs.map((s) => <p key={s.id} className="text-sm">{s.name} <span className="text-xs text-muted-foreground">— {s.processes.length} critical processes, redundancy {s.status === "confirmed" ? "none" : "not assessed"}</span></p>)}</div>
          </div>
        </Section>
      )}
    </div>
  )
}

function StrategiesSummary({ a }: { a: Assessment }) {
  const sim = a.result.simulation!
  return (
    <Section title="Implementation strategies compared" description={`Each strategy is a sequence of graph changes applied to version ${sim.base_version} and analysed by the same engine. The base graph was verified unchanged.`}
      actions={<Button size="sm" variant="outline" asChild><Link to={`/simulations?target=${encodeURIComponent(a.result.impact.change.targets[0] ?? "")}`}>Open in simulation workspace</Link></Button>}>
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="py-2 font-medium">Strategy</th><th className="py-2 font-medium">Phases</th><th className="py-2 font-medium">Peak risk</th><th className="py-2 font-medium">Peak material impact</th><th className="py-2 font-medium">Cut-overs without fallback</th><th className="py-2 font-medium">New single points of failure</th></tr></thead>
        <tbody>{sim.strategies.map((s) => (
          <tr key={s.key} className="border-b last:border-0">
            <td className="py-2 font-medium">{s.name}{sim.recommendation.strategy === s.key && <span className="ml-2 rounded bg-sev-low/15 px-1.5 py-0.5 text-[11px] font-semibold text-sev-low">Lowest risk</span>}</td>
            <td className="tnum py-2">{s.comparison.phases}</td>
            <td className="py-2"><BandBadge band={s.comparison.peak_risk_band} score={s.comparison.peak_risk} /></td>
            <td className="tnum py-2">{s.comparison.peak_material_impacted}</td>
            <td className="tnum py-2">{s.comparison.cutovers_without_fallback}</td>
            <td className="py-2 text-xs">{s.comparison.new_spofs.length ? s.comparison.new_spofs.join(", ") : "None"}</td>
          </tr>
        ))}</tbody>
      </table>
      <p className="mt-3 text-xs text-muted-foreground">Ranking basis: {sim.recommendation.basis}.</p>
    </Section>
  )
}

function TraceView({ a }: { a: Assessment }) {
  const t = a.trace
  const icon = (s: string) => s === "done" ? <CheckCircle2 className="size-4 text-sev-low" /> : s === "failed" ? <XCircle className="size-4 text-destructive" /> : s === "cached" ? <RefreshCw className="size-4 text-primary" /> : s === "queued" ? <Loader2 className="size-4 animate-spin text-primary" /> : <span className="inline-block size-4 rounded-full border-2 border-muted-foreground/30" />
  return (
    <div className="grid gap-6 xl:grid-cols-[1.4fr_1fr]">
      <Section title="Operations the planner selected and skipped" dense>
        <ol className="divide-y">{t.operations.map((o, i) => (
          <li key={i} className={`flex items-start gap-3 px-4 py-2.5 ${o.selected ? "" : "opacity-70"}`}>
            <span className="mt-0.5">{icon(o.status)}</span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2 text-sm"><span className="font-medium">{titleCase(o.name)}</span><span className="rounded border px-1 text-[10.5px] text-muted-foreground uppercase">{o.category}</span><span className="text-xs text-muted-foreground">{titleCase(o.status)}</span></div>
              <div className="text-xs text-muted-foreground">{o.reason}</div>
            </div>
            <span className="tnum shrink-0 text-xs text-muted-foreground">{o.duration_ms !== null ? ms(o.duration_ms) : ""}</span>
          </li>
        ))}</ol>
      </Section>
      <div className="space-y-6">
        <Section title="Summary">
          <KeyValue items={[
            ["Request", titleCase(t.request_class ?? "structured change")],
            ["Interpreted by", t.interpretation ? titleCase(t.interpretation.method) : "—"],
            ["Deterministic time", ms(t.timing?.deterministic_ms)],
            ["Total time", ms(t.total_ms)],
            ["AI time", t.ai_ms !== undefined ? ms(t.ai_ms) : "—"],
            ["Model calls", `${t.llm?.calls ?? 0}${t.llm?.cached_calls ? ` (+${t.llm.cached_calls} from cache)` : ""}`],
            ["Tokens", t.llm?.prompt_tokens !== undefined ? `${num(t.llm.prompt_tokens)} in · ${num(t.llm.completion_tokens)} out` : "—"],
            ["Stored result", String(t.cache?.assessment ?? "—")],
            ["Budget", t.budget ? `${t.budget.seconds}s · ${t.budget.max_llm_calls} model calls` : "—"],
          ]} />
        </Section>
        {t.graph_stats && (
          <Section title="Traversal statistics">
            <KeyValue items={Object.entries(t.graph_stats).map(([k, v]) => [titleCase(k), num(v)])} />
          </Section>
        )}
      </div>
    </div>
  )
}

interface Reproduction { match: boolean; stored_hash: string; recomputed_hash: string; graph_fingerprint_match: boolean; engine_version_match: boolean; config_hash_match: boolean; duration_ms: number; explanation?: string }

function ReviewPanel({ a, onChanged }: { a: Assessment; onChanged: () => void }) {
  const { user, can } = useAuth()
  const qc = useQueryClient()
  const [comment, setComment] = useState("")
  const review = useMutation({
    mutationFn: (decision: string) => api.post(`/assessments/${a.id}/review`, { decision, comment, expected_row_version: a.row_version }),
    onSuccess: () => { setComment(""); onChanged(); qc.invalidateQueries({ queryKey: ["dashboard"] }) },
  })
  const repro = useMutation({ mutationFn: () => api.post<Reproduction>(`/assessments/${a.id}/reproduce`) })
  const own = user?.username === a.created_by && user?.role !== "admin"
  return (
    <div className="grid gap-6 xl:grid-cols-2">
      <Section title="Review decision" description="Approval records the decision; Ripple never executes the change.">
        <div className="space-y-3">
          <div className="text-sm">Status: <b className="capitalize">{titleCase(a.status)}</b></div>
          {can("approve") && !own ? (
            <>
              <Textarea rows={3} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment (required to approve or reject)" aria-label="Review comment" />
              <div className="flex gap-2">
                <Button onClick={() => review.mutate("approve")} disabled={review.isPending || !comment.trim()}>Approve</Button>
                <Button variant="outline" onClick={() => review.mutate("reject")} disabled={review.isPending || !comment.trim()}>Reject</Button>
                <Button variant="ghost" onClick={() => review.mutate("comment")} disabled={review.isPending || !comment.trim()}>Comment only</Button>
              </div>
            </>
          ) : (
            <p className="text-sm text-muted-foreground">{own ? "You created this assessment, so someone else must approve it." : "Only reviewers can approve or reject."}</p>
          )}
          {review.isError && <p className="text-sm text-destructive" role="alert">{review.error instanceof ApiError && review.error.status === 409 ? "The assessment changed since you opened it. Reload and try again." : (review.error as Error).message}</p>}
          <ul className="divide-y border-t pt-2 text-sm">
            {a.reviews.length === 0 && <li className="py-2 text-muted-foreground">No decisions yet.</li>}
            {a.reviews.map((r) => (
              <li key={r.id} className="py-2"><b className="capitalize">{r.decision}</b> by {r.actor} · <span className="text-muted-foreground">{when(r.created_at)}</span>{r.comment && <p className="mt-0.5 text-muted-foreground">{r.comment}</p>}</li>
            ))}
          </ul>
        </div>
      </Section>
      <Section title="Reproduce this result" description={`Recomputes from graph version ${a.graph_version} and the stored configuration snapshot, then compares hashes byte for byte.`}>
        <Button variant="outline" onClick={() => repro.mutate()} disabled={repro.isPending}>{repro.isPending ? <Loader2 className="animate-spin" /> : <RefreshCw />} Reproduce</Button>
        {repro.data && (
          <div className={`mt-4 rounded-md border p-3 text-sm ${repro.data.match ? "border-sev-low/40 bg-sev-low/5" : "border-sev-high/40 bg-sev-high/5"}`}>
            <div className="font-medium">{repro.data.match ? "Identical result reproduced" : `Different result: ${repro.data.explanation}`}</div>
            <div className="mt-2"><KeyValue items={[
              ["Stored hash", <Mono key="a">{repro.data.stored_hash.slice(0, 20)}…</Mono>],
              ["Recomputed", <Mono key="b">{repro.data.recomputed_hash.slice(0, 20)}…</Mono>],
              ["Graph history", repro.data.graph_fingerprint_match ? "unchanged" : "differs"],
              ["Engine / config", `${repro.data.engine_version_match ? "same engine" : "engine changed"} · ${repro.data.config_hash_match ? "same configuration" : "configuration changed"}`],
              ["Time", ms(repro.data.duration_ms)],
            ]} /></div>
          </div>
        )}
        {repro.isError && <p className="mt-2 text-sm text-destructive">{(repro.error as Error).message}</p>}
      </Section>
    </div>
  )
}
