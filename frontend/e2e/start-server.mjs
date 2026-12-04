// Starts an isolated Ripple instance for end-to-end tests: fresh data directory, the built
// frontend served by the API, and an unreachable model server so the run is deterministic.
import { spawn, spawnSync } from "node:child_process"
import { existsSync, rmSync } from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

const here = path.dirname(fileURLToPath(import.meta.url))
const frontend = path.resolve(here, "..")
const repo = path.resolve(frontend, "..")
const dataDir = path.join(repo, "var", "e2e")

const build = spawnSync("pnpm", ["exec", "vite", "build"], { cwd: frontend, stdio: "inherit" })
if (build.status !== 0) process.exit(build.status ?? 1)
rmSync(dataDir, { recursive: true, force: true })

const venvUvicorn = path.join(repo, ".venv", "bin", "uvicorn")
const [cmd, args] = existsSync(venvUvicorn)
  ? [venvUvicorn, []]
  : ["uv", ["run", "--project", repo, "uvicorn"]]
const child = spawn(cmd, [...args, "ripple.api.app:app", "--host", "127.0.0.1", "--port", "8010"], {
  cwd: repo,
  stdio: "inherit",
  env: {
    ...process.env,
    RIPPLE_DATA_DIR: dataDir,
    RIPPLE_DEMO_PASSWORD: "e2e-password-123",
    RIPPLE_OLLAMA_URL: "http://127.0.0.1:9",
    RIPPLE_CORS_ORIGINS: "http://127.0.0.1:8010",
  },
})
const stop = () => child.kill("SIGTERM")
process.on("SIGINT", stop)
process.on("SIGTERM", stop)
child.on("exit", (code) => process.exit(code ?? 0))
