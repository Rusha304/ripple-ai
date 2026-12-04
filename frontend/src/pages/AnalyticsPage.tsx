import { useQuery } from "@tanstack/react-query"
import { Link } from "react-router"
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts"
import { EmptyState, ErrorState, Hint, KeyValue, LoadingBlock, Metric, PageHeader, Section } from "@/components/common"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { api } from "@/lib/api"
import { ago, ms, num, titleCase } from "@/lib/format"
import type { AiStatus, Percentiles, Trace } from "@/lib/types"

interface Summary {
  api: { routes: Array<{ route: string } & Percentiles>; all: Percentiles; errors: number }
  graph_analysis: Percentiles & { series: Array<{ at: string; ms: number; kind: string }> }
  simulation: Percentiles
  ai: { calls: number; cached_calls: number; latency: Percentiles; prompt_tokens: number; completion_tokens: number; by_task: Record<string, Percentiles>; status: AiStatus }
  cache: { assessment_hits: number; assessment_requests: number; assessment_hit_rate: number | null; llm: { entries: number; hits: number }; graph: { hits: number; misses: number } }
  ingestion: { processed: number; failed: number; duplicates_skipped: number; unchanged_skipped: number; rejected: number; latency: Percentiles }
  planner: { requests: number; by_outcome: Record<string, number> }
  memory: { peak_rss_mb: number }
}

type ResultFile = { file: string } & Record<string, unknown>

export default function AnalyticsPage() {
  const s = useQuery({ queryKey: ["analytics"], queryFn: () => api.get<Summary>("/analytics/summary"), refetchInterval: 15_000 })
  const traces = useQuery({ queryKey: ["traces"], queryFn: () => api.get<Array<{ assessment_id: number; title: string; created_at: string; trace: Trace; ai_status: string | null }>>("/analytics/traces?limit=25") })
  const bench = useQuery({ queryKey: ["benchmarks"], queryFn: () => api.get<ResultFile[]>("/analytics/benchmarks") })
  const evals = useQuery({ queryKey: ["evaluation"], queryFn: () => api.get<ResultFile[]>("/analytics/evaluation") })
  const d = s.data
  return (
    <div>
      <PageHeader title="Engineering analytics" description="Measured on this machine from recorded requests, benchmark runs and evaluation runs. Nothing here is estimated or hardcoded; an empty panel means nothing has been measured yet." />
      <div className="p-8">
        <Tabs defaultValue="live">
          <TabsList>
            <TabsTrigger value="live">Live system</TabsTrigger>
            <TabsTrigger value="benchmarks">Benchmarks</TabsTrigger>
            <TabsTrigger value="evaluation">Evaluation</TabsTrigger>
            <TabsTrigger value="traces">Execution traces</TabsTrigger>
          </TabsList>
          <TabsContent value="live" className="mt-4">
            {s.isLoading && <LoadingBlock rows={8} />}
            {s.isError && <ErrorState error={s.error} onRetry={() => s.refetch()} />}
            {d && (
              <div className="space-y-6">
                <Section>
                  <div className="grid grid-cols-2 gap-6 md:grid-cols-3 xl:grid-cols-6">
                    <Metric label="API requests" value={num(d.api.all.n)} hint={`median ${ms(d.api.all.median)} · p95 ${ms(d.api.all.p95)}`} />
                    <Metric label="Graph analysis" value={ms(d.graph_analysis.median)} hint={`median of ${num(d.graph_analysis.n)} · p95 ${ms(d.graph_analysis.p95)}`} />
                    <Metric label="Model calls" value={num(d.ai.calls)} hint={`${num(d.ai.cached_calls)} served from cache`} />
                    <Metric label="Model latency" value={ms(d.ai.latency.median)} hint={`p95 ${ms(d.ai.latency.p95)}`} />
                    <Metric label="Stored-result reuse" value={d.cache.assessment_hit_rate === null ? "—" : `${Math.round(d.cache.assessment_hit_rate * 100)}%`} hint={`${d.cache.assessment_hits} of ${d.cache.assessment_requests} assessment requests`} />
                    <Metric label="Peak memory" value={`${d.memory.peak_rss_mb} MB`} hint="resident set size of the API process" />
                  </div>
                </Section>
                <div className="grid gap-6 xl:grid-cols-2">
                  <Section title="Graph analysis time" description="Each point is one deterministic assessment (impact, risk, plan).">
                    {d.graph_analysis.series.length === 0 ? <EmptyState title="No analyses yet" /> : (
                      <ResponsiveContainer width="100%" height={220}>
                        <LineChart data={d.graph_analysis.series.map((x, i) => ({ i: i + 1, ms: x.ms, kind: x.kind }))} margin={{ left: -10, right: 10, top: 5 }}>
                          <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" /><XAxis dataKey="i" fontSize={11} /><YAxis fontSize={11} unit=" ms" /><RTooltip />
                          <Line dataKey="ms" stroke="#0e7490" strokeWidth={2} dot={false} isAnimationActive={false} />
                        </LineChart>
                      </ResponsiveContainer>
                    )}
                  </Section>
                  <Section title="AI usage" description={d.ai.status.available ? `${d.ai.status.model} via Ollama` : `Model unavailable: ${d.ai.status.reason ?? ""}`}>
                    <KeyValue items={[
                      ["Live calls", num(d.ai.calls)], ["From memo cache", num(d.ai.cached_calls)],
                      ["Tokens", `${num(d.ai.prompt_tokens)} in · ${num(d.ai.completion_tokens)} out`],
                      ...Object.entries(d.ai.by_task).map(([t, p]) => [`${titleCase(t)} latency`, `median ${ms(p.median)} · p95 ${ms(p.p95)} (n=${p.n})`] as [string, string]),
                      ["Memo entries", `${num(d.cache.llm.entries)} (${num(d.cache.llm.hits)} hits)`],
                    ]} />
                  </Section>
                  <Section title="Ingestion">
                    <KeyValue items={[
                      ["Documents processed", num(d.ingestion.processed)], ["Unchanged uploads skipped", num(d.ingestion.unchanged_skipped)],
                      ["Duplicates skipped", num(d.ingestion.duplicates_skipped)], ["Rejected uploads", num(d.ingestion.rejected)], ["Failed", num(d.ingestion.failed)],
                      ["Processing time", `median ${ms(d.ingestion.latency.median)} · p95 ${ms(d.ingestion.latency.p95)}`],
                    ]} />
                  </Section>
                  <Section title="Caches and planner">
                    <KeyValue items={[
                      ["Graph version cache", `${num(d.cache.graph.hits)} hits · ${num(d.cache.graph.misses)} loads`],
                      ["Planner requests", num(d.planner.requests)],
                      ...Object.entries(d.planner.by_outcome).map(([k, v]) => [titleCase(k.replace(":", " ")), num(v)] as [string, string]),
                      ["Simulation time", `median ${ms(d.simulation.median)} · p95 ${ms(d.simulation.p95)} (n=${d.simulation.n})`],
                      ["Server errors", num(d.api.errors)],
                    ]} />
                  </Section>
                </div>
                <Section dense title="API latency by route" description="Server-side time per request, from recorded samples.">
                  <table className="w-full text-sm">
                    <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="px-4 py-2 font-medium">Route</th><th className="px-4 py-2 text-right font-medium">Requests</th><th className="px-4 py-2 text-right font-medium">Median</th><th className="px-4 py-2 text-right font-medium">p95</th><th className="px-4 py-2 text-right font-medium">Max</th></tr></thead>
                    <tbody>{d.api.routes.map((r) => (
                      <tr key={r.route} className="border-b last:border-0"><td className="px-4 py-1.5 font-mono text-xs">{r.route}</td><td className="tnum px-4 py-1.5 text-right">{r.n}</td><td className="tnum px-4 py-1.5 text-right">{ms(r.median)}</td><td className="tnum px-4 py-1.5 text-right">{r.n >= 20 ? ms(r.p95) : <span className="text-muted-foreground">n&lt;20</span>}</td><td className="tnum px-4 py-1.5 text-right">{ms(r.max)}</td></tr>
                    ))}</tbody>
                  </table>
                </Section>
              </div>
            )}
          </TabsContent>
          <TabsContent value="benchmarks" className="mt-4"><ResultFiles q={bench} empty="Run `uv run python -m benchmarks.run` to record benchmark results." /></TabsContent>
          <TabsContent value="evaluation" className="mt-4"><ResultFiles q={evals} empty="Run `uv run python -m evaluation.run` to record evaluation results." /></TabsContent>
          <TabsContent value="traces" className="mt-4">
            {traces.isLoading && <LoadingBlock rows={6} />}
            {traces.data && traces.data.length === 0 && <EmptyState title="No traces yet" />}
            {traces.data && traces.data.length > 0 && (
              <Section dense>
                <table className="w-full text-sm">
                  <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="px-4 py-2 font-medium">Assessment</th><th className="px-4 py-2 font-medium">Interpreted by</th><th className="px-4 py-2 font-medium">Operations run / skipped</th><th className="px-4 py-2 text-right font-medium">Deterministic</th><th className="px-4 py-2 text-right font-medium">AI</th><th className="px-4 py-2 text-right font-medium">Model calls</th><th className="px-4 py-2 font-medium">When</th></tr></thead>
                  <tbody>{traces.data.map((t) => (
                    <tr key={t.assessment_id} className="border-b last:border-0">
                      <td className="px-4 py-1.5"><Link className="hover:underline" to={`/assessments/${t.assessment_id}`}>#{t.assessment_id} {t.title}</Link></td>
                      <td className="px-4 py-1.5">{titleCase(t.trace.interpretation?.method ?? "—")}</td>
                      <td className="tnum px-4 py-1.5">{t.trace.operations.filter((o) => o.selected).length} / {t.trace.operations.filter((o) => !o.selected).length}</td>
                      <td className="tnum px-4 py-1.5 text-right">{ms(t.trace.timing?.deterministic_ms)}</td>
                      <td className="tnum px-4 py-1.5 text-right">{t.trace.ai_ms !== undefined ? ms(t.trace.ai_ms) : <span className="text-muted-foreground">{t.ai_status ?? "—"}</span>}</td>
                      <td className="tnum px-4 py-1.5 text-right">{t.trace.llm?.calls ?? 0}</td>
                      <td className="px-4 py-1.5 text-muted-foreground">{ago(t.created_at)}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </Section>
            )}
          </TabsContent>
        </Tabs>
      </div>
    </div>
  )
}

function ResultFiles({ q, empty }: { q: { data?: ResultFile[]; isLoading: boolean; isError: boolean; error: unknown }; empty: string }) {
  if (q.isLoading) return <LoadingBlock rows={6} />
  if (q.isError) return <ErrorState error={q.error} />
  if (!q.data?.length) return <EmptyState title="Nothing recorded yet" description={empty} />
  return (
    <div className="space-y-6">
      {q.data.map((f) => <ResultCard key={f.file} f={f} />)}
    </div>
  )
}

function ResultCard({ f }: { f: ResultFile }) {
  const title = String(f.title ?? f.file)
  const env = f.environment as Record<string, unknown> | undefined
  const tables = (f.tables as Array<{ title: string; description?: string; columns: string[]; rows: Array<Array<string | number | null>>; chart?: { x: string; y: string[]; log?: boolean } }>) ?? []
  return (
    <Section title={title} description={String(f.description ?? "")}
      actions={env && <Hint>{Object.entries(env).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}</Hint>}>
      <div className="space-y-6">
        {tables.map((t) => (
          <div key={t.title}>
            <div className="mb-1 text-sm font-medium">{t.title}</div>
            {t.description && <div className="mb-2 text-xs text-muted-foreground">{t.description}</div>}
            {t.chart && (
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={t.rows.map((r) => Object.fromEntries(t.columns.map((c, i) => [c, r[i]])))} margin={{ left: -5, right: 10, top: 5 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" /><XAxis dataKey={t.chart.x} fontSize={11} /><YAxis fontSize={11} scale={t.chart.log ? "log" : "auto"} domain={t.chart.log ? ["auto", "auto"] : undefined} allowDataOverflow />
                  <RTooltip />
                  {t.chart.y.map((y, i) => <Bar key={y} dataKey={y} fill={["#0e7490", "#c2410c", "#7c3aed", "#15803d"][i % 4]} isAnimationActive={false} />)}
                </BarChart>
              </ResponsiveContainer>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-muted-foreground"><tr className="border-b">{t.columns.map((c) => <th key={c} className="px-2 py-1.5 font-medium">{c}</th>)}</tr></thead>
                <tbody>{t.rows.map((r, i) => <tr key={i} className="border-b last:border-0">{r.map((v, j) => <td key={j} className="tnum px-2 py-1.5">{v === null ? "—" : String(v)}</td>)}</tr>)}</tbody>
              </table>
            </div>
          </div>
        ))}
        {Array.isArray(f.notes) && (f.notes as string[]).length > 0 && <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">{(f.notes as string[]).map((n) => <li key={n}>{n}</li>)}</ul>}
        {typeof f.generated_at === "string" && <div className="text-xs text-muted-foreground">Recorded {ago(f.generated_at)}</div>}
      </div>
    </Section>
  )
}
