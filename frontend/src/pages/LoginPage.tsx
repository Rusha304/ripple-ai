import { Loader2 } from "lucide-react"
import { type FormEvent, useState } from "react"
import { Navigate, useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth"

export function LoginPage() {
  const { user, signIn } = useAuth()
  const navigate = useNavigate()
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to="/" replace />

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await signIn(username.trim(), password)
      navigate("/")
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Sign-in failed")
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-dvh lg:grid-cols-[1.1fr_1fr]">
      <div className="hidden flex-col justify-between bg-sidebar p-12 text-sidebar-foreground lg:flex">
        <div className="flex items-center gap-2.5">
          <svg viewBox="0 0 32 32" className="size-8" aria-hidden="true">
            <circle cx="16" cy="16" r="4" fill="#5fb3c8" />
            <circle cx="16" cy="16" r="9" fill="none" stroke="#5fb3c8" strokeOpacity="0.6" strokeWidth="1.6" />
            <circle cx="16" cy="16" r="14" fill="none" stroke="#5fb3c8" strokeOpacity="0.3" strokeWidth="1.6" />
          </svg>
          <span className="text-lg font-semibold text-white">Ripple</span>
        </div>
        <div className="max-w-md">
          <h1 className="text-3xl leading-tight font-semibold text-white">Know what moves before you change it.</h1>
          <p className="mt-4 text-sm leading-relaxed text-sidebar-muted">
            Ripple maps how your systems, processes, policies and teams depend on each other, traces the downstream
            effects of a proposed change, and shows the evidence behind every finding.
          </p>
        </div>
        <div className="text-xs text-sidebar-muted">Runs locally. Demo data is synthetic.</div>
      </div>
      <div className="flex items-center justify-center p-8">
        <form onSubmit={submit} className="w-full max-w-sm space-y-5" aria-label="Sign in">
          <div>
            <h2 className="text-xl font-semibold">Sign in</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Demo accounts and their generated password are listed in <code className="font-mono text-xs">var/demo-credentials.txt</code>.
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="username">Username</Label>
            <Input id="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="password">Password</Label>
            <Input id="password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          </div>
          {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
          <Button type="submit" className="w-full" disabled={busy}>
            {busy && <Loader2 className="animate-spin" />} Sign in
          </Button>
          <div className="rounded-md border bg-muted/50 p-3 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Roles:</span> <b>analyst</b> assesses, simulates and curates data;{" "}
            <b>reviewer</b> approves assessments and reads the audit trail; <b>admin</b> can do everything.
          </div>
        </form>
      </div>
    </div>
  )
}
