import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CheckCircle2, Loader2, Play, Plus, ShieldCheck, Trash2 } from "lucide-react"
import { useEffect, useMemo, useState } from "react"
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts"
import { Link, useNavigate, useParams, useSearchParams } from "react-router"
import { BandBadge, EmptyState, ErrorState, Hint, KeyValue, LoadingBlock, Mono, PageHeader, Section } from "@/components/common"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ApiError, api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { ago, ms, score, titleCase } from "@/lib/format"
import type { GraphEdge, GraphPayload, SimulationResult, StrategyResult } from "@/lib/types"

const STRATEGIES: Array<[string, string]> = [["immediate", "Immediate replacement"], ["phased", "Phased migration"], ["parallel", "Parallel run"], ["compat_layer", "Compatibility layer"]]
const COLORS = ["#c2410c", "#0e7490", "#7c3aed", "#15803d", "#b45309", "#475569"]
// relation types whose interface obligation points at the provider (edge target), and the reverse
const BACKWARD_CONTRACT = new Set(["DEPENDS_ON", "USES", "READS_FROM", "WRITES_TO", "INTEGRATES_WITH"])
const FORWARD_CONTRACT = new Set(["PROVIDES_SERVICE_TO", "INTEGRATES_WITH"])

interface SimRow { id: number; title: string; base_version: number; created_by: string; created_at: string; updated_at: string; result_hash: string }
interface SimRecord extends SimRow { request: SimForm & { custom: CustomScenario[] }; result: SimulationResult; row_version: number }
interface SimForm {
  title: string; target: string; replacement_name: string; compatibility: number; parity: number
  validated_parity: number; adapter_compatibility: number; strategies: string[]
}
interface CustomScenario { name: string; description: string; phases: Array<{ name: string; description: string; ops: Array<Record<string, unknown>> }> }

function slug(s: string) {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60)
}

export default function SimulationPage() {
  const { id } = useParams()
  const [params] = useSearchParams()
  const { can } = useAuth()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const list = useQuery({ queryKey: ["simulations"], queryFn: () => api.get<SimRow[]>("/simulations") })
  const record = useQuery({ queryKey: ["simulation", id], enabled: !!id, queryFn: () => api.get<SimRecord>(`/simulations/${id}`) })
  const graph = useQuery({ queryKey: ["graph"], queryFn: () => api.get<GraphPayload>("/graph") })
  const [form, setForm] = useState<SimForm>({
    title: "", target: params.get("target") ?? "legacy-billing-system", replacement_name: "", compatibility: 0, parity: 0.7,
    validated_parity: 0.95, adapter_compatibility: 0.9, strategies: STRATEGIES.map(([k]) => k),
  })
  const [custom, setCustom] = useState<CustomScenario[]>([])
  useEffect(() => {
    if (record.data) {
      const r = record.data.request
      setForm({ title: record.data.title, target: r.target, replacement_name: r.replacement_name ?? "", compatibility: r.compatibility, parity: r.parity,
        validated_parity: r.validated_parity, adapter_compatibility: r.adapter_compatibility, strategies: r.strategies })
      setCustom(r.custom ?? [])
    }
  }, [record.data])
  const nodes = graph.data?.nodes ?? []
  const target = nodes.find((n) => n.id === form.target)
  const replacementName = form.replacement_name || (target ? `New ${target.name}` : "")

  const run = useMutation({
    mutationFn: () => {
      const body = { ...form, replacement_name: replacementName, custom, title: form.title || `Replace ${target?.name ?? form.target}` }
      return id
        ? api.put<{ simulation_id: number }>(`/simulations/${id}`, { ...body, expected_row_version: record.data?.row_version })
        : api.post<{ simulation_id: number }>("/simulations", body)
    },
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["simulations"] })
      qc.invalidateQueries({ queryKey: ["simulation", String(r.simulation_id)] })
      if (!id) navigate(`/simulations/${r.simulation_id}`)
    },
  })

  return (
    <div>
      <PageHeader
        title="What-if simulation"
        description="Compare implementation strategies for replacing a system. Each strategy is a sequence of changes applied to a copy-on-write overlay of one graph version; the real graph is never modified."
        actions={id && <Button variant="outline" asChild><Link to="/simulations"><Plus /> New simulation</Link></Button>}
      />
      <div className="grid gap-6 p-8 xl:grid-cols-[360px_1fr]">
        <div className="space-y-6">
          <Section title={id ? "Edit and re-run" : "Configure"}>
            {graph.isLoading ? <LoadingBlock rows={4} /> : (
              <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); run.mutate() }}>
                <div className="space-y-1.5">
                  <Label>System to replace</Label>
                  <Select value={form.target} onValueChange={(v) => setForm({ ...form, target: v })}>
                    <SelectTrigger className="w-full" aria-label="System to replace"><SelectValue placeholder="Choose…" /></SelectTrigger>
                    <SelectContent className="max-h-80">{nodes.filter((n) => n.class === "operational").sort((a, b) => a.name.localeCompare(b.name)).map((n) => <SelectItem key={n.id} value={n.id}>{n.name}</SelectItem>)}</SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5"><Label htmlFor="repl">Replacement</Label><Input id="repl" value={form.replacement_name} placeholder={replacementName} onChange={(e) => setForm({ ...form, replacement_name: e.target.value })} /></div>
                {([["compatibility", "Interface compatibility", "Share of the old interface the replacement honours."], ["parity", "Behavioural parity", "How faithfully the replacement reproduces outputs before validation."], ["validated_parity", "Parity after parallel run", "Assumed parity once a parallel run has reconciled outputs."], ["adapter_compatibility", "Adapter compatibility", "Share of the old interface a compatibility adapter preserves."]] as const).map(([k, label, help]) => (
                  <div key={k} className="space-y-1">
                    <Label htmlFor={k} className="inline-flex gap-1.5">{label} <span className="tnum text-muted-foreground">{Math.round(form[k] * 100)}%</span><Hint>{help} This is your assumption; it is stored with the result.</Hint></Label>
                    <input id={k} type="range" min={0} max={1} step={0.05} value={form[k]} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} className="w-full accent-[var(--primary)]" />
                  </div>
                ))}
                <div className="space-y-1.5">
                  <Label>Strategies</Label>
                  {STRATEGIES.map(([k, label]) => (
                    <label key={k} className="flex items-center gap-2 text-sm"><Checkbox checked={form.strategies.includes(k)} onCheckedChange={(v) => setForm({ ...form, strategies: v ? [...form.strategies, k] : form.strategies.filter((s) => s !== k) })} />{label}</label>
                  ))}
                </div>
                {target && graph.data && <CustomBuilder graph={graph.data} target={form.target} replacementName={replacementName} compatibility={form.compatibility} scenarios={custom} onChange={setCustom} />}
                {run.isError && <p className="text-sm text-destructive" role="alert">{run.error instanceof ApiError && run.error.status === 409 ? "This simulation was changed by someone else. Reload to see their version." : (run.error as Error).message}</p>}
                {can("simulate") ? (
                  <Button type="submit" className="w-full" disabled={run.isPending || (!form.strategies.length && !custom.length)}>{run.isPending ? <Loader2 className="animate-spin" /> : <Play />} {id ? "Save and re-run" : "Run simulation"}</Button>
                ) : <p className="text-xs text-muted-foreground">Your role can view simulations but not run them.</p>}
              </form>
            )}
          </Section>
          <Section title="Saved simulations" dense>
            {list.data?.length ? (
              <ul className="divide-y text-sm">{list.data.map((s) => (
                <li key={s.id}><Link to={`/simulations/${s.id}`} className={`block px-4 py-2 hover:bg-muted/50 ${String(s.id) === id ? "bg-accent" : ""}`}><div className="truncate font-medium">{s.title}</div><div className="text-xs text-muted-foreground">graph v{s.base_version} · {s.created_by} · {ago(s.updated_at)}</div></Link></li>
              ))}</ul>
            ) : <EmptyState title="No saved simulations" />}
          </Section>
        </div>
        <div className="min-w-0">
          {id && record.isLoading && <LoadingBlock rows={10} />}
          {id && record.isError && <ErrorState error={record.error} />}
          {!id && !run.data && <EmptyState title="Run a simulation to compare strategies" description="Defaults compare immediate replacement, phased migration, a parallel run and a temporary compatibility layer." />}
          {record.data && <Results res={record.data.result} names={Object.fromEntries(nodes.map((n) => [n.id, n.name]))} />}
        </div>
      </div>
    </div>
  )
}

function consumersOf(graph: GraphPayload, target: string): Array<{ edge: GraphEdge; consumer: string }> {
  const out: Array<{ edge: GraphEdge; consumer: string }> = []
  for (const e of graph.edges) {
    if (e.target === target && BACKWARD_CONTRACT.has(e.type)) out.push({ edge: e, consumer: e.source })
    else if (e.source === target && FORWARD_CONTRACT.has(e.type)) out.push({ edge: e, consumer: e.target })
  }
  return out.sort((a, b) => a.consumer.localeCompare(b.consumer))
}

function CustomBuilder({ graph, target, replacementName, compatibility, scenarios, onChange }: {
  graph: GraphPayload; target: string; replacementName: string; compatibility: number
  scenarios: CustomScenario[]; onChange: (s: CustomScenario[]) => void
}) {
  const consumers = useMemo(() => consumersOf(graph, target), [graph, target])
  const names = useMemo(() => Object.fromEntries(graph.nodes.map((n) => [n.id, n.name])), [graph])
  const [open, setOpen] = useState(false)
  const [assign, setAssign] = useState<Record<string, string>>({})
  const [decom, setDecom] = useState("3")
  const [name, setName] = useState("Custom scenario")
  const tnode = graph.nodes.find((n) => n.id === target)!
  const build = (): CustomScenario => {
    const newId = `${slug(replacementName)}-custom`
    const phases: CustomScenario["phases"] = []
    for (const k of ["1", "2", "3"]) {
      const ops: Array<Record<string, unknown>> = []
      if (k === "1") ops.push({ op: "AddEntity", entity: { id: newId, name: replacementName, type: tnode.type, criticality: tnode.criticality, redundancy: "unknown", attributes: { proposed: true } } })
      for (const c of consumers) if ((assign[c.edge.id] ?? "1") === k) ops.push({ op: "Retarget", edge_id: c.edge.id, old_endpoint: target, new_endpoint: newId, compatibility: Math.round(compatibility * 1e6) })
      if (decom === k) ops.push({ op: "RemoveEntity", entity_id: target })
      if (ops.length) phases.push({ name: `Phase ${k}`, description: "", ops })
    }
    return { name, description: "Built in the scenario builder", phases }
  }
  return (
    <div className="space-y-2 border-t pt-3">
      <div className="flex items-center justify-between"><Label>Custom scenarios</Label><Button type="button" size="xs" variant="outline" onClick={() => setOpen(!open)}><Plus /> Build</Button></div>
      {scenarios.map((s, i) => (
        <div key={i} className="flex items-center justify-between rounded-md border px-2 py-1.5 text-sm"><span className="truncate">{s.name} <span className="text-xs text-muted-foreground">· {s.phases.length} phases</span></span>
          <button type="button" aria-label={`Remove ${s.name}`} onClick={() => onChange(scenarios.filter((_, j) => j !== i))} className="text-muted-foreground hover:text-destructive"><Trash2 className="size-3.5" /></button></div>
      ))}
      {open && (
        <div className="space-y-2 rounded-md border bg-muted/30 p-3">
          <Input value={name} onChange={(e) => setName(e.target.value)} aria-label="Scenario name" />
          <div className="text-xs text-muted-foreground">Move each consumer of {tnode.name} in phase…</div>
          <ul className="max-h-56 space-y-1 overflow-y-auto">
            {consumers.map((c) => (
              <li key={c.edge.id} className="flex items-center justify-between gap-2 text-xs">
                <span className="truncate">{names[c.consumer]}</span>
                <select className="rounded border bg-card px-1 py-0.5" value={assign[c.edge.id] ?? "1"} onChange={(e) => setAssign({ ...assign, [c.edge.id]: e.target.value })} aria-label={`Phase for ${names[c.consumer]}`}>
                  <option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="never">never</option>
                </select>
              </li>
            ))}
          </ul>
          <div className="flex items-center justify-between text-xs"><span>Switch off {tnode.name} in phase</span>
            <select className="rounded border bg-card px-1 py-0.5" value={decom} onChange={(e) => setDecom(e.target.value)} aria-label="Decommission phase"><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="never">never</option></select></div>
          <Button type="button" size="sm" className="w-full" onClick={() => { onChange([...scenarios, build()]); setOpen(false) }}>Add scenario</Button>
        </div>
      )}
    </div>
  )
}

function Results({ res, names }: { res: SimulationResult; names: Record<string, string> }) {
  const strategies = res.strategies
  const best = res.recommendation.strategy
  const maxPhases = Math.max(...strategies.map((s) => s.phases.length))
  const riskSeries = Array.from({ length: maxPhases }, (_, i) => {
    const row: Record<string, number | string | null> = { phase: `Phase ${i + 1}` }
    for (const s of strategies) row[s.name] = s.phases[i] ? Number(((s.phases[i]!.risk_score ?? 0) / 1e6).toFixed(3)) : null
    return row
  })
  const impactSeries = strategies.map((s) => ({ name: s.name, peak: s.comparison.peak_material_impacted, distinct: s.comparison.distinct_impacted }))
  const rows: Array<[string, (s: StrategyResult) => React.ReactNode, string?]> = [
    ["Peak risk index", (s) => <BandBadge band={s.comparison.peak_risk_band} score={s.comparison.peak_risk} />, "Highest risk index across the strategy's phases."],
    ["Phases", (s) => s.comparison.phases],
    ["Peak material impact", (s) => s.comparison.peak_material_impacted, "Most entities impacted at 0.50 or more in any single phase."],
    ["Entities impacted overall", (s) => s.comparison.distinct_impacted],
    ["Cut-overs without fallback", (s) => s.comparison.cutovers_without_fallback, "Phases that move consumers and switch the old system off at the same time."],
    ["Broken dependencies", (s) => s.comparison.broken_dependencies, "Dependents still attached to something that has been switched off."],
    ["Relationships added / removed", (s) => `${s.comparison.added_relationships} / ${s.comparison.removed_relationships}`],
    ["New single points of failure", (s) => s.comparison.new_spofs.length ? s.comparison.new_spofs.map((x) => names[x] ?? x).join(", ") : "None"],
    ["Compliance checks", (s) => s.comparison.compliance_checks.length],
    ["Mitigation actions", (s) => s.comparison.mitigation_actions],
  ]
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-sev-low/40 bg-sev-low/5 px-4 py-3">
        <div className="flex items-start gap-3"><CheckCircle2 className="mt-0.5 size-4 text-sev-low" />
          <div><div className="text-sm font-medium">Lowest risk: {strategies.find((s) => s.key === best)?.name}</div><div className="text-xs text-muted-foreground">Ranked by {res.recommendation.basis}.</div></div></div>
        <div className="flex items-center gap-2 text-xs text-muted-foreground"><ShieldCheck className="size-4 text-sev-low" /> Base graph v{res.base_version} verified unchanged <Mono>{res.base_fingerprint.slice(0, 10)}</Mono></div>
      </div>
      <Section dense title="Side-by-side comparison">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b text-left"><th className="px-4 py-2" />{strategies.map((s) => <th key={s.key} className="px-4 py-2 font-semibold">{s.name}{s.key === best && <span className="ml-1.5 text-[11px] font-semibold text-sev-low">★</span>}</th>)}</tr></thead>
            <tbody>{rows.map(([label, f, help]) => (
              <tr key={label} className="border-b last:border-0"><td className="px-4 py-2 text-muted-foreground"><span className="inline-flex gap-1.5">{label}{help && <Hint>{help}</Hint>}</span></td>{strategies.map((s) => <td key={s.key} className="tnum px-4 py-2">{f(s)}</td>)}</tr>
            ))}</tbody>
          </table>
        </div>
      </Section>
      <div className="grid gap-6 2xl:grid-cols-2">
        <Section title="Risk index by phase">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={riskSeries} margin={{ left: -10, right: 10, top: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" /><XAxis dataKey="phase" fontSize={11} /><YAxis domain={[0, 1]} fontSize={11} />
              <RTooltip /><Legend wrapperStyle={{ fontSize: 12 }} />
              {strategies.map((s, i) => <Line key={s.key} dataKey={s.name} stroke={COLORS[i % COLORS.length]} strokeWidth={2} dot connectNulls={false} isAnimationActive={false} />)}
            </LineChart>
          </ResponsiveContainer>
        </Section>
        <Section title="Disruption">
          <ResponsiveContainer width="100%" height={260}>
            <BarChart data={impactSeries} margin={{ left: -10, right: 10, top: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" /><XAxis dataKey="name" fontSize={11} /><YAxis fontSize={11} allowDecimals={false} />
              <RTooltip /><Legend wrapperStyle={{ fontSize: 12 }} />
              <Bar dataKey="peak" name="Peak material impact" fill="#c2410c" isAnimationActive={false} /><Bar dataKey="distinct" name="Impacted overall" fill="#94a3b8" isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </Section>
      </div>
      {strategies.map((s, i) => (
        <Section key={s.key} title={<span className="inline-flex items-center gap-2"><span className="size-2.5 rounded-full" style={{ background: COLORS[i % COLORS.length] }} />{s.name}</span>} description={s.description} dense>
          <div className="border-b px-4 py-2 text-xs text-muted-foreground">Assumptions: {Object.entries(s.assumptions).map(([k, v]) => `${titleCase(k)} ${typeof v === "number" && v > 1 && v <= 1_000_000 && k !== "consumers" && k !== "waves" ? `${Math.round(v / 10000)}%` : String(v)}`).join(" · ")}</div>
          <ol className="divide-y">{s.phases.map((p, j) => (
            <li key={j} className="grid gap-3 px-4 py-3 md:grid-cols-[200px_1fr_auto]">
              <div><div className="text-sm font-medium">{j + 1}. {p.name}</div><div className="text-xs text-muted-foreground">{p.description}</div><div className="mt-1 text-xs text-muted-foreground">{p.ops.length} graph changes</div></div>
              <div className="text-xs">
                {p.top_impacted.length ? <span>Most affected: {p.top_impacted.slice(0, 5).map((t) => `${t.name} (${score(t.score)})`).join(", ")}</span> : <span className="text-muted-foreground">Nothing impacted above the threshold.</span>}
                {p.broken_dependencies.length > 0 && <div className="mt-1 text-sev-critical">{p.broken_dependencies.length} dependencies left attached to a switched-off system</div>}
                {p.new_spofs.length > 0 && <div className="mt-1 text-sev-high">New single point of failure: {p.new_spofs.map((x) => names[x] ?? x).join(", ")}</div>}
              </div>
              <div className="flex flex-col items-end gap-1"><BandBadge band={p.risk_band} score={p.risk_score} /><span className="tnum text-xs text-muted-foreground">{p.material_impacted} material · {p.impacted} total</span></div>
            </li>
          ))}</ol>
        </Section>
      ))}
      <Section title="Before and after">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="py-1.5" /><th className="py-1.5 font-medium">Today</th>{strategies.map((s) => <th key={s.key} className="py-1.5 font-medium">{s.name}</th>)}</tr></thead>
          <tbody>{(["entities", "relationships", "spofs", "cycles"] as const).map((k) => (
            <tr key={k} className="border-b last:border-0"><td className="py-1.5 text-muted-foreground">{k === "spofs" ? "Single points of failure" : titleCase(k)}</td><td className="tnum py-1.5">{strategies[0]?.comparison.before[k]}</td>{strategies.map((s) => <td key={s.key} className="tnum py-1.5">{s.comparison.after[k]}</td>)}</tr>
          ))}</tbody>
        </table>
        <div className="mt-3"><KeyValue items={[["Result hash", <Mono key="h">{res.result_hash.slice(0, 20)}…</Mono>], ["Computed in", ms(res.duration_ms)]]} /></div>
      </Section>
    </div>
  )
}
