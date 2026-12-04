import { AlertTriangle, ArrowRight, CircleHelp, Inbox, Loader2, RefreshCw } from "lucide-react"
import type { ReactNode } from "react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { ApiError } from "@/lib/api"
import {
  bandColor,
  CHANNEL_COLOR,
  CHANNEL_HELP,
  CHANNEL_LABEL,
  ENTITY_LABEL,
  LABEL_HELP,
  RELATION_LABEL,
  score,
  scoreColor,
} from "@/lib/format"
import type { Channel, EntityType, EvidenceLabel, PathStep, VerificationStatus } from "@/lib/types"
import { cn } from "@/lib/utils"

export function PageHeader({ title, description, actions, eyebrow }: {
  title: string
  description?: ReactNode
  actions?: ReactNode
  eyebrow?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4 border-b bg-card px-8 pt-6 pb-5">
      <div className="min-w-0">
        {eyebrow && <div className="mb-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">{eyebrow}</div>}
        <h1 className="truncate text-xl font-semibold">{title}</h1>
        {description && <div className="mt-1 max-w-3xl text-sm text-muted-foreground">{description}</div>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  )
}

export function Section({ title, description, actions, children, className, dense }: {
  title?: ReactNode
  description?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  dense?: boolean
}) {
  return (
    <section className={cn("rounded-lg border bg-card", className)}>
      {(title || actions) && (
        <div className="flex items-start justify-between gap-3 border-b px-4 py-3">
          <div className="min-w-0">
            {title && <h2 className="text-sm font-semibold">{title}</h2>}
            {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={dense ? "" : "p-4"}>{children}</div>
    </section>
  )
}

export function Metric({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="tnum mt-0.5 text-2xl font-semibold" style={tone ? { color: tone } : undefined}>
        {value}
      </div>
      {hint && <div className="mt-0.5 text-xs text-muted-foreground">{hint}</div>}
    </div>
  )
}

export function LoadingBlock({ rows = 4, className }: { rows?: number; className?: string }) {
  return (
    <div className={cn("space-y-2 p-4", className)} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-4" style={{ width: `${90 - i * 12}%` }} />
      ))}
    </div>
  )
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="inline-flex items-center gap-2 text-sm text-muted-foreground" role="status">
      <Loader2 className="size-4 animate-spin" />
      {label}
    </span>
  )
}

export function EmptyState({ title, description, action, icon }: {
  title: string
  description?: ReactNode
  action?: ReactNode
  icon?: ReactNode
}) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-12 text-center">
      <div className="mb-3 rounded-full bg-muted p-3 text-muted-foreground">{icon ?? <Inbox className="size-5" />}</div>
      <div className="text-sm font-medium">{title}</div>
      {description && <div className="mt-1 max-w-md text-sm text-muted-foreground">{description}</div>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  )
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : "Something went wrong."
  const status = error instanceof ApiError ? error.status : undefined
  return (
    <div className="m-4 flex items-start gap-3 rounded-md border border-destructive/30 bg-destructive/5 p-4" role="alert">
      <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" />
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium">{status === 403 ? "You do not have access" : "Could not load this"}</div>
        <div className="mt-0.5 text-sm break-words text-muted-foreground">{msg}</div>
      </div>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RefreshCw /> Retry
        </Button>
      )}
    </div>
  )
}

export function Hint({ children, label }: { children: ReactNode; label?: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button type="button" className="inline-flex align-middle text-muted-foreground hover:text-foreground" aria-label={label ?? "More information"}>
          <CircleHelp className="size-3.5" />
        </button>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">{children}</TooltipContent>
    </Tooltip>
  )
}

function Dot({ color }: { color: string }) {
  return <span className="inline-block size-2 shrink-0 rounded-full" style={{ background: color }} />
}

export function BandBadge({ band, score: s }: { band: string | null | undefined; score?: number | null }) {
  const label = band ?? "unknown"
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium capitalize"
      style={{ borderColor: `color-mix(in oklch, ${bandColor(band)} 40%, transparent)`, color: bandColor(band) }}
    >
      <Dot color={bandColor(band)} />
      {label}
      {s !== undefined && s !== null && <span className="tnum text-foreground/70">{score(s)}</span>}
    </span>
  )
}

export function ChannelBadge({ channel }: { channel: Channel }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex cursor-default items-center gap-1.5 rounded border px-1.5 py-0.5 text-[11px] font-medium" style={{ color: CHANNEL_COLOR[channel] }}>
          <Dot color={CHANNEL_COLOR[channel]} />
          {CHANNEL_LABEL[channel]}
        </span>
      </TooltipTrigger>
      <TooltipContent>{CHANNEL_HELP[channel]}</TooltipContent>
    </Tooltip>
  )
}

const LABEL_COLOR: Record<EvidenceLabel, string> = {
  verified: "var(--lbl-verified)",
  supported: "var(--lbl-supported)",
  inferred: "var(--lbl-inferred)",
  unsupported: "var(--lbl-unsupported)",
}

export function EvidenceLabelBadge({ label, reasons }: { label: EvidenceLabel; reasons?: string[] }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex cursor-default items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-semibold tracking-wide uppercase"
          style={{ color: LABEL_COLOR[label], background: `color-mix(in oklch, ${LABEL_COLOR[label]} 12%, transparent)` }}>
          {label}
        </span>
      </TooltipTrigger>
      <TooltipContent className="max-w-sm">
        <div className="font-medium">{LABEL_HELP[label]}</div>
        {reasons && reasons.length > 0 && <ul className="mt-1 list-disc pl-4">{reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      </TooltipContent>
    </Tooltip>
  )
}

const STATUS_STYLE: Record<VerificationStatus, [string, string]> = {
  confirmed: ["Confirmed", "var(--lbl-verified)"],
  inferred_rule: ["Inferred (rules)", "var(--lbl-inferred)"],
  inferred_ai: ["Inferred (AI)", "var(--lbl-inferred)"],
  conflicting: ["Conflicting", "var(--lbl-unsupported)"],
}

export function StatusBadge({ status }: { status: VerificationStatus }) {
  const [label, color] = STATUS_STYLE[status]
  return (
    <span className="inline-flex items-center gap-1.5 text-xs" style={{ color }}>
      <Dot color={color} />
      {label}
    </span>
  )
}

export function SourceBadge({ source }: { source: "graph" | "rule" | "ai" }) {
  const map = { graph: ["Graph", "var(--lbl-verified)"], rule: ["Rule", "var(--lbl-supported)"], ai: ["AI", "var(--lbl-inferred)"] }[source]
  return (
    <span className="rounded border px-1.5 py-0.5 text-[10.5px] font-semibold tracking-wide uppercase" style={{ color: map[1] }}>
      {map[0]}
    </span>
  )
}

export function ScoreBar({ value, max = 1_000_000, color, width = 72 }: { value: number; max?: number; color?: string; width?: number }) {
  const w = Math.max(2, Math.min(100, (value / max) * 100))
  return (
    <span className="inline-flex items-center gap-2" aria-label={`score ${score(value)}`}>
      <span className="relative h-1.5 overflow-hidden rounded-full bg-muted" style={{ width }}>
        <span className="absolute inset-y-0 left-0 rounded-full" style={{ width: `${w}%`, background: color ?? scoreColor(value) }} />
      </span>
      <span className="tnum text-xs text-muted-foreground">{score(value)}</span>
    </span>
  )
}

export function EntityLink({ id, name, type }: { id: string; name?: string; type?: EntityType }) {
  return (
    <Link to={`/graph?focus=${encodeURIComponent(id)}`} className="group inline-flex min-w-0 items-center gap-1.5 hover:underline">
      <span className="truncate font-medium">{name ?? id}</span>
      {type && <span className="shrink-0 text-[11px] text-muted-foreground">{ENTITY_LABEL[type]}</span>}
    </Link>
  )
}

export function PathView({ path, names }: { path: PathStep[]; names: Record<string, string> }) {
  return (
    <ol className="flex flex-wrap items-center gap-x-1 gap-y-1 text-xs" aria-label="dependency path">
      {path.map((st, i) => (
        <li key={`${st.node}-${i}`} className="inline-flex items-center gap-1">
          {i > 0 && (
            <span className="inline-flex items-center gap-1 text-muted-foreground">
              <ArrowRight className="size-3" />
              {st.relation && <span className="italic">{RELATION_LABEL[st.relation]}</span>}
              <ArrowRight className="size-3" />
            </span>
          )}
          <span className="rounded bg-muted px-1.5 py-0.5 font-medium">{names[st.node] ?? st.node}</span>
          {st.channel && i > 0 && <span className="tnum text-[10.5px]" style={{ color: CHANNEL_COLOR[st.channel] }}>{score(st.score)}</span>}
        </li>
      ))}
    </ol>
  )
}

export function KeyValue({ items }: { items: Array<[ReactNode, ReactNode]> }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,auto)_1fr] gap-x-4 gap-y-1.5 text-sm">
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="min-w-0 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <code className={cn("rounded bg-muted px-1 py-0.5 font-mono text-[11.5px]", className)}>{children}</code>
}
