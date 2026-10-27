import { useEffect } from "react";
import { Navigate, Route, Routes, useNavigate } from "react-router";

import { setUnauthorizedHandler } from "../api/client";
import { AppLayout } from "../components/AppLayout";
import { ConfirmProvider } from "../components/ConfirmDialog";
import { ToastProvider } from "../components/ToastProvider";
import { AccountPage } from "../pages/AccountPage";
import { CheckpointsPage } from "../pages/CheckpointsPage";
import { VisualizationPage } from "../pages/VisualizationPage";
import { ClientDetailPage, ClientsPage } from "../pages/ClientsPage";
import { DatasetsPage } from "../pages/DatasetsPage";
import { LoginPage } from "../pages/LoginPage";
import { ProjectPage } from "../pages/ProjectPage";
import { QueuePage } from "../pages/QueuePage";
import { SessionsPage } from "../pages/SessionsPage";
import { TrainPage } from "../pages/TrainPage";
import { UsersPage } from "../pages/UsersPage";
import { AuthProvider, RequireAdmin, RequireAuth, useAuth } from "./auth";
import { UploadProvider } from "./uploads";
import { lastProjectId, ProjectLayout, projectPath, ProjectRedirect } from "./project";

function UnauthorizedRedirect() {
  const navigate = useNavigate();
  const { setUser } = useAuth();
  useEffect(() => {
    setUnauthorizedHandler(() => {
      const next = window.location.pathname + window.location.search;
      setUser(null);
      navigate(`/login?next=${encodeURIComponent(next)}`, { replace: true });
    });
  }, [navigate, setUser]);
  return null;
}

export function App() {
  return (
    <AuthProvider>
      <ToastProvider>
        <UploadProvider>
        <ConfirmProvider>
          <UnauthorizedRedirect />
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route element={<RequireAuth><AppLayout /></RequireAuth>}>
              <Route index element={<Home />} />
              <Route path="clients" element={<ClientsPage />} />
              <Route path="clients/:clientId" element={<ClientDetailPage />} />
              <Route path="projects/:projectId" element={<ProjectLayout />}>
                <Route index element={<ProjectPage />} />
                <Route path="train" element={<TrainPage />} />
                <Route path="datasets" element={<DatasetsPage />} />
                <Route path="checkpoints" element={<CheckpointsPage />} />
                <Route path="checkpoints/:checkpoint/visualizations/:run" element={<VisualizationPage />} />
                <Route path="sessions" element={<SessionsPage />} />
              </Route>
              {/* Pages from before projects: open them in the last project used. */}
              <Route path="train" element={<ProjectRedirect page="train" />} />
              <Route path="datasets" element={<ProjectRedirect page="datasets" />} />
              <Route path="checkpoints" element={<ProjectRedirect page="checkpoints" />} />
              <Route path="sessions" element={<ProjectRedirect page="sessions" />} />
              <Route path="queue" element={<QueuePage />} />
              <Route path="account" element={<AccountPage />} />
              <Route path="users" element={<RequireAdmin><UsersPage /></RequireAdmin>} />
              <Route path="*" element={<NotFound />} />
            </Route>
          </Routes>
        </ConfirmProvider>
        </UploadProvider>
      </ToastProvider>
    </AuthProvider>
  );
}

/** The first page: the last project's training page, else the clients. */
function Home() {
  const id = lastProjectId();
  return <Navigate to={id ? projectPath(id, "train") : "/clients"} replace />;
}

function NotFound() {
  return (
    <main>
      <section className="card"><p className="meta">This page does not exist.</p></section>
    </main>
  );
}
