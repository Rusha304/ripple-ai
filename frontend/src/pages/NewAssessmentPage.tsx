import { useMutation, useQuery } from "@tanstack/react-query"
import { ArrowRight, Check, Loader2, Search, Sparkles, Wand2, X } from "lucide-react"
import { useEffect, useMemo, useState } from "react"
import { useNavigate, useSearchParams } from "react-router"
import { EmptyState, Hint, PageHeader, Section } from "@/components/common"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { ApiError, api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { ENTITY_LABEL, KIND_LABEL } from "@/lib/format"
import type { GraphNode, GraphPayload, Trace } from "@/lib/types"

const KINDS = ["REMOVE", "MODIFY_INTERFACE", "MODIFY_BEHAVIOR", "REPLACE", "POLICY_CHANGE", "ORG_CHANGE"] as const
const EXAMPLES = [
  "Which systems depend on the Billing API?",
  "Decommission the Message Bus",
  "Replace the Legacy Billing System with a cloud billing platform",
  "Shorten the Financial Records Retention Policy to five years",
  "Ship a breaking v2 of the Billing API",
]

interface Interpretation {
  request_class: string
  method: string
  kind: string | null
  targets_named: Array<{ id: string; name: string; type: string }>
  replacement_name: string | null
  direction: string | null
  notes: string[]
  signals: string[]
  complete: boolean
}

interface AskAnswer {
  type: "answer"
  answer: { entity_name: string; direction: string; question: string; items: Array<{ id: string; name: string; type: string; hops?: number; direct?: boolean; score?: number }> }
  trace: Trace
}

export default function NewAssessmentPage() {
  const [params] = useSearchParams()
  const preset = params.get("preset")
  const target = params.get("target")
  const { can } = useAuth()
  const [tab, setTab] = useState(preset || target ? "structured" : "describe")
  if (!can("assess")) {
    return (
      <div>
        <PageHeader title="New assessment" />
        <EmptyState title="Your role cannot create assessments" description="Analysts and administrators assess changes; reviewers approve them." />
      </div>
    )
  }
  return (
    <div>
      <PageHeader
        title="New assessment"
        description="Describe a proposed change in plain language, or define it precisely. The analysis is deterministic; AI only adds interpretation and explanation, and is labelled."
      />
      <div className="mx-auto max-w-5xl p-8">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="describe"><Wand2 /> Describe the change</TabsTrigger>
            <TabsTrigger value="structured">Define it precisely</TabsTrigger>
          </TabsList>
          <TabsContent value="describe" className="mt-5"><DescribeForm /></TabsContent>
          <TabsContent value="structured" className="mt-5"><StructuredForm preset={preset} initialTarget={target} /></TabsContent>
        </Tabs>
      </div>
    </div>
  )
}

function AiModeSelect({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="space-y-1.5">
      <Label className="inline-flex items-center gap-1.5">AI assistance <Hint>Auto runs AI only where it adds something (policy text in scope, findings to explain) and the model is available. Off runs the deterministic analysis alone.</Hint></Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value="auto">Auto (recommended)</SelectItem>
          <SelectItem value="full">Always explain</SelectItem>
          <SelectItem value="off">Off — deterministic only</SelectItem>
        </SelectContent>
      </Select>
    </div>
  )
}

function DescribeForm() {
  const navigate = useNavigate()
  const [text, setText] = useState("")
  const [aiMode, setAiMode] = useState("auto")
  const [debounced, setDebounced] = useState("")
  useEffect(() => {
    const t = setTimeout(() => setDebounced(text.trim()), 350)
    return () => clearTimeout(t)
  }, [text])
  const preview = useQuery({
    queryKey: ["interpret", debounced],
    enabled: debounced.length >= 6,
    queryFn: () => api.post<Interpretation>("/assessments/interpret", { text: debounced }),
    staleTime: 60_000,
  })
  const ask = useMutation({
    mutationFn: () => api.post<AskAnswer | { type: "assessment"; assessment_id: number }>("/ask", { text: text.trim(), ai_mode: aiMode }),
    onSuccess: (res) => {
      if (res.type === "assessment") navigate(`/assessments/${res.assessment_id}`)
    },
  })
  const answer = ask.data?.type === "answer" ? ask.data : null
  const clarification = ask.error instanceof ApiError && ask.error.status === 422 ? ask.error : null
  const p = preview.data
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
      <div className="space-y-4">
        <Section>
          <form onSubmit={(e) => { e.preventDefault(); if (text.trim().length >= 3) ask.mutate() }} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="nl">What do you want to change, or what do you want to know?</Label>
              <Textarea id="nl" rows={4} value={text} onChange={(e) => setText(e.target.value)} maxLength={2000}
                placeholder="e.g. Replace the Legacy Billing System with a cloud billing platform next fiscal year" />
            </div>
            <div className="flex flex-wrap gap-2">
              {EXAMPLES.map((ex) => (
                <button key={ex} type="button" onClick={() => setText(ex)} className="rounded-full border px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground">{ex}</button>
              ))}
            </div>
            <div className="grid items-end gap-4 sm:grid-cols-[220px_1fr]">
              <AiModeSelect value={aiMode} onChange={setAiMode} />
              <div className="flex justify-end">
                <Button type="submit" disabled={ask.isPending || text.trim().length < 3}>
                  {ask.isPending ? <Loader2 className="animate-spin" /> : <ArrowRight />} Analyse
                </Button>
              </div>
            </div>
          </form>
        </Section>
        {clarification && (
          <div className="rounded-lg border border-sev-moderate/40 bg-sev-moderate/5 p-4 text-sm" role="alert">
            <div className="font-medium">More detail is needed</div>
            <p className="mt-1 text-muted-foreground">{clarification.message}</p>
            {Array.isArray((clarification.body.routed as { candidates?: unknown[] } | undefined)?.candidates) && (
              <div className="mt-2 text-xs text-muted-foreground">Did you mean: {((clarification.body.routed as { candidates: Array<{ name: string }> }).candidates).map((c) => c.name).join(", ") || "—"}</div>
            )}
          </div>
        )}
        {ask.isError && !clarification && <p className="text-sm text-destructive" role="alert">{(ask.error as Error).message}</p>}
        {answer && (
          <Section title={answer.answer.question} description={`Answered from the graph alone in ${answer.trace.total_ms.toFixed(1)} ms; no assessment was created and no model was called.`}>
            {answer.answer.items.length === 0 ? <p className="text-sm text-muted-foreground">Nothing.</p> : (
              <ul className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                {answer.answer.items.map((i) => (
                  <li key={i.id} className="flex justify-between gap-2">
                    <span className="truncate">{i.name} <span className="text-xs text-muted-foreground">{ENTITY_LABEL[i.type as keyof typeof ENTITY_LABEL]}</span></span>
                    {i.hops !== undefined && <span className="tnum shrink-0 text-xs text-muted-foreground">{i.direct ? "direct" : `${i.hops} hops`}</span>}
                  </li>
                ))}
              </ul>
            )}
          </Section>
        )}
      </div>
      <aside>
        <Section title="How Ripple reads it" description="Rules first; the model is used only if the rules cannot tell.">
          {!p && <p className="text-sm text-muted-foreground">Start typing to see the interpretation.</p>}
          {p && (
            <div className="space-y-3 text-sm">
              <div><div className="text-xs text-muted-foreground">Request</div><div className="font-medium">{p.request_class === "dependency_query" ? `Dependency question (${p.direction})` : p.request_class === "change" ? "Change to assess" : "Unclear"}</div></div>
              {p.request_class !== "dependency_query" && <div><div className="text-xs text-muted-foreground">Kind</div><div className="font-medium">{p.kind ? KIND_LABEL[p.kind] : <span className="text-sev-moderate">Not recognised</span>}</div></div>}
              <div>
                <div className="text-xs text-muted-foreground">Entities recognised</div>
                {p.targets_named.length ? p.targets_named.map((t) => <div key={t.id} className="font-medium">{t.name} <span className="text-xs font-normal text-muted-foreground">{ENTITY_LABEL[t.type as keyof typeof ENTITY_LABEL]}</span></div>) : <div className="text-sev-moderate">None</div>}
              </div>
              {p.replacement_name && <div><div className="text-xs text-muted-foreground">Replacement</div><div className="font-medium">{p.replacement_name}</div></div>}
              <div className={`flex items-center gap-1.5 text-xs ${p.complete ? "text-sev-low" : "text-sev-moderate"}`}>
                {p.complete ? <Check className="size-3.5" /> : <Sparkles className="size-3.5" />}
                {p.complete ? "Complete — no model needed" : "Incomplete — the model will be asked if available, otherwise you will be asked"}
              </div>
              {p.notes.length > 0 && <ul className="list-disc pl-4 text-xs text-muted-foreground">{p.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
            </div>
          )}
        </Section>
      </aside>
    </div>
  )
}

function EntityPicker({ nodes, value, onChange, label, filter }: {
  nodes: GraphNode[]
  value: string | null
  onChange: (id: string | null) => void
  label: string
  filter?: (n: GraphNode) => boolean
}) {
  const [q, setQ] = useState("")
  const selected = nodes.find((n) => n.id === value)
  const matches = useMemo(() => {
    const s = q.trim().toLowerCase()
    return nodes.filter((n) => (!filter || filter(n)) && (!s || n.name.toLowerCase().includes(s))).slice(0, 8)
  }, [q, nodes, filter])
  if (selected) {
    return (
      <div className="space-y-1.5">
        <Label>{label}</Label>
        <div className="flex items-center justify-between rounded-md border bg-muted/40 px-3 py-2 text-sm">
          <span><b>{selected.name}</b> <span className="text-xs text-muted-foreground">{ENTITY_LABEL[selected.type]}</span></span>
          <button type="button" aria-label="Clear selection" onClick={() => onChange(null)} className="text-muted-foreground hover:text-foreground"><X className="size-4" /></button>
        </div>
      </div>
    )
  }
  return (
    <div className="space-y-1.5">
      <Label htmlFor={`pick-${label}`}>{label}</Label>
      <div className="relative">
        <Search className="absolute top-2.5 left-2.5 size-4 text-muted-foreground" />
        <Input id={`pick-${label}`} className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search entities…" />
      </div>
      {q && (
        <ul className="max-h-60 overflow-y-auto rounded-md border text-sm" role="listbox">
          {matches.map((n) => (
            <li key={n.id}><button type="button" role="option" aria-selected={false} className="w-full px-3 py-1.5 text-left hover:bg-muted" onClick={() => { onChange(n.id); setQ("") }}>
              {n.name} <span className="text-xs text-muted-foreground">{ENTITY_LABEL[n.type]}</span></button></li>
          ))}
          {matches.length === 0 && <li className="px-3 py-2 text-muted-foreground">No match</li>}
        </ul>
      )}
    </div>
  )
}

function StructuredForm({ preset, initialTarget }: { preset: string | null; initialTarget: string | null }) {
  const navigate = useNavigate()
  const graph = useQuery({ queryKey: ["graph"], queryFn: () => api.get<GraphPayload>("/graph") })
  const flagship = preset === "flagship"
  const [kind, setKind] = useState<string>(flagship ? "REPLACE" : "REMOVE")
  const [target, setTarget] = useState<string | null>(flagship ? "legacy-billing-system" : initialTarget)
  const [title, setTitle] = useState(flagship ? "Replace the Legacy Billing System with a cloud billing platform" : "")
  const [description, setDescription] = useState(flagship ? "Finance proposes moving billing to a cloud platform next fiscal year. Assess downstream effects on invoicing, payments, reporting, refunds, contracts and controls." : "")
  const [replacementName, setReplacementName] = useState(flagship ? "Cloud Billing Platform" : "")
  const [compatibility, setCompatibility] = useState(0)
  const [parity, setParity] = useState(0.7)
  const [depth, setDepth] = useState(6)
  const [aiMode, setAiMode] = useState("auto")
  const [constraint, setConstraint] = useState("")
  const nodes = graph.data?.nodes ?? []
  const tnode = nodes.find((n) => n.id === target)
  const kindFits = (n: GraphNode) =>
    kind === "POLICY_CHANGE" ? n.class === "governance" : kind === "ORG_CHANGE" ? n.class === "org" : kind === "REMOVE" ? true : n.class === "operational"
  const submit = useMutation({
    mutationFn: () => api.post<{ assessment_id: number }>("/assessments", {
      title: title || `${KIND_LABEL[kind]}: ${tnode?.name ?? ""}`,
      description, kind, targets: target ? [target] : [], ai_mode: aiMode, max_depth: depth,
      replacement_name: kind === "REPLACE" ? replacementName : null, compatibility, parity,
      constraints: constraint ? { note: constraint } : {},
    }),
    onSuccess: (r) => navigate(`/assessments/${r.assessment_id}`),
  })
  return (
    <form onSubmit={(e) => { e.preventDefault(); submit.mutate() }} className="space-y-6">
      <Section title="The change">
        <div className="grid gap-5 md:grid-cols-2">
          <div className="space-y-1.5">
            <Label>Kind of change</Label>
            <Select value={kind} onValueChange={(v) => { setKind(v); if (tnode && !(v === "REMOVE" || (v === "POLICY_CHANGE" ? tnode.class === "governance" : v === "ORG_CHANGE" ? tnode.class === "org" : tnode.class === "operational"))) setTarget(null) }}>
              <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
              <SelectContent>{KINDS.map((k) => <SelectItem key={k} value={k}>{KIND_LABEL[k]}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <EntityPicker nodes={nodes} value={target} onChange={setTarget} label={kind === "REPLACE" ? "Entity being replaced" : "Entity being changed"} filter={kindFits} />
          <div className="space-y-1.5 md:col-span-2"><Label htmlFor="title">Title</Label><Input id="title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder={tnode ? `${KIND_LABEL[kind]}: ${tnode.name}` : "Short name for this assessment"} /></div>
          <div className="space-y-1.5 md:col-span-2"><Label htmlFor="desc">Context</Label><Textarea id="desc" rows={3} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Why, when and how. Used for AI explanation only." /></div>
        </div>
      </Section>
      {kind === "REPLACE" && (
        <Section title="The replacement" description="These are assumptions you assert; they are stored with the result and shown with every number they affect.">
          <div className="grid gap-5 md:grid-cols-3">
            <div className="space-y-1.5"><Label htmlFor="repl">Replacement name</Label><Input id="repl" value={replacementName} onChange={(e) => setReplacementName(e.target.value)} placeholder="e.g. Cloud Billing Platform" required /></div>
            <div className="space-y-1.5">
              <Label htmlFor="compat" className="inline-flex gap-1.5">Interface compatibility {Math.round(compatibility * 100)}% <Hint>How much of the old interface the replacement honours. 0% means every consumer must change.</Hint></Label>
              <input id="compat" type="range" min={0} max={1} step={0.05} value={compatibility} onChange={(e) => setCompatibility(Number(e.target.value))} className="w-full accent-[var(--primary)]" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="parity" className="inline-flex gap-1.5">Behavioural parity {Math.round(parity * 100)}% <Hint>How faithfully the replacement reproduces outputs. Lower parity means more data-level impact downstream.</Hint></Label>
              <input id="parity" type="range" min={0} max={1} step={0.05} value={parity} onChange={(e) => setParity(Number(e.target.value))} className="w-full accent-[var(--primary)]" />
            </div>
          </div>
        </Section>
      )}
      <Section title="Constraints and analysis settings">
        <div className="grid gap-5 md:grid-cols-3">
          <div className="space-y-1.5">
            <Label htmlFor="depth" className="inline-flex gap-1.5">Maximum depth {depth} hops <Hint>Bounds the traversal. Anything beyond it is counted and disclosed, not silently dropped.</Hint></Label>
            <input id="depth" type="range" min={1} max={10} step={1} value={depth} onChange={(e) => setDepth(Number(e.target.value))} className="w-full accent-[var(--primary)]" />
          </div>
          <AiModeSelect value={aiMode} onChange={setAiMode} />
          <div className="space-y-1.5"><Label htmlFor="constraint">Constraint or deadline</Label><Input id="constraint" value={constraint} onChange={(e) => setConstraint(e.target.value)} placeholder="e.g. Not during month-end close" /></div>
        </div>
      </Section>
      {submit.isError && <p className="text-sm text-destructive" role="alert">{(submit.error as Error).message}</p>}
      <div className="flex justify-end gap-2">
        <Button type="submit" disabled={submit.isPending || !target || (kind === "REPLACE" && !replacementName.trim())}>
          {submit.isPending ? <Loader2 className="animate-spin" /> : <ArrowRight />} Run assessment
        </Button>
      </div>
      {graph.isError && <p className="text-sm text-destructive">Could not load entities: {(graph.error as Error).message}</p>}
    </form>
  )
}
