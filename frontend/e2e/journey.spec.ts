import path from "node:path"
import { fileURLToPath } from "node:url"
import { expect, type Page, test } from "@playwright/test"

// The server for this suite runs with the model server unreachable, so every step also
// proves acceptance criterion 14: deterministic analysis keeps working without AI.
const PASSWORD = "e2e-password-123"
const here = path.dirname(fileURLToPath(import.meta.url))

async function signIn(page: Page, user: string) {
  await page.goto("/login")
  await page.getByLabel("Username").fill(user)
  await page.getByLabel("Password").fill(PASSWORD)
  await page.getByRole("button", { name: "Sign in" }).click()
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible()
}

async function signOut(page: Page) {
  await page.getByRole("button", { name: "Sign out" }).click()
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible()
}

function nav(page: Page, name: string) {
  return page.getByRole("navigation", { name: "Main" }).getByRole("link", { name })
}

test.describe.configure({ mode: "serial" })

test("full user journey: explore, ingest, assess, simulate, plan, approve, audit, measure", async ({ page }) => {
  // 1. launch locally and sign in
  await signIn(page, "analyst")
  await expect(page.getByText("Synthetic demo data")).toBeVisible()
  // 14. the model is unavailable, and the app says so
  await expect(page.getByText("AI unavailable")).toBeVisible()

  // 2. explore the synthetic enterprise
  await test.step("explore the graph", async () => {
    await nav(page, "Graph explorer").click()
    await page.getByLabel("Find an entity").fill("Billing API")
    await page.getByRole("button", { name: /^Billing API/ }).first().click()
    const panel = page.getByRole("complementary", { name: "Entity details" })
    await expect(panel.getByRole("heading", { name: "Billing API" })).toBeVisible()
    await expect(panel.getByText("Dependents / incoming")).toBeVisible()
    await panel.getByRole("button", { name: "Downstream" }).click()
    await expect(page.getByText(/Downstream of/)).toBeVisible()
  })

  // 3. upload and process a document; 4. inspect what was extracted
  await test.step("ingest a document and review what it produced", async () => {
    await nav(page, "Data ingestion").click()
    await page.getByLabel("Choose files to upload").setInputFiles(path.join(here, "fixtures", "returns-integration-note.txt"))
    await expect(page.getByText("Queued for processing")).toBeVisible()
    await page.getByRole("tab", { name: "Ingestion jobs" }).click()
    const row = page.getByRole("row", { name: /returns-integration-note\.txt/ })
    await expect(row.getByText("Succeeded")).toBeVisible()
    await page.getByRole("tab", { name: "Documents" }).click()
    await page.getByRole("row", { name: /returns-integration-note\.txt/ }).click()
    await expect(page.getByRole("dialog").getByText("The Returns Portal reads order history")).toBeVisible()
    await page.keyboard.press("Escape")
    await page.getByRole("tab", { name: /Review queue/ }).click()
    const item = page.getByRole("listitem").filter({ hasText: "Confirm: Returns Portal READS_FROM Order Management System" })
    await expect(item).toBeVisible()
    await item.getByRole("button", { name: "Confirm" }).click()
    await expect(item).toBeHidden()
  })

  // 5. submit a proposed change in plain language
  let assessmentUrl = ""
  await test.step("assess a change described in plain language", async () => {
    await nav(page, "New assessment").click()
    await page.getByLabel(/What do you want to change/).fill("Decommission the Message Bus")
    await expect(page.getByText("Complete — no model needed")).toBeVisible()
    await page.getByRole("button", { name: "Analyse" }).click()
    await expect(page).toHaveURL(/\/assessments\/\d+$/)
    assessmentUrl = page.url()
    await expect(page.getByRole("heading", { name: "Decommission the Message Bus" })).toBeVisible()
  })

  // 8. explainable risk; 14. AI section reports that the model was unavailable
  await test.step("review the risk breakdown", async () => {
    await expect(page.getByRole("heading", { name: "Risk factor breakdown" })).toBeVisible()
    await expect(page.getByText("System criticality")).toBeVisible()
    await expect(page.getByText(/not a probability/).first()).toBeVisible()
    await expect(page.getByText(/Model unavailable|Not run/)).toBeVisible()
  })

  // 6. direct and indirect impacts; 7. exact supporting paths
  await test.step("inspect impacts and their paths", async () => {
    await page.getByRole("tab", { name: /Impacts/ }).click()
    await expect(page.getByRole("cell", { name: "Direct" }).first()).toBeVisible()
    await expect(page.getByRole("cell", { name: /\d+ hops/ }).first()).toBeVisible()
    await page.getByRole("row", { name: /Inventory Management System/ }).click()
    const path = page.getByRole("list", { name: "dependency path" }).first()
    await expect(path).toContainText("Message Bus")
    await expect(path).toContainText("Inventory Management System")
    await page.getByRole("tab", { name: "Execution trace" }).click()
    await expect(page.getByText("Impact Analysis")).toBeVisible()
    await expect(page.getByText(/model is unavailable/).first()).toBeVisible()
  })

  // 10. dependency-aware implementation plan
  await test.step("open the implementation plan", async () => {
    await page.getByRole("link", { name: "Implementation plan" }).click()
    await expect(page.getByRole("heading", { name: "Implementation plan" })).toBeVisible()
    await expect(page.getByRole("heading", { name: "Make the change" })).toBeVisible()
    await expect(page.getByText(/Decommission Message Bus/)).toBeVisible()
  })

  // 9. compare implementation strategies
  await test.step("compare replacement strategies", async () => {
    await nav(page, "What-if simulation").click()
    await page.getByRole("button", { name: "Run simulation" }).click()
    await expect(page).toHaveURL(/\/simulations\/\d+$/)
    await expect(page.getByRole("heading", { name: "Side-by-side comparison" })).toBeVisible()
    for (const s of ["Immediate replacement", "Phased migration", "Parallel run", "Temporary compatibility layer"]) {
      await expect(page.getByRole("columnheader", { name: new RegExp(s) }).first()).toBeVisible()
    }
    await expect(page.getByText(/verified unchanged/)).toBeVisible()
  })

  // the analyst cannot approve their own work
  await page.goto(assessmentUrl)
  await page.getByRole("tab", { name: /Review/ }).click()
  await expect(page.getByText(/someone else must approve it/)).toBeVisible()
  await signOut(page)

  // 11. a reviewer approves; 12. history and audit
  await signIn(page, "reviewer")
  await test.step("approve as a reviewer and reproduce", async () => {
    await page.goto(assessmentUrl)
    await page.getByRole("tab", { name: /Review/ }).click()
    await page.getByLabel("Review comment").fill("Plan reviewed; proceed in the next change window.")
    await page.getByRole("button", { name: "Approve" }).click()
    await expect(page.getByText(/approve by reviewer/i)).toBeVisible()
    await page.getByRole("button", { name: "Reproduce" }).click()
    await expect(page.getByText("Identical result reproduced")).toBeVisible()
  })

  await test.step("find it in history and the audit trail", async () => {
    await nav(page, "History & audit").click()
    const row = page.getByRole("row", { name: /Decommission the Message Bus/ })
    await expect(row.getByText("Approved")).toBeVisible()
    await page.getByRole("tab", { name: "Audit trail" }).click()
    await expect(page.getByRole("cell", { name: "assessment.approve" }).first()).toBeVisible()
    await page.getByRole("tab", { name: "Graph versions" }).click()
    await expect(page.getByText(/review #\d+: confirm/)).toBeVisible()
  })

  // 13. real measured metrics
  await test.step("inspect engineering analytics", async () => {
    await nav(page, "Engineering analytics").click()
    await expect(page.getByText("API requests")).toBeVisible()
    await expect(page.getByRole("heading", { name: "API latency by route" })).toBeVisible()
    await page.getByRole("tab", { name: "Execution traces" }).click()
    await expect(page.getByRole("link", { name: /Decommission the Message Bus/ })).toBeVisible()
  })
})

test("roles are enforced by the API, not just hidden in the UI", async ({ page, request }) => {
  await signIn(page, "reviewer")
  await nav(page, "New assessment").click()
  await expect(page.getByText("Your role cannot create assessments")).toBeVisible()
  const login = await request.post("/api/auth/login", { data: { username: "reviewer", password: PASSWORD } })
  const { token } = await login.json()
  const res = await request.post("/api/assessments", {
    data: { kind: "REMOVE", targets: ["message-bus"] },
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(res.status()).toBe(403)
  const anon = await request.get("/api/graph", { headers: { Authorization: "Bearer not-a-token" } })
  expect(anon.status()).toBe(401)
})

test("dependency questions are answered from the graph without an assessment", async ({ page }) => {
  await signIn(page, "analyst")
  await nav(page, "New assessment").click()
  await page.getByLabel(/What do you want to change/).fill("Which systems depend on the Billing API?")
  await page.getByRole("button", { name: "Analyse" }).click()
  await expect(page.getByRole("heading", { name: "What depends on Billing API?" })).toBeVisible()
  await expect(page.getByText(/no assessment was created and no model was called/)).toBeVisible()
  await expect(page.getByText("Payment Collection")).toBeVisible()
})
