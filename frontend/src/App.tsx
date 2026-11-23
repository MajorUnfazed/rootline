import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { WorkbenchProvider } from "./context/WorkbenchContext";
import { AppShell } from "./components/layout/AppShell";
import { CommandCenterPage } from "./pages/CommandCenterPage";
import { CasesPage } from "./pages/CasesPage";
import { InvestigationWorkspacePage } from "./pages/InvestigationWorkspacePage";
import { ApprovalsPage } from "./pages/ApprovalsPage";
import { AuditAccessPage } from "./pages/AuditAccessPage";

export function App() {
  return (
    <BrowserRouter>
      <WorkbenchProvider>
        <AppShell>
          <Routes>
            <Route path="/" element={<CommandCenterPage />} />
            <Route path="/cases" element={<CasesPage />} />
            <Route
              path="/investigation"
              element={<InvestigationWorkspacePage />}
            />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/audit" element={<AuditAccessPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </AppShell>
      </WorkbenchProvider>
    </BrowserRouter>
  );
}

export default App;
