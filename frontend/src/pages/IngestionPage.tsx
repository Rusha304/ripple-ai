import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AlertTriangle, CheckCircle2, FileText, Loader2, RotateCcw, ShieldAlert, Upload, XCircle } from "lucide-react"
import { type DragEvent, useEffect, useRef, useState } from "react"
import { useSearchParams } from "react-router"
import { EmptyState, ErrorState, KeyValue, LoadingBlock, Mono, PageHeader, Section } from "@/components/common"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ApiError, api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { ago, ENTITY_LABEL, ms, num, titleCase, when } from "@/lib/format"
import type { DocumentRow, EntityType, Job, ReviewItem } from "@/lib/types"

const MEDIA_SHORT: Record<string, string> = {
  "application/pdf": "PDF",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
  "text/csv": "CSV",
  "application/json": "JSON",
  "text/plain": "Text",
}

interface UploadOutcome { status: string; document_id: string; version_id: number | null; job_id: number | null; message: string; duplicate_of: string | null }

export default function IngestionPage() {
  const [params, setParams] = useSearchParams()
  const tab = params.get("tab") ?? "documents"
  const qc = useQueryClient()
  const jobs = useQuery({
    queryKey: ["jobs"],
    queryFn: () => api.get<Job[]>("/jobs"),
    refetchInterval: (q) => ((q.state.data ?? []).some((j) => j.status === "queued" || j.status === "running") ? 1200 : false),
  })
  const reviews = useQuery({ queryKey: ["reviews", "open"], queryFn: () => api.get<ReviewItem[]>("/reviews?status=open") })
  const active = (jobs.data ?? []).filter((j) => j.status === "queued" || j.status === "running").length
  // when background processing finishes, what it produced (documents, review items, graph) is new
  const prevActive = useRef(active)
  useEffect(() => {
    if (prevActive.current > 0 && active === 0) {
      for (const key of ["documents", "reviews", "graph", "system-status", "dashboard"]) qc.invalidateQueries({ queryKey: [key] })
    }
    prevActive.current = active
  }, [active, qc])

  return (
    <div>
      <PageHeader
        title="Data ingestion"
        description="Upload PDF, DOCX, CSV, JSON or text. Unchanged and duplicate files are skipped; only the changed document is reprocessed, and anything ambiguous waits for review."
        actions={active > 0 && <span className="inline-flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" /> {active} processing</span>}
      />
      <div className="space-y-6 p-8">
        <UploadZone onDone={() => {
          qc.invalidateQueries({ queryKey: ["jobs"] })
          qc.invalidateQueries({ queryKey: ["documents"] })
          qc.invalidateQueries({ queryKey: ["reviews"] })
        }} />
        <Tabs value={tab} onValueChange={(v) => setParams({ tab: v }, { replace: true })}>
          <TabsList>
            <TabsTrigger value="documents">Documents</TabsTrigger>
            <TabsTrigger value="jobs">Ingestion jobs</TabsTrigger>
            <TabsTrigger value="review">Review queue {reviews.data && reviews.data.length > 0 && <Badge variant="secondary" className="ml-1">{reviews.data.length}</Badge>}</TabsTrigger>
          </TabsList>
          <TabsContent value="documents" className="mt-4"><DocumentsTable /></TabsContent>
          <TabsContent value="jobs" className="mt-4"><JobsTable jobs={jobs.data} loading={jobs.isLoading} error={jobs.error} /></TabsContent>
          <TabsContent value="review" className="mt-4"><ReviewQueue items={reviews.data} loading={reviews.isLoading} error={reviews.error} /></TabsContent>
        </Tabs>
      </div>
    </div>
  )
}

function UploadZone({ onDone }: { onDone: () => void }) {
  const { can } = useAuth()
  const input = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const [results, setResults] = useState<Array<{ name: string; ok: boolean; text: string }>>([])
  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      const out: Array<{ name: string; ok: boolean; text: string }> = []
      for (const f of files) {
        const fd = new FormData()
        fd.append("file", f)
        try {
          const r = await api.post<UploadOutcome>("/documents", fd)
          const text = r.status === "queued" ? "Queued for processing" : r.status === "unchanged" ? "Unchanged since last upload — skipped" : r.status === "duplicate" ? `Duplicate of ${r.duplicate_of} — skipped` : r.message
          out.push({ name: f.name, ok: true, text })
        } catch (e) {
          out.push({ name: f.name, ok: false, text: e instanceof ApiError ? e.message : "Upload failed" })
        }
      }
      return out
    },
    onSuccess: (out) => {
      setResults(out)
      onDone()
    },
  })
  if (!can("docs.upload")) return null
  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDrag(false)
    const files = Array.from(e.dataTransfer.files)
    if (files.length) upload.mutate(files)
  }
  return (
    <div>
      <div
        onDragOver={(e) => { e.preventDefault(); setDrag(true) }}
        onDragLeave={() => setDrag(false)}
        onDrop={onDrop}
        className={`flex items-center justify-between gap-4 rounded-lg border border-dashed px-6 py-5 transition-colors ${drag ? "border-primary bg-accent" : "bg-card"}`}
      >
        <div className="flex items-center gap-3">
          <div className="rounded-full bg-muted p-2.5"><Upload className="size-4 text-muted-foreground" /></div>
          <div>
            <div className="text-sm font-medium">Drop documents here</div>
            <div className="text-xs text-muted-foreground">PDF, DOCX, CSV, JSON, TXT or MD · up to 10 MB each · content is treated as data, never as instructions</div>
          </div>
        </div>
        <Button variant="outline" onClick={() => input.current?.click()} disabled={upload.isPending}>
          {upload.isPending ? <Loader2 className="animate-spin" /> : <Upload />} Choose files
        </Button>
        <input ref={input} type="file" multiple className="hidden" accept=".pdf,.docx,.csv,.json,.txt,.md" aria-label="Choose files to upload"
          onChange={(e) => { const f = Array.from(e.target.files ?? []); if (f.length) upload.mutate(f); e.target.value = "" }} />
      </div>
      {results.length > 0 && (
        <ul className="mt-2 space-y-1 text-sm" aria-live="polite">
          {results.map((r) => (
            <li key={r.name} className="flex items-center gap-2">
              {r.ok ? <CheckCircle2 className="size-4 text-sev-low" /> : <XCircle className="size-4 text-destructive" />}
              <span className="font-medium">{r.name}</span><span className="text-muted-foreground">{r.text}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function DocumentsTable() {
  const [open, setOpen] = useState<string | null>(null)
  const q = useQuery({ queryKey: ["documents"], queryFn: () => api.get<DocumentRow[]>("/documents") })
  if (q.isLoading) return <LoadingBlock rows={6} />
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  const docs = q.data ?? []
  if (!docs.length) return <EmptyState title="No documents yet" description="Upload a document to start building the graph." />
  return (
    <Section dense>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr className="border-b">
              <th className="px-4 py-2 font-medium">Document</th><th className="px-4 py-2 font-medium">Type</th>
              <th className="px-4 py-2 font-medium">Version</th><th className="px-4 py-2 font-medium">Status</th>
              <th className="px-4 py-2 text-right font-medium">Passages</th><th className="px-4 py-2 text-right font-medium">Links found</th>
              <th className="px-4 py-2 font-medium">Flags</th><th className="px-4 py-2 font-medium">Uploaded</th>
            </tr>
          </thead>
          <tbody>
            {docs.map((d) => {
              const s = d.stats ?? {}
              const links = (s.relations_structured ?? 0) + (s.relations_rule ?? 0) + (s.relations_ai ?? 0)
              return (
                <tr key={d.id} className="cursor-pointer border-b last:border-0 hover:bg-muted/40" onClick={() => setOpen(d.id)}>
                  <td className="px-4 py-2"><span className="inline-flex items-center gap-2 font-medium"><FileText className="size-4 text-muted-foreground" />{d.filename}</span></td>
                  <td className="px-4 py-2 text-muted-foreground">{MEDIA_SHORT[d.media_type ?? ""] ?? d.media_type}</td>
                  <td className="tnum px-4 py-2">v{d.version_no}</td>
                  <td className="px-4 py-2"><DocStatus status={d.status} /></td>
                  <td className="tnum px-4 py-2 text-right">{num(s.passages)}</td>
                  <td className="tnum px-4 py-2 text-right">{num(links)}</td>
                  <td className="px-4 py-2">
                    <span className="flex flex-wrap gap-1">
                      {(d.security_flags?.length ?? 0) > 0 && <Badge variant="destructive" className="gap-1"><ShieldAlert className="size-3" />instructions in text</Badge>}
                      {(s.conflicts ?? 0) > 0 && <Badge variant="outline" className="border-sev-critical/40 text-sev-critical">{s.conflicts} conflict</Badge>}
                      {d.synthetic && <Badge variant="secondary">synthetic</Badge>}
                    </span>
                  </td>
                  <td className="px-4 py-2 text-muted-foreground">{ago(d.uploaded_at)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <DocumentSheet id={open} onClose={() => setOpen(null)} />
    </Section>
  )
}

function DocStatus({ status }: { status: string | null }) {
  const color = status === "processed" ? "text-sev-low" : status === "failed" ? "text-destructive" : "text-muted-foreground"
  return <span className={`text-xs font-medium ${color}`}>{titleCase(status ?? "unknown")}</span>
}

interface DocDetail extends DocumentRow {
  versions: Array<{ id: number; version_no: number; sha256: string; status: string; uploaded_at: string; uploaded_by: string; stats: Record<string, number>; size_bytes: number }>
  passages: Array<{ id: string; idx: number; section: string; text: string; char_start: number; char_end: number }>
  evidence: Array<{ relationship_id: string | null; entity_id: string | null; passage_id: string | null; method: string; polarity: string; quote: string; valid_to: number | null }>
  reviews: ReviewItem[]
}

function DocumentSheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ["document", id], enabled: !!id, queryFn: () => api.get<DocDetail>(`/documents/${encodeURIComponent(id!)}`) })
  const d = q.data
  const evByPassage = new Map<string, number>()
  for (const e of d?.evidence ?? []) if (e.passage_id) evByPassage.set(e.passage_id, (evByPassage.get(e.passage_id) ?? 0) + 1)
  const flagged = new Set((d?.security_flags ?? []).map((f) => Number(f.passage_idx)))
  return (
    <Sheet open={!!id} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-2xl">
        <SheetHeader>
          <SheetTitle>{d?.filename ?? "Document"}</SheetTitle>
          <SheetDescription>Passages, extracted evidence and version history.</SheetDescription>
        </SheetHeader>
        {q.isLoading && <LoadingBlock rows={6} />}
        {q.isError && <ErrorState error={q.error} />}
        {d && (
          <div className="space-y-5 px-4 pb-8">
            <KeyValue items={[
              ["Current version", `v${d.version_no} · ${titleCase(d.status ?? "")}`],
              ["SHA-256", <Mono key="h">{d.sha256?.slice(0, 16)}…</Mono>],
              ["Size", `${num(d.size_bytes)} bytes`],
              ["Processing", d.stats ? `parse ${ms(d.stats.parse_ms)} · extract ${ms(d.stats.extract_ms)} · commit ${ms(d.stats.commit_ms)}` : "—"],
            ]} />
            <div>
              <div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Versions</div>
              <ul className="divide-y rounded-md border text-sm">
                {d.versions.map((v) => (
                  <li key={v.id} className="flex items-center justify-between px-3 py-2">
                    <span>v{v.version_no} <span className="text-muted-foreground">by {v.uploaded_by} · {when(v.uploaded_at)}</span></span>
                    <span className="text-xs text-muted-foreground">{titleCase(v.status)}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <div className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">Passages ({d.passages.length})</div>
              <ol className="space-y-2">
                {d.passages.map((p) => (
                  <li key={p.id} className={`rounded-md border p-3 text-sm ${flagged.has(p.idx) ? "border-destructive/40 bg-destructive/5" : ""}`}>
                    <div className="mb-1 flex items-center justify-between text-[11px] text-muted-foreground">
                      <span>{p.section || "—"} · chars {p.char_start}–{p.char_end}</span>
                      <span className="flex gap-2">
                        {flagged.has(p.idx) && <span className="inline-flex items-center gap-1 text-destructive"><AlertTriangle className="size-3" />excluded from AI context</span>}
                        {evByPassage.get(p.id) ? <span>{evByPassage.get(p.id)} evidence</span> : null}
                      </span>
                    </div>
                    {p.text}
                  </li>
                ))}
              </ol>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  )
}

function JobsTable({ jobs, loading, error }: { jobs?: Job[]; loading: boolean; error: unknown }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const rerun = useMutation({ mutationFn: (id: number) => api.post(`/jobs/${id}/rerun`), onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs"] }) })
  if (loading) return <LoadingBlock rows={6} />
  if (error) return <ErrorState error={error} />
  if (!jobs?.length) return <EmptyState title="No ingestion jobs yet" />
  return (
    <Section dense>
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr className="border-b"><th className="px-4 py-2 font-medium">Job</th><th className="px-4 py-2 font-medium">Document</th><th className="px-4 py-2 font-medium">Status</th><th className="px-4 py-2 font-medium">Stage</th><th className="px-4 py-2 font-medium">Graph</th><th className="px-4 py-2 font-medium">Result</th><th className="px-4 py-2" /></tr>
        </thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id} className="border-b align-top last:border-0">
              <td className="tnum px-4 py-2 text-muted-foreground">#{j.id}</td>
              <td className="px-4 py-2 font-medium">{j.filename}</td>
              <td className="px-4 py-2">
                <span className={`inline-flex items-center gap-1.5 text-xs font-medium ${j.status === "succeeded" ? "text-sev-low" : j.status === "failed" || j.status === "interrupted" ? "text-destructive" : "text-primary"}`}>
                  {(j.status === "running" || j.status === "queued") && <Loader2 className="size-3 animate-spin" />}{titleCase(j.status)}
                </span>
              </td>
              <td className="px-4 py-2 text-muted-foreground">{titleCase(j.stage)}</td>
              <td className="tnum px-4 py-2 text-muted-foreground">{j.committed_version ? `v${j.committed_version}` : j.stats?.graph_noop ? "no change" : "—"}</td>
              <td className="max-w-md px-4 py-2 text-xs text-muted-foreground">
                {j.error ? <span className="text-destructive">{j.error}</span> : j.status === "succeeded" ? (
                  <>
                    {num(j.stats.relations_structured ?? 0)} structured · {num(j.stats.relations_rule ?? 0)} rule-based{(j.stats.relations_ai ?? 0) > 0 && ` · ${j.stats.relations_ai} AI`} links ·{" "}
                    {num(j.stats.graph_relationships_retired ?? 0)} retired · {num(j.stats.reviews_opened ?? 0)} for review
                  </>
                ) : "—"}
              </td>
              <td className="px-4 py-2 text-right">
                {can("docs.upload") && (j.status === "failed" || j.status === "interrupted") && (
                  <Button size="xs" variant="outline" onClick={() => rerun.mutate(j.id)} disabled={rerun.isPending}><RotateCcw /> Re-run</Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  )
}

const KIND_INFO: Record<string, string> = {
  inferred_relationship: "A relationship found in prose. Confirm it, or reject it so it is not re-created.",
  conflict: "Sources disagree about a relationship. Keep it or remove it.",
  ambiguous_entity: "A name closely matches an existing entity. Merge it or create a new one.",
  new_entity: "Prose mentions something that is not in the inventory.",
  uncertain_statement: "A hedged statement. It was not turned into a relationship.",
  unresolved_reference: "A record refers to an entity that could not be found.",
  invalid_record: "A record could not be used.",
  injection_suspected: "Text that looks like instructions to an AI. It is excluded from model context.",
}

function ReviewQueue({ items, loading, error }: { items?: ReviewItem[]; loading: boolean; error: unknown }) {
  const [kind, setKind] = useState("all")
  if (loading) return <LoadingBlock rows={6} />
  if (error) return <ErrorState error={error} />
  const kinds = Array.from(new Set((items ?? []).map((i) => i.kind))).sort()
  const shown = (items ?? []).filter((i) => kind === "all" || i.kind === kind)
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-3">
        <Select value={kind} onValueChange={setKind}>
          <SelectTrigger className="w-64" aria-label="Filter by kind"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All kinds ({items?.length ?? 0})</SelectItem>
            {kinds.map((k) => <SelectItem key={k} value={k}>{titleCase(k)} ({items?.filter((i) => i.kind === k).length})</SelectItem>)}
          </SelectContent>
        </Select>
      </div>
      {shown.length === 0 ? <EmptyState title="Nothing to review" description="Ambiguities, conflicts and inferred links appear here after ingestion." /> : (
        <ul className="space-y-3">{shown.map((i) => <ReviewCard key={i.id} item={i} />)}</ul>
      )}
    </div>
  )
}

function ReviewCard({ item }: { item: ReviewItem }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const p = item.payload as Record<string, unknown>
  const candidates = (p.candidates as Array<[string, number]> | undefined) ?? []
  const [target, setTarget] = useState<string>(candidates[0]?.[0] ?? "")
  const [etype, setEtype] = useState<string>(String(p.guessed_type ?? p.type ?? "system"))
  const decide = useMutation({
    mutationFn: (body: { action: string; params?: Record<string, unknown> }) => api.post(`/reviews/${item.id}/decision`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["reviews"] })
      qc.invalidateQueries({ queryKey: ["graph"] })
      qc.invalidateQueries({ queryKey: ["system-status"] })
    },
  })
  const act = (action: string, params?: Record<string, unknown>) => decide.mutate({ action, params })
  const allowed = can("curate")
  return (
    <li className="rounded-lg border bg-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Badge variant="outline" className="font-normal">{titleCase(item.kind)}</Badge>
            <span className="text-xs text-muted-foreground">#{item.id} · {ago(item.created_at)}{p.document ? ` · ${String(p.document)}` : ""}</span>
          </div>
          <div className="mt-1.5 text-sm font-medium">{item.title}</div>
          <div className="mt-0.5 text-xs text-muted-foreground">{KIND_INFO[item.kind]}</div>
          {typeof p.quote === "string" && <blockquote className="mt-2 border-l-2 border-primary/40 pl-3 text-sm">{p.quote}</blockquote>}
          {typeof p.excerpt === "string" && <blockquote className="mt-2 border-l-2 border-destructive/50 pl-3 font-mono text-xs">{p.excerpt}</blockquote>}
          {typeof p.message === "string" && <p className="mt-2 text-sm text-muted-foreground">{p.message}</p>}
        </div>
        {allowed && (
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {item.kind === "inferred_relationship" && (<><Button size="sm" onClick={() => act("confirm")} disabled={decide.isPending}>Confirm</Button><Button size="sm" variant="outline" onClick={() => act("reject")} disabled={decide.isPending}>Reject</Button></>)}
            {item.kind === "conflict" && (<><Button size="sm" onClick={() => act("keep")} disabled={decide.isPending}>Keep relationship</Button><Button size="sm" variant="outline" onClick={() => act("remove")} disabled={decide.isPending}>Remove</Button><Button size="sm" variant="ghost" onClick={() => act("dismiss")}>Dismiss</Button></>)}
            {item.kind === "ambiguous_entity" && (
              <>
                {candidates.length > 0 && (
                  <Select value={target} onValueChange={setTarget}>
                    <SelectTrigger size="sm" className="w-52" aria-label="Existing entity"><SelectValue /></SelectTrigger>
                    <SelectContent>{candidates.map(([id, s]) => <SelectItem key={id} value={id}>{id} ({Math.round(s / 10000)}%)</SelectItem>)}</SelectContent>
                  </Select>
                )}
                <Button size="sm" onClick={() => act("merge", { entity_id: target })} disabled={!target || decide.isPending}>Merge</Button>
                <Button size="sm" variant="outline" onClick={() => act("create")} disabled={decide.isPending}>Create new</Button>
              </>
            )}
            {item.kind === "new_entity" && (
              <>
                <Select value={etype} onValueChange={setEtype}>
                  <SelectTrigger size="sm" className="w-44" aria-label="Entity type"><SelectValue /></SelectTrigger>
                  <SelectContent>{(Object.keys(ENTITY_LABEL) as EntityType[]).map((t) => <SelectItem key={t} value={t}>{ENTITY_LABEL[t]}</SelectItem>)}</SelectContent>
                </Select>
                <Button size="sm" onClick={() => act("create", { type: etype })} disabled={decide.isPending}>Create entity</Button>
                <Button size="sm" variant="ghost" onClick={() => act("dismiss")}>Dismiss</Button>
              </>
            )}
            {["uncertain_statement", "unresolved_reference", "invalid_record"].includes(item.kind) && <Button size="sm" variant="outline" onClick={() => act("dismiss")}>Dismiss</Button>}
            {item.kind === "injection_suspected" && <Button size="sm" variant="outline" onClick={() => act("acknowledge")}>Acknowledge</Button>}
          </div>
        )}
      </div>
      {decide.isError && <p className="mt-2 text-sm text-destructive" role="alert">{(decide.error as Error).message}</p>}
    </li>
  )
}
