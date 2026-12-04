import { lazy, Suspense } from "react"
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router"
import { LoadingBlock } from "@/components/common"
import { AppShell } from "@/components/layout/AppShell"
import { useAuth } from "@/lib/auth"
import { LoginPage } from "@/pages/LoginPage"

const DashboardPage = lazy(() => import("@/pages/DashboardPage"))
const GraphExplorerPage = lazy(() => import("@/pages/GraphExplorerPage"))
const IngestionPage = lazy(() => import("@/pages/IngestionPage"))
const NewAssessmentPage = lazy(() => import("@/pages/NewAssessmentPage"))
const AssessmentPage = lazy(() => import("@/pages/AssessmentPage"))
const PlannerPage = lazy(() => import("@/pages/PlannerPage"))
const SimulationPage = lazy(() => import("@/pages/SimulationPage"))
const HistoryPage = lazy(() => import("@/pages/HistoryPage"))
const AnalyticsPage = lazy(() => import("@/pages/AnalyticsPage"))

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth()
  const loc = useLocation()
  if (loading) return <LoadingBlock rows={3} className="p-10" />
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname }} />
  return <>{children}</>
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          element={
            <RequireAuth>
              <AppShell />
            </RequireAuth>
          }
        >
          <Route index element={<Lazy><DashboardPage /></Lazy>} />
          <Route path="graph" element={<Lazy><GraphExplorerPage /></Lazy>} />
          <Route path="ingestion" element={<Lazy><IngestionPage /></Lazy>} />
          <Route path="assess/new" element={<Lazy><NewAssessmentPage /></Lazy>} />
          <Route path="assessments" element={<Lazy><HistoryPage /></Lazy>} />
          <Route path="assessments/:id" element={<Lazy><AssessmentPage /></Lazy>} />
          <Route path="assessments/:id/plan" element={<Lazy><PlannerPage /></Lazy>} />
          <Route path="simulations" element={<Lazy><SimulationPage /></Lazy>} />
          <Route path="simulations/:id" element={<Lazy><SimulationPage /></Lazy>} />
          <Route path="analytics" element={<Lazy><AnalyticsPage /></Lazy>} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

function Lazy({ children }: { children: React.ReactNode }) {
  return <Suspense fallback={<LoadingBlock rows={6} className="p-8" />}>{children}</Suspense>
}
