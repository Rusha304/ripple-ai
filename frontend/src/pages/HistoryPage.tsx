import { useQuery } from "@tanstack/react-query"
import { useState } from "react"
import { Link } from "react-router"
import { BandBadge, EmptyState, ErrorState, LoadingBlock, Mono, PageHeader, Section } from "@/components/common"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { api, qs } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { KIND_LABEL, titleCase, when } from "@/lib/format"
import type { AssessmentRow } from "@/lib/types"

interface Version { version: number; base_version: number; created_at: string; actor: string; kind: string; reason: string; touched: string[]; summary: Record<string, number> }
interface Diff {
  from_version: number; to_version: number; added_entities: string[]; removed_entities: string[]; modified_entities: Array<{ id: string; fields: string[] }>
  added_relationships: string[]; removed_relationships: string[]; modified_relationships: Array<{ id: string; fields: string[] }>
}
interface AuditRow { id: number; at: string; actor: string; action: string; object_type: string; object_id: string; details: Record<string, unknown> }

export default function HistoryPage() {
  const { can } = useAuth()
  return (
    <div>
      <PageHeader title="History & audit" description="Every assessment keeps the graph version and configuration it used, so it can be reproduced. Every change to the graph is a new version." />
      <div className="p-8">
        <Tabs defaultValue="assessments">
          <TabsList>
            <TabsTrigger value="assessments">Assessments</TabsTrigger>
            <TabsTrigger value="versions">Graph versions</TabsTrigger>
            {can("audit.read") && <TabsTrigger value="audit">Audit trail</TabsTrigger>}
          </TabsList>
          <TabsContent value="assessments" className="mt-4"><Assessments /></TabsContent>
          <TabsContent value="versions" className="mt-4"><Versions /></TabsContent>
          {can("audit.read") && <TabsContent value="audit" className="mt-4"><Audit /></TabsContent>}
        </Tabs>
      </div>
    </div>
  )
}

function Assessments() {
  const q = useQuery({ queryKey: ["assessments"], queryFn: () => api.get<AssessmentRow[]>("/assessments") })
  const [text, setText] = useState("")
  const [status, setStatus] = useState("all")
  if (q.isLoading) return <LoadingBlock rows={6} />
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const rows = (q.data ?? []).filter((a) => (status === "all" || a.status === status) && (!text || a.title.toLowerCase().includes(text.toLowerCase())))
  return (
    <Section dense>
      <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
        <Input className="w-64" placeholder="Search titles…" value={text} onChange={(e) => setText(e.target.value)} aria-label="Search assessments" />
        <Select value={status} onValueChange={setStatus}><SelectTrigger className="w-44" aria-label="Status"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="all">All statuses</SelectItem><SelectItem value="pending_review">Pending review</SelectItem><SelectItem value="approved">Approved</SelectItem><SelectItem value="rejected">Rejected</SelectItem></SelectContent></Select>
      </div>
      {rows.length === 0 ? <EmptyState title="No assessments match" /> : (
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="px-4 py-2 font-medium">#</th><th className="px-4 py-2 font-medium">Change</th><th className="px-4 py-2 font-medium">Risk</th><th className="px-4 py-2 font-medium">Status</th><th className="px-4 py-2 font-medium">Graph</th><th className="px-4 py-2 font-medium">By</th><th className="px-4 py-2 font-medium">When</th><th className="px-4 py-2 font-medium">Result hash</th></tr></thead>
          <tbody>{rows.map((a) => (
            <tr key={a.id} className="border-b last:border-0 hover:bg-muted/40">
              <td className="tnum px-4 py-2 text-muted-foreground">{a.id}</td>
              <td className="px-4 py-2"><Link className="font-medium hover:underline" to={`/assessments/${a.id}`}>{a.title}</Link><div className="text-xs text-muted-foreground">{KIND_LABEL[a.spec.kind] ?? a.spec.kind}</div></td>
              <td className="px-4 py-2"><BandBadge band={a.risk_band} score={a.risk_score} /></td>
              <td className="px-4 py-2">{titleCase(a.status)}</td>
              <td className="tnum px-4 py-2">v{a.graph_version}</td>
              <td className="px-4 py-2">{a.created_by}</td>
              <td className="px-4 py-2 text-muted-foreground">{when(a.created_at)}</td>
              <td className="px-4 py-2"><Mono>{a.result_hash.slice(0, 10)}</Mono></td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </Section>
  )
}

function Versions() {
  const q = useQuery({ queryKey: ["versions"], queryFn: () => api.get<Version[]>("/graph/versions?limit=500") })
  const [from, setFrom] = useState<number | null>(null)
  const [to, setTo] = useState<number | null>(null)
  const diff = useQuery({ queryKey: ["diff", from, to], enabled: from !== null && to !== null && from !== to, queryFn: () => api.get<Diff>(`/graph/diff${qs({ from, to })}`) })
  if (q.isLoading) return <LoadingBlock rows={6} />
  if (q.isError) return <ErrorState error={q.error} />
  const versions = q.data ?? []
  return (
    <div className="grid gap-6 xl:grid-cols-[1.2fr_1fr]">
      <Section dense title="Versions" description="Select two versions to compare them.">
        <ul className="max-h-[640px] divide-y overflow-y-auto">{versions.map((v) => (
          <li key={v.version} className="flex items-start gap-3 px-4 py-2 text-sm">
            <span className="tnum w-10 shrink-0 font-medium">v{v.version}</span>
            <div className="min-w-0 flex-1"><div className="truncate">{v.reason}</div><div className="text-xs text-muted-foreground">{titleCase(v.kind)} · {v.actor} · {when(v.created_at)} · {Object.entries(v.summary).map(([k, n]) => `${n} ${k.replace(/_/g, " ")}`).join(", ")}</div></div>
            <div className="flex shrink-0 gap-1">
              <button type="button" className={`rounded border px-1.5 text-xs ${from === v.version ? "border-primary bg-accent" : ""}`} onClick={() => setFrom(v.version)}>from</button>
              <button type="button" className={`rounded border px-1.5 text-xs ${to === v.version ? "border-primary bg-accent" : ""}`} onClick={() => setTo(v.version)}>to</button>
            </div>
          </li>
        ))}</ul>
      </Section>
      <Section title="Differences" description={from !== null && to !== null ? `v${from} → v${to}` : "Choose versions"}>
        {diff.isLoading && <LoadingBlock rows={4} />}
        {diff.isError && <ErrorState error={diff.error} />}
        {diff.data && (
          <div className="space-y-3 text-sm">
            {([["Entities added", diff.data.added_entities], ["Entities removed", diff.data.removed_entities], ["Relationships added", diff.data.added_relationships], ["Relationships removed", diff.data.removed_relationships]] as const).map(([k, v]) => (
              <div key={k}><div className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{k} ({v.length})</div>{v.length > 0 && <div className="mt-1 flex flex-wrap gap-1">{v.slice(0, 40).map((x) => <Mono key={x}>{x}</Mono>)}</div>}</div>
            ))}
            <div><div className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Modified ({diff.data.modified_entities.length + diff.data.modified_relationships.length})</div>
              <ul className="mt-1 space-y-0.5 text-xs">{[...diff.data.modified_entities, ...diff.data.modified_relationships].slice(0, 40).map((m) => <li key={m.id}><Mono>{m.id}</Mono> {m.fields.join(", ")}</li>)}</ul></div>
          </div>
        )}
      </Section>
    </div>
  )
}

function Audit() {
  const [actor, setActor] = useState("")
  const q = useQuery({ queryKey: ["audit", actor], queryFn: () => api.get<AuditRow[]>(`/audit${qs({ actor: actor || undefined, limit: 500 })}`) })
  return (
    <Section dense title="Audit trail" description="Append-only: the database rejects updates and deletes on this table.">
      <div className="border-b px-4 py-3"><Input className="w-56" placeholder="Filter by user…" value={actor} onChange={(e) => setActor(e.target.value)} aria-label="Filter by user" /></div>
      {q.isLoading && <LoadingBlock rows={6} />}
      {q.isError && <ErrorState error={q.error} />}
      {q.data && (
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground"><tr className="border-b"><th className="px-4 py-2 font-medium">When</th><th className="px-4 py-2 font-medium">Who</th><th className="px-4 py-2 font-medium">Action</th><th className="px-4 py-2 font-medium">Object</th><th className="px-4 py-2 font-medium">Details</th></tr></thead>
          <tbody>{q.data.map((r) => (
            <tr key={r.id} className="border-b align-top last:border-0">
              <td className="px-4 py-1.5 whitespace-nowrap text-muted-foreground">{when(r.at)}</td><td className="px-4 py-1.5">{r.actor}</td><td className="px-4 py-1.5 font-medium">{r.action}</td>
              <td className="px-4 py-1.5">{r.object_type === "assessment" ? <Link className="hover:underline" to={`/assessments/${r.object_id}`}>{r.object_type} #{r.object_id}</Link> : `${r.object_type} ${r.object_id}`}</td>
              <td className="max-w-md truncate px-4 py-1.5 font-mono text-[11px] text-muted-foreground" title={JSON.stringify(r.details)}>{JSON.stringify(r.details)}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </Section>
  )
}
