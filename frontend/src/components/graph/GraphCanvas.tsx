import cytoscape, { type Core, type ElementDefinition, type StylesheetJson } from "cytoscape"
import fcose from "cytoscape-fcose"
import { Maximize2, Minus, Plus } from "lucide-react"
import { useEffect, useMemo, useRef } from "react"
import { Button } from "@/components/ui/button"
import type { Channel, EntityType, RelationType, VerificationStatus } from "@/lib/types"

cytoscape.use(fcose)

export type NodeRole = "changed" | "impacted" | "at_risk" | "focus" | "normal" | "added"

export interface CanvasNode {
  id: string
  label: string
  type: EntityType
  role?: NodeRole
  channel?: Channel
  score?: number // micro-units
}

export interface CanvasEdge {
  id: string
  source: string
  target: string
  type: RelationType
  status?: VerificationStatus
  emphasis?: boolean
}

const TYPE_COLOR: Partial<Record<EntityType, string>> = {
  system: "#3b5b8f",
  application: "#3b6fa8",
  api: "#2f7c9a",
  database: "#55628a",
  data_pipeline: "#4f6f8f",
  process: "#1f8a7a",
  financial_operation: "#2c8f6b",
  policy: "#b07d1e",
  contract: "#a8741c",
  compliance_requirement: "#9c5f12",
  vendor: "#7d5ba6",
  department: "#6b7280",
  team: "#8b93a1",
}

const SHAPE: Record<string, string> = {
  operational: "round-rectangle",
  governance: "diamond",
  org: "round-hexagon",
}

const CHANNEL_HEX: Record<Channel, string> = {
  AVAIL: "#d4473d",
  DATA: "#3f72c4",
  CONTRACT: "#8c4bc3",
  COMPLIANCE: "#c99520",
  OWNERSHIP: "#7b8190",
}

function cls(type: EntityType): string {
  if (type === "department" || type === "team") return "org"
  if (type === "policy" || type === "contract" || type === "compliance_requirement") return "governance"
  return "operational"
}

const STYLE: StylesheetJson = [
  {
    selector: "node",
    style: {
      label: "data(label)",
      "font-size": 10,
      "font-family": "ui-sans-serif, system-ui, -apple-system, sans-serif",
      color: "#243044",
      "text-valign": "bottom",
      "text-margin-y": 5,
      "text-wrap": "wrap",
      "text-max-width": "110px",
      "text-background-color": "#ffffff",
      "text-background-opacity": 0.75,
      "text-background-padding": "1px",
      width: 22,
      height: 22,
      "background-color": "data(color)",
      shape: "data(shape)" as never,
      "border-width": 0,
      "transition-property": "opacity, border-width",
      "transition-duration": 150,
    },
  },
  { selector: "node[role = 'changed']", style: { "border-width": 4, "border-color": "#111827", width: 30, height: 30, "font-weight": 700 } },
  { selector: "node[role = 'added']", style: { "border-width": 3, "border-style": "dashed", "border-color": "#111827" } },
  { selector: "node[role = 'impacted']", style: { width: "data(size)", height: "data(size)" } },
  { selector: "node[role = 'at_risk']", style: { width: "data(size)", height: "data(size)", "border-width": 2, "border-style": "dashed", "border-color": "data(color)", "background-opacity": 0.35 } },
  { selector: "node[role = 'focus']", style: { "border-width": 4, "border-color": "#0e7490", width: 30, height: 30, "font-weight": 700 } },
  { selector: "node:selected", style: { "border-width": 4, "border-color": "#0e7490", "overlay-opacity": 0 } },
  {
    selector: "edge",
    style: {
      width: 1.2,
      "line-color": "#c6ccd6",
      "target-arrow-color": "#c6ccd6",
      "target-arrow-shape": "triangle",
      "arrow-scale": 0.8,
      "curve-style": "bezier",
      opacity: 0.85,
    },
  },
  { selector: "edge[status = 'inferred_rule'], edge[status = 'inferred_ai']", style: { "line-style": "dashed" } },
  { selector: "edge[status = 'conflicting']", style: { "line-color": "#d4473d", "target-arrow-color": "#d4473d", "line-style": "dotted", width: 2 } },
  { selector: "edge[?emphasis]", style: { width: 2.4, "line-color": "#5f6f86", "target-arrow-color": "#5f6f86", opacity: 1 } },
  { selector: "edge:selected", style: { width: 3, "line-color": "#0e7490", "target-arrow-color": "#0e7490" } },
  { selector: ".faded", style: { opacity: 0.12 } },
]

export function GraphCanvas({
  nodes,
  edges,
  selected,
  onSelectNode,
  onSelectEdge,
  layout = "fcose",
  height = 560,
  ariaLabel = "Dependency graph",
}: {
  nodes: CanvasNode[]
  edges: CanvasEdge[]
  selected?: string | null
  onSelectNode?: (id: string | null) => void
  onSelectEdge?: (id: string) => void
  layout?: "fcose" | "breadthfirst" | "concentric"
  height?: number | string
  ariaLabel?: string
}) {
  const ref = useRef<HTMLDivElement>(null)
  const cy = useRef<Core | null>(null)
  const handlers = useRef({ onSelectNode, onSelectEdge })
  handlers.current = { onSelectNode, onSelectEdge }

  const elements = useMemo<ElementDefinition[]>(() => {
    const ids = new Set(nodes.map((n) => n.id))
    return [
      ...nodes.map((n) => {
        const color = n.channel && (n.role === "impacted" || n.role === "at_risk") ? CHANNEL_HEX[n.channel] : TYPE_COLOR[n.type] ?? "#64748b"
        const size = n.score !== undefined ? 16 + Math.round((n.score / 1_000_000) * 18) : 22
        return { data: { id: n.id, label: n.label, color, shape: SHAPE[cls(n.type)], role: n.role ?? "normal", size } }
      }),
      ...edges
        .filter((e) => ids.has(e.source) && ids.has(e.target))
        .map((e) => ({ data: { id: e.id, source: e.source, target: e.target, type: e.type, status: e.status ?? "confirmed", emphasis: !!e.emphasis } })),
    ]
  }, [nodes, edges])

  useEffect(() => {
    if (!ref.current) return
    const instance = cytoscape({
      container: ref.current,
      elements,
      style: STYLE,
      minZoom: 0.15,
      maxZoom: 3,
      wheelSensitivity: 0.25,
      boxSelectionEnabled: false,
    })
    const opts: Record<string, unknown> =
      layout === "fcose"
        ? { name: "fcose", quality: "default", randomize: false, animate: false, nodeRepulsion: 9000, idealEdgeLength: 90, nodeSeparation: 80, packComponents: true }
        : layout === "concentric"
          ? { name: "concentric", animate: false, minNodeSpacing: 30, concentric: (n: cytoscape.NodeSingular) => (n.data("role") === "changed" ? 10 : n.data("size") ?? 1), levelWidth: () => 2 }
          : { name: "breadthfirst", directed: true, animate: false, spacingFactor: 1.1 }
    instance.layout(opts as never).run()
    instance.on("tap", "node", (evt) => handlers.current.onSelectNode?.(evt.target.id()))
    instance.on("tap", "edge", (evt) => handlers.current.onSelectEdge?.(evt.target.id()))
    instance.on("tap", (evt) => {
      if (evt.target === instance) handlers.current.onSelectNode?.(null)
    })
    cy.current = instance
    return () => {
      instance.destroy()
      cy.current = null
    }
  }, [elements, layout])

  useEffect(() => {
    const c = cy.current
    if (!c) return
    c.elements().removeClass("faded").unselect()
    if (selected) {
      const node = c.getElementById(selected)
      if (node.nonempty()) {
        node.select()
        const hood = node.closedNeighborhood()
        c.elements().not(hood).addClass("faded")
        c.animate({ center: { eles: node }, duration: 200 })
      }
    }
  }, [selected, elements])

  const zoom = (f: number) => {
    const c = cy.current
    if (!c) return
    c.zoom({ level: c.zoom() * f, renderedPosition: { x: c.width() / 2, y: c.height() / 2 } })
  }

  return (
    <div className="relative" style={{ height }}>
      <div ref={ref} style={{ width: "100%", height: "100%" }} role="img" aria-label={ariaLabel} />
      <div className="absolute top-3 right-3 flex flex-col gap-1 rounded-md border bg-card/95 p-1 shadow-sm">
        <Button variant="ghost" size="icon-sm" onClick={() => zoom(1.25)} aria-label="Zoom in"><Plus /></Button>
        <Button variant="ghost" size="icon-sm" onClick={() => zoom(0.8)} aria-label="Zoom out"><Minus /></Button>
        <Button variant="ghost" size="icon-sm" onClick={() => cy.current?.fit(undefined, 30)} aria-label="Fit graph to view"><Maximize2 /></Button>
      </div>
    </div>
  )
}

export function GraphLegend({ mode }: { mode: "types" | "impact" }) {
  const items: Array<[string, string, string?]> =
    mode === "types"
      ? [["Systems & data", TYPE_COLOR.system!], ["Processes", TYPE_COLOR.process!], ["Governance", TYPE_COLOR.policy!, "◆"], ["Vendors", TYPE_COLOR.vendor!], ["Teams & departments", TYPE_COLOR.team!, "⬢"]]
      : [["Availability", CHANNEL_HEX.AVAIL], ["Data", CHANNEL_HEX.DATA], ["Interface", CHANNEL_HEX.CONTRACT], ["Compliance", CHANNEL_HEX.COMPLIANCE], ["Ownership", CHANNEL_HEX.OWNERSHIP]]
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {items.map(([label, color, glyph]) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          {glyph ? <span style={{ color }}>{glyph}</span> : <span className="inline-block size-2.5 rounded-sm" style={{ background: color }} />}
          {label}
        </span>
      ))}
      <span className="inline-flex items-center gap-1.5"><span className="inline-block w-5 border-t border-dashed border-muted-foreground" />inferred</span>
      <span className="inline-flex items-center gap-1.5"><span className="inline-block w-5 border-t-2 border-dotted" style={{ borderColor: CHANNEL_HEX.AVAIL }} />conflicting</span>
      {mode === "impact" && <span className="inline-flex items-center gap-1.5"><span className="inline-block size-2.5 rounded-sm border-2 border-foreground" />changed</span>}
    </div>
  )
}
