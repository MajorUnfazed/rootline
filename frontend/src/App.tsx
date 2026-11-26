import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
} from "react-router-dom";
import { WorkbenchProvider } from "./context/WorkbenchContext";
import { AppShell } from "./components/layout/AppShell";
import { GuidedTourBanner } from "./components/tour/GuidedTourBanner";
import { LandingPage } from "./pages/LandingPage";
import { CommandCenterPage } from "./pages/CommandCenterPage";
import { CasesPage } from "./pages/CasesPage";
import { InvestigationWorkspacePage } from "./pages/InvestigationWorkspacePage";
import { ApprovalsPage } from "./pages/ApprovalsPage";
import { AuditAccessPage } from "./pages/AuditAccessPage";

function WorkbenchLayout() {
  return (
    <AppShell topSlot={<GuidedTourBanner />}>
      <Outlet />
    </AppShell>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <WorkbenchProvider>
        <Routes>
          <Route path="/" element={<LandingPage />} />
          <Route element={<WorkbenchLayout />}>
            <Route path="/app" element={<CommandCenterPage />} />
            <Route path="/cases" element={<CasesPage />} />
            <Route
              path="/investigation"
              element={<InvestigationWorkspacePage />}
            />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/audit" element={<AuditAccessPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </WorkbenchProvider>
    </BrowserRouter>
  );
}

export default App;
