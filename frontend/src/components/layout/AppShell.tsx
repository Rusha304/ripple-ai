import { useQuery } from "@tanstack/react-query"
import {
  Activity,
  FilePlus2,
  FlaskConical,
  GitBranch,
  History,
  LayoutDashboard,
  LogOut,
  Network,
  Upload,
} from "lucide-react"
import type { ReactNode } from "react"
import { NavLink, Outlet, useNavigate } from "react-router"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import type { AiStatus } from "@/lib/types"
import { cn } from "@/lib/utils"

const NAV: Array<{ to: string; label: string; icon: ReactNode; end?: boolean }> = [
  { to: "/", label: "Overview", icon: <LayoutDashboard />, end: true },
  { to: "/graph", label: "Graph explorer", icon: <Network /> },
  { to: "/ingestion", label: "Data ingestion", icon: <Upload /> },
  { to: "/assess/new", label: "New assessment", icon: <FilePlus2 /> },
  { to: "/simulations", label: "What-if simulation", icon: <FlaskConical /> },
  { to: "/assessments", label: "History & audit", icon: <History /> },
  { to: "/analytics", label: "Engineering analytics", icon: <Activity /> },
]

interface SystemStatus {
  graph_version: number
  ai: AiStatus
  version: string
  engine_version: string
}

function AiPill({ ai }: { ai?: AiStatus }) {
  if (!ai) return null
  const ok = ai.available
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex cursor-default items-center gap-1.5 rounded-full border bg-card px-2.5 py-1 text-xs">
          <span className={cn("size-2 rounded-full", ok ? "bg-sev-low" : "bg-sev-unknown")} />
          {ok ? `AI: ${ai.model}` : "AI unavailable"}
        </span>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">
        {ok
          ? `Local model ${ai.model} (${ai.parameters ?? ""} ${ai.quantization ?? ""}) via Ollama ${ai.server_version ?? ""}.`
          : `${ai.reason ?? "The model server is not reachable."} Deterministic analysis keeps working; AI sections are skipped and say so.`}
      </TooltipContent>
    </Tooltip>
  )
}

export function AppShell() {
  const { user, signOut } = useAuth()
  const navigate = useNavigate()
  const status = useQuery({
    queryKey: ["system-status"],
    queryFn: () => api.get<SystemStatus>("/system/status"),
    refetchInterval: 30_000,
  })

  return (
    <div className="flex h-dvh min-h-0">
      <aside className="flex w-60 shrink-0 flex-col bg-sidebar text-sidebar-foreground">
        <div className="flex items-center gap-2.5 px-5 pt-5 pb-6">
          <svg viewBox="0 0 32 32" className="size-7" aria-hidden="true">
            <circle cx="16" cy="16" r="4" fill="#5fb3c8" />
            <circle cx="16" cy="16" r="9" fill="none" stroke="#5fb3c8" strokeOpacity="0.6" strokeWidth="1.6" />
            <circle cx="16" cy="16" r="14" fill="none" stroke="#5fb3c8" strokeOpacity="0.3" strokeWidth="1.6" />
          </svg>
          <div>
            <div className="text-[15px] font-semibold tracking-tight text-white">Ripple</div>
            <div className="text-[11px] text-sidebar-muted">Change impact intelligence</div>
          </div>
        </div>
        <nav className="flex-1 space-y-0.5 px-3" aria-label="Main">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-3 rounded-md px-3 py-2 text-[13px] transition-colors [&_svg]:size-4",
                  isActive ? "bg-sidebar-accent text-white" : "text-sidebar-foreground/80 hover:bg-sidebar-accent/60 hover:text-white",
                )
              }
            >
              {n.icon}
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-white/10 px-4 py-4">
          <div className="text-[13px] font-medium text-white">{user?.display_name}</div>
          <div className="text-[11px] text-sidebar-muted capitalize">{user?.role}</div>
          <button
            type="button"
            onClick={async () => {
              await signOut()
              navigate("/login")
            }}
            className="mt-3 inline-flex items-center gap-2 text-xs text-sidebar-muted hover:text-white"
          >
            <LogOut className="size-3.5" /> Sign out
          </button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center justify-between border-b bg-card px-8">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <GitBranch className="size-3.5" />
            <span>
              Graph version <span className="tnum font-medium text-foreground">{status.data?.graph_version ?? "…"}</span>
            </span>
            <span className="text-border">|</span>
            <span>Engine {status.data?.engine_version ?? "…"}</span>
            <span className="text-border">|</span>
            <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">Synthetic demo data</span>
          </div>
          <AiPill ai={status.data?.ai} />
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
