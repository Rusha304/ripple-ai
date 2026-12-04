import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowDownToLine, ArrowUpFromLine, FilePlus2, Pencil, Search, Waypoints, X } from "lucide-react"
import { useMemo, useState } from "react"
import { Link, useSearchParams } from "react-router"
import { EmptyState, ErrorState, KeyValue, LoadingBlock, Mono, PageHeader, StatusBadge } from "@/components/common"
import { type CanvasEdge, type CanvasNode, GraphCanvas, GraphLegend } from "@/components/graph/GraphCanvas"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ApiError, api, qs } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { ENTITY_LABEL, RELATION_LABEL, titleCase, when } from "@/lib/format"
import type { EntityDetail, EntityType, GraphEdge, GraphNode, GraphPayload, RelationshipDetail, VerificationStatus } from "@/lib/types"

const TYPES = Object.keys(ENTITY_LABEL) as EntityType[]
const STATUSES: VerificationStatus[] = ["confirmed", "inferred_rule", "inferred_ai", "conflicting"]

interface Neighbourhood { nodes: GraphNode[]; edges: GraphEdge[]; truncated: boolean }

export default function GraphExplorerPage() {
  const [params, setParams] = useSearchParams()
  const focus = params.get("focus")
  const initialType = params.get("type")
  const [search, setSearch] = useState("")
  const [types, setTypes] = useState<Set<EntityType>>(() => new Set(initialType ? [initialType as EntityType] : TYPES))
  const [statuses, setStatuses] = useState<Set<VerificationStatus>>(() => new Set(STATUSES))
  const [scope, setScope] = useState<{ mode: "all" | "upstream" | "downstream" | "both"; hops: number }>({ mode: "all", hops: 2 })
  const [edgeId, setEdgeId] = useState<string | null>(null)

  const graph = useQuery({ queryKey: ["graph"], queryFn: () => api.get<GraphPayload>("/graph") })
  const hood = useQuery({
    queryKey: ["hood", focus, scope.mode, scope.hops],
    enabled: !!focus && scope.mode !== "all",
    queryFn: () => api.get<Neighbourhood>(`/graph/neighbourhood/${encodeURIComponent(focus!)}${qs({ direction: scope.mode, hops: scope.hops })}`),
  })

  const names = useMemo(() => Object.fromEntries((graph.data?.nodes ?? []).map((n) => [n.id, n.name])), [graph.data])

  const { nodes, edges } = useMemo<{ nodes: CanvasNode[]; edges: CanvasEdge[] }>(() => {
    const src = scope.mode !== "all" && hood.data ? hood.data : graph.data
    if (!src) return { nodes: [], edges: [] }
    const keep = src.nodes.filter((n) => types.has(n.type) || n.id === focus)
    const ids = new Set(keep.map((n) => n.id))
    return {
      nodes: keep.map((n) => ({ id: n.id, label: n.name, type: n.type, role: n.id === focus && scope.mode !== "all" ? "focus" : "normal" })),
      edges: src.edges
        .filter((e) => ids.has(e.source) && ids.has(e.target) && statuses.has(e.status))
        .map((e) => ({ id: e.id, source: e.source, target: e.target, type: e.type, status: e.status })),
    }
  }, [graph.data, hood.data, types, statuses, scope.mode, focus])

  const matches = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (q.length < 2 || !graph.data) return []
    return graph.data.nodes.filter((n) => n.name.toLowerCase().includes(q)).slice(0, 8)
  }, [search, graph.data])

  const select = (id: string | null) => {
    const next = new URLSearchParams(params)
    if (id) next.set("focus", id)
    else next.delete("focus")
    setParams(next, { replace: true })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="Graph explorer"
        description="Entities and their typed, directed relationships. Select an entity to inspect it; dashed links are inferred and need confirmation."
        actions={graph.data && <span className="text-xs text-muted-foreground">{nodes.length} of {graph.data.nodes.length} entities · {edges.length} relationships shown</span>}
      />
      <div className="grid min-h-0 flex-1 grid-cols-[250px_1fr_380px]">
        {/* filters */}
        <aside className="min-h-0 overflow-y-auto border-r bg-card p-4" aria-label="Filters">
          <div className="relative">
            <Search className="absolute top-2.5 left-2.5 size-4 text-muted-foreground" />
            <Input className="pl-8" placeholder="Find an entity…" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Find an entity" />
          </div>
          {matches.length > 0 && (
            <ul className="mt-1 rounded-md border bg-popover text-sm shadow-sm">
              {matches.map((m) => (
                <li key={m.id}>
                  <button type="button" className="w-full truncate px-3 py-1.5 text-left hover:bg-muted" onClick={() => { select(m.id); setSearch("") }}>
                    {m.name} <span className="text-xs text-muted-foreground">{ENTITY_LABEL[m.type]}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-5">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Entity types</span>
              <button type="button" className="text-xs text-primary hover:underline" onClick={() => setTypes(types.size === TYPES.length ? new Set() : new Set(TYPES))}>
                {types.size === TYPES.length ? "None" : "All"}
              </button>
            </div>
            <div className="space-y-1.5">
              {TYPES.map((t) => (
                <label key={t} className="flex cursor-pointer items-center gap-2 text-sm">
                  <Checkbox checked={types.has(t)} onCheckedChange={(v) => {
                    const n = new Set(types)
                    if (v) n.add(t)
                    else n.delete(t)
                    setTypes(n)
                  }} />
                  {ENTITY_LABEL[t]}
                </label>
              ))}
            </div>
          </div>
          <div className="mt-5">
            <div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Relationship status</div>
            <div className="space-y-1.5">
              {STATUSES.map((s) => (
                <label key={s} className="flex cursor-pointer items-center gap-2 text-sm">
                  <Checkbox checked={statuses.has(s)} onCheckedChange={(v) => {
                    const n = new Set(statuses)
                    if (v) n.add(s)
                    else n.delete(s)
                    setStatuses(n)
                  }} />
                  <StatusBadge status={s} />
                </label>
              ))}
            </div>
          </div>
          <div className="mt-5 border-t pt-4">
            <GraphLegend mode="types" />
          </div>
        </aside>

        {/* canvas */}
        <div className="relative min-h-0 bg-background">
          {graph.isLoading && <LoadingBlock rows={6} className="p-8" />}
          {graph.isError && <ErrorState error={graph.error} onRetry={() => graph.refetch()} />}
          {scope.mode !== "all" && focus && (
            <div className="absolute top-3 left-3 z-10 flex items-center gap-2 rounded-md border bg-card px-3 py-1.5 text-xs shadow-sm">
              <Waypoints className="size-3.5 text-primary" />
              {titleCase(scope.mode)} of <b>{names[focus]}</b>, {scope.hops} hop{scope.hops > 1 ? "s" : ""}
              {hood.data?.truncated && <span className="text-sev-moderate">(truncated)</span>}
              <button type="button" aria-label="Show the whole graph" className="ml-1 text-muted-foreground hover:text-foreground" onClick={() => setScope({ ...scope, mode: "all" })}><X className="size-3.5" /></button>
            </div>
          )}
          {graph.data && nodes.length === 0 && <EmptyState title="Nothing matches the filters" description="Select more entity types or statuses." />}
          {graph.data && nodes.length > 0 && (
            <GraphCanvas nodes={nodes} edges={edges} selected={focus} onSelectNode={select} onSelectEdge={setEdgeId}
              height="100%" layout={scope.mode === "all" ? "fcose" : "breadthfirst"} ariaLabel="Organisational dependency graph" />
          )}
        </div>

        {/* inspector */}
        <aside className="min-h-0 border-l bg-card" aria-label="Entity details">
          {focus ? (
            <EntityPanel id={focus} names={names} scope={scope} setScope={setScope} onEdge={setEdgeId} />
          ) : (
            <EmptyState title="Select an entity" description="Click a node, or search by name, to see its relationships, evidence and dependents." />
          )}
        </aside>
      </div>
      <RelationshipDialog id={edgeId} names={names} onClose={() => setEdgeId(null)} />
    </div>
  )
}

function EntityPanel({ id, names, scope, setScope, onEdge }: {
  id: string
  names: Record<string, string>
  scope: { mode: "all" | "upstream" | "downstream" | "both"; hops: number }
  setScope: (s: { mode: "all" | "upstream" | "downstream" | "both"; hops: number }) => void
  onEdge: (id: string) => void
}) {
  const { can } = useAuth()
  const [editing, setEditing] = useState(false)
  const q = useQuery({ queryKey: ["entity", id], queryFn: () => api.get<EntityDetail>(`/entities/${encodeURIComponent(id)}`) })
  if (q.isLoading) return <LoadingBlock rows={8} />
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const e = q.data!
  const rels = (list: GraphEdge[], outgoing: boolean) =>
    list.length === 0 ? <p className="px-4 py-3 text-xs text-muted-foreground">None</p> : (
      <ul className="divide-y">
        {list.map((r) => (
          <li key={r.id}>
            <button type="button" onClick={() => onEdge(r.id)} className="flex w-full items-start justify-between gap-2 px-4 py-2 text-left hover:bg-muted/60">
              <span className="min-w-0 text-sm">
                <span className="text-muted-foreground italic">{outgoing ? RELATION_LABEL[r.type] : `← ${RELATION_LABEL[r.type]}`}</span>{" "}
                <span className="font-medium">{names[outgoing ? r.target : r.source] ?? (outgoing ? r.target : r.source)}</span>
              </span>
              <span className="flex shrink-0 flex-col items-end gap-0.5">
                <StatusBadge status={r.status} />
                <span className="tnum text-[11px] text-muted-foreground">{r.strength === null ? "strength ?" : `strength ${r.strength.toFixed(2)}`}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    )
  return (
    <ScrollArea className="h-full">
      <div className="border-b p-4">
        <div className="text-xs text-muted-foreground">{ENTITY_LABEL[e.type]}</div>
        <h2 className="mt-0.5 text-lg font-semibold">{e.name}</h2>
        {e.spof && (
          <div className="mt-2 rounded-md border border-sev-high/40 bg-sev-high/5 px-3 py-2 text-xs">
            <b className="text-sev-high">Single point of failure</b> for {e.spof.processes.length} critical processes ({e.spof.status === "confirmed" ? "no redundancy" : "redundancy not assessed"}).
          </div>
        )}
        <div className="mt-3">
          <KeyValue items={[
            ["Id", <Mono key="id">{e.id}</Mono>],
            ["Criticality", e.criticality ? titleCase(e.criticality) : <span className="text-muted-foreground">Not recorded</span>],
            ["Redundancy", e.redundancy === "unknown" ? <span className="text-muted-foreground">Not assessed</span> : titleCase(e.redundancy)],
            ...(e.aliases.length ? [["Also known as", e.aliases.join(", ")] as [string, string]] : []),
            ...Object.entries(e.attributes).map(([k, v]) => [titleCase(k), String(v)] as [string, string]),
          ]} />
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button size="sm" variant={scope.mode === "upstream" ? "default" : "outline"} onClick={() => setScope({ ...scope, mode: "upstream" })}><ArrowUpFromLine /> Upstream</Button>
          <Button size="sm" variant={scope.mode === "downstream" ? "default" : "outline"} onClick={() => setScope({ ...scope, mode: "downstream" })}><ArrowDownToLine /> Downstream</Button>
          <Select value={String(scope.hops)} onValueChange={(v) => setScope({ ...scope, hops: Number(v), mode: scope.mode === "all" ? "both" : scope.mode })}>
            <SelectTrigger size="sm" className="w-[92px]" aria-label="Hops"><SelectValue /></SelectTrigger>
            <SelectContent>{[1, 2, 3, 4, 5].map((h) => <SelectItem key={h} value={String(h)}>{h} hop{h > 1 ? "s" : ""}</SelectItem>)}</SelectContent>
          </Select>
        </div>
        <div className="mt-2 flex flex-wrap gap-2">
          {can("assess") && (
            <Button size="sm" variant="secondary" asChild>
              <Link to={`/assess/new?target=${encodeURIComponent(e.id)}`}><FilePlus2 /> Assess a change</Link>
            </Button>
          )}
          {can("graph.write") && <Button size="sm" variant="ghost" onClick={() => setEditing(true)}><Pencil /> Edit</Button>}
        </div>
      </div>
      <Tabs defaultValue="rels" className="gap-0">
        <TabsList className="mx-4 mt-3">
          <TabsTrigger value="rels">Relationships</TabsTrigger>
          <TabsTrigger value="evidence">Evidence ({e.evidence.length})</TabsTrigger>
          <TabsTrigger value="history">History</TabsTrigger>
        </TabsList>
        <TabsContent value="rels">
          <div className="px-4 pt-3 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Depends on / outgoing ({e.outgoing.length})</div>
          {rels(e.outgoing, true)}
          <div className="px-4 pt-3 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Dependents / incoming ({e.incoming.length})</div>
          {rels(e.incoming, false)}
        </TabsContent>
        <TabsContent value="evidence">
          {e.evidence.length === 0 ? <p className="p-4 text-sm text-muted-foreground">No direct evidence for this entity.</p> : (
            <ul className="divide-y">
              {e.evidence.map((ev) => (
                <li key={ev.id} className="px-4 py-2.5 text-sm">
                  <div className="text-xs text-muted-foreground">{titleCase(ev.method)} · {ev.document_id} v{ev.version_no}</div>
                  <blockquote className="mt-1 border-l-2 pl-2 text-xs">{ev.quote}</blockquote>
                </li>
              ))}
            </ul>
          )}
        </TabsContent>
        <TabsContent value="history">
          <ul className="divide-y text-sm">
            {e.history.map((h, i) => (
              <li key={i} className="px-4 py-2">
                <div>Graph v{String(h.valid_from)} {h.valid_to ? `→ v${String(h.valid_to)}` : "(current)"}</div>
                <div className="text-xs text-muted-foreground">{String(h.name)} · {titleCase(String(h.criticality ?? "no criticality"))} · by {String(h.modified_by)} · {when(String(h.modified_at))}</div>
              </li>
            ))}
          </ul>
        </TabsContent>
      </Tabs>
      {editing && <EditEntityDialog entity={e} onClose={() => setEditing(false)} />}
    </ScrollArea>
  )
}

function EditEntityDialog({ entity, onClose }: { entity: EntityDetail; onClose: () => void }) {
  const qc = useQueryClient()
  const [name, setName] = useState(entity.name)
  const [criticality, setCriticality] = useState(entity.criticality ?? "none")
  const [redundancy, setRedundancy] = useState(entity.redundancy)
  const save = useMutation({
    mutationFn: () => api.put(`/entities/${encodeURIComponent(entity.id)}`, {
      name, type: entity.type, criticality: criticality === "none" ? null : criticality, redundancy,
      aliases: entity.aliases, attributes: entity.attributes, description: entity.description,
      expected_row_version: entity.row_version,
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["entity", entity.id] })
      qc.invalidateQueries({ queryKey: ["graph"] })
      qc.invalidateQueries({ queryKey: ["system-status"] })
      onClose()
    },
  })
  const conflict = save.error instanceof ApiError && save.error.status === 409
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit {entity.name}</DialogTitle>
          <DialogDescription>Saving creates a new graph version; earlier versions stay readable for reproduction.</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="space-y-1.5"><Label htmlFor="ent-name">Name</Label><Input id="ent-name" value={name} onChange={(e) => setName(e.target.value)} /></div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label>Criticality</Label>
              <Select value={criticality} onValueChange={setCriticality}>
                <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>{["none", "low", "medium", "high", "critical"].map((c) => <SelectItem key={c} value={c}>{c === "none" ? "Not recorded" : titleCase(c)}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label>Redundancy</Label>
              <Select value={redundancy} onValueChange={setRedundancy}>
                <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>{["unknown", "none", "partial", "full"].map((c) => <SelectItem key={c} value={c}>{c === "unknown" ? "Not assessed" : titleCase(c)}</SelectItem>)}</SelectContent>
              </Select>
            </div>
          </div>
          {save.isError && (
            <p className="text-sm text-destructive" role="alert">
              {conflict ? "Someone else changed this entity since you opened it. Close and reopen to see their change." : (save.error as Error).message}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending || !name.trim()}>Save</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function RelationshipDialog({ id, names, onClose }: { id: string | null; names: Record<string, string>; onClose: () => void }) {
  const q = useQuery({ queryKey: ["relationship", id], enabled: !!id, queryFn: () => api.get<RelationshipDetail>(`/relationships/${encodeURIComponent(id!)}`) })
  const r = q.data
  return (
    <Dialog open={!!id} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{r ? `${names[r.source_id] ?? r.source_id} ${RELATION_LABEL[r.type]} ${names[r.target_id] ?? r.target_id}` : "Relationship"}</DialogTitle>
          <DialogDescription>Every relationship keeps the passages that support it. It stays while any live evidence or a person confirms it.</DialogDescription>
        </DialogHeader>
        {q.isLoading && <LoadingBlock rows={4} />}
        {q.isError && <ErrorState error={q.error} />}
        {r && (
          <div className="space-y-4">
            <KeyValue items={[
              ["Status", <StatusBadge key="s" status={r.status} />],
              ["Strength", r.strength === null ? "Unknown (analysed at full strength, flagged)" : r.strength.toFixed(2)],
              ["Criticality", r.criticality ? titleCase(r.criticality) : "Not recorded"],
              ["Confirmed by a person", r.manually_confirmed ? "Yes" : "No"],
              ["Id", <Mono key="id">{r.id}</Mono>],
            ]} />
            <div>
              <div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Evidence ({r.evidence.length})</div>
              <ul className="max-h-80 space-y-2 overflow-y-auto">
                {r.evidence.map((ev) => (
                  <li key={ev.id} className="rounded-md border p-3 text-sm">
                    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      <span className={ev.polarity === "refutes" ? "font-semibold text-sev-critical" : ""}>{ev.polarity === "refutes" ? "Contradicts" : "Supports"}</span>
                      · {titleCase(ev.method)} · {ev.passage?.title ?? ev.document_id ?? "manual"}
                      {ev.valid_to !== null && <span className="rounded bg-muted px-1">retired at v{ev.valid_to}</span>}
                      {ev.passage && !ev.passage.is_current && <span className="rounded bg-muted px-1">older document version</span>}
                    </div>
                    <blockquote className="mt-1.5 border-l-2 border-primary/40 pl-3">{ev.quote || ev.passage?.text}</blockquote>
                  </li>
                ))}
                {r.evidence.length === 0 && <li className="text-sm text-muted-foreground">No evidence recorded.</li>}
              </ul>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
