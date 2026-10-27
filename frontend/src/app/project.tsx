import { createContext, type ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { Link, NavLink, Navigate, Outlet, useMatch, useNavigate } from "react-router";

import { api, ApiError, errorMessage } from "../api/client";
import { useLatest, useLive } from "./live";
import type { Project } from "../api/types";
import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";

/** The project workspace: every dataset, checkpoint, session and run page works inside one project. */

const LAST_KEY = "dinomaly.project";

export function lastProjectId(): number | null {
  try {
    const value = Number(localStorage.getItem(LAST_KEY));
    return Number.isInteger(value) && value > 0 ? value : null;
  } catch {
    return null; // storage blocked: no remembered project
  }
}

function rememberProject(id: number | null): void {
  try {
    if (id) localStorage.setItem(LAST_KEY, String(id));
    else localStorage.removeItem(LAST_KEY);
  } catch {
    // Not remembered when storage is blocked.
  }
}

export type ProjectPage = "" | "train" | "datasets" | "checkpoints" | "sessions" | `checkpoints/${string}`;

export function projectPath(id: number, page: ProjectPage = ""): string {
  return page ? `/projects/${id}/${page}` : `/projects/${id}`;
}

/** `path` with ?project_id= (or &project_id=) added. */
export function scoped(path: string, projectId: number): string {
  return `${path}${path.includes("?") ? "&" : "?"}project_id=${projectId}`;
}

const PROJECT_TABS: { page: ProjectPage; label: string }[] = [
  { page: "", label: "Overview" },
  { page: "train", label: "Train" },
  { page: "datasets", label: "Datasets" },
  { page: "checkpoints", label: "Checkpoints" },
  { page: "sessions", label: "Sessions" },
];

export const projectLabel = (project: { clientName: string; name: string }) => `${project.clientName} / ${project.name}`;

interface CurrentProject {
  /** The project in the URL, else the last one opened (null when none). */
  project: Project | null;
  loading: boolean;
  error: unknown;
  reload: () => Promise<void>;
  /** Reload the project in place (its counts, name, status) without the loading screen: what is open stays open. */
  refresh: () => Promise<void>;
}

const CurrentProjectContext = createContext<CurrentProject>({
  project: null, loading: false, error: null, reload: async () => {}, refresh: async () => {},
});

export function useCurrentProject(): CurrentProject {
  return useContext(CurrentProjectContext);
}

/** Inside a /projects/:id route: the loaded project. */
export function useProject(): Project {
  const { project } = useCurrentProject();
  if (!project) throw new Error("useProject() is only available inside a project page.");
  return project;
}

export function CurrentProjectProvider({ children }: { children: ReactNode }) {
  const match = useMatch("/projects/:projectId/*");
  const urlId = match ? Number(match.params.projectId) || null : null;
  const [id, setId] = useState<number | null>(() => urlId ?? lastProjectId());
  const [project, setProject] = useState<Project | null>(null);
  const [loading, setLoading] = useState(Boolean(id));
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    if (urlId && urlId !== id) setId(urlId);
  }, [urlId, id]);

  const reload = useCallback(async () => {
    if (!id) {
      setProject(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const { project: loaded } = await api<{ project: Project }>(`/api/projects/${id}`);
      setProject(loaded);
      setError(null);
      rememberProject(loaded.id);
    } catch (failure) {
      setProject(null);
      setError(failure);
      if (failure instanceof ApiError && (failure.status === 404 || failure.status === 403)) rememberProject(null);
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => { void reload(); }, [reload]);

  const latest = useLatest();
  const refresh = useCallback(async () => {
    if (!id) return;
    const ticket = latest.take();
    try {
      const { project: loaded } = await api<{ project: Project }>(`/api/projects/${id}`);
      if (latest.isLatest(ticket)) { setProject(loaded); setError(null); }
    } catch (failure) {
      if (!latest.isLatest(ticket)) return;
      // Gone, or no longer allowed: say so (the workspace closes). Anything else (offline…): keep what is shown.
      if (failure instanceof ApiError && (failure.status === 404 || failure.status === 403)) {
        setProject(null);
        setError(failure);
        rememberProject(null);
      }
    }
  }, [id, latest]);
  // Anything in this project changed (its datasets, checkpoints, runs… are counted on its pages), or the project
  // or its client did: refresh in place.
  useLive((event) => Boolean(id) && (event.project_id === id || (event.project_id === null && event.client_id !== null
    && event.client_id === project?.clientId)), () => void refresh());

  return (
    <CurrentProjectContext.Provider value={{ project, loading, error, reload, refresh }}>
      {children}
    </CurrentProjectContext.Provider>
  );
}

/** Route element of /projects/:projectId/*: waits for the project, warns when it is archived. */
export function ProjectLayout() {
  const match = useMatch("/projects/:projectId/*");
  const urlId = Number(match?.params.projectId) || null;
  const { project, loading, error } = useCurrentProject();
  if (error && (!project || project.id !== urlId)) {
    return (
      <>
        <PageHeader title="Project" note="This project could not be opened." />
        <main>
          <Notice kind="error">{errorMessage(error)}</Notice>
          <p><Link to="/clients" className="button-link">Back to clients</Link></p>
        </main>
      </>
    );
  }
  if (loading || !project || project.id !== urlId) {
    return <main><p className="meta" role="status">Loading project…</p></main>;
  }
  return (
    <>
      <div className="project-bar">
        <p className="crumbs">
          <Link to="/clients">Clients</Link> / <Link to={`/clients/${project.clientId}`}>{project.clientName}</Link> / {project.name}
          {(project.status === "archived" || project.clientStatus === "archived") && <span className="badge b-warn">Archived</span>}
        </p>
        <nav className="project-tabs" aria-label="Project sections">
          {PROJECT_TABS.map((tab) => (
            <NavLink key={tab.page} to={projectPath(project.id, tab.page)} end={tab.page === ""}
              className={({ isActive }) => `project-tab${isActive ? " current" : ""}`}>{tab.label}</NavLink>
          ))}
        </nav>
      </div>
      <Outlet />
    </>
  );
}

/** Shown on project pages when nothing new can be added. */
export function ArchivedNotice({ project }: { project: Project }) {
  if (project.acceptsNewAssets) return null;
  const what = project.clientStatus !== "active" ? `The client ${project.clientName} is archived` : "This project is archived";
  return (
    <Notice kind="warn">
      {what}: its datasets, checkpoints and history stay available, but nothing new can be added.
      Reactivate it from <Link to={`/clients/${project.clientId}`}>{project.clientName}</Link> to train or evaluate again.
    </Notice>
  );
}

/** The old top-level pages (/datasets, /checkpoints, ...): open them in the last project, or ask for one. */
export function ProjectRedirect({ page }: { page: ProjectPage }) {
  const id = lastProjectId();
  if (id) return <Navigate to={projectPath(id, page)} replace />;
  return <ChooseProject page={page} />;
}

export function ChooseProject({ page }: { page: ProjectPage }) {
  const navigate = useNavigate();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [chosen, setChosen] = useState("");
  useEffect(() => {
    api<{ projects: Project[] }>("/api/projects?status=active")
      .then((payload) => {
        setProjects(payload.projects);
        if (payload.projects.length === 1) setChosen(String(payload.projects[0].id));
      })
      .catch(setError);
  }, []);
  return (
    <>
      <PageHeader title="Choose a project" note="Datasets, checkpoints, sessions and training runs belong to a project." />
      <main>
        {error ? <Notice kind="error">{errorMessage(error)}</Notice> : null}
        <section className="card">
          {projects === null ? <p className="meta" role="status">Loading projects…</p>
            : projects.length === 0 ? (
              <p className="meta">No active project yet. <Link to="/clients">Create a client and a project</Link> first.</p>
            ) : (
              <form onSubmit={(event) => { event.preventDefault(); if (chosen) navigate(projectPath(Number(chosen), page)); }}>
                <label htmlFor="choose-project">Project</label>
                <select id="choose-project" value={chosen} required onChange={(event) => setChosen(event.target.value)}>
                  <option value="" disabled>Choose a project</option>
                  {projects.map((item) => <option key={item.id} value={item.id}>{projectLabel(item)}</option>)}
                </select>
                <div className="actions"><button type="submit" disabled={!chosen}>Open</button></div>
              </form>
            )}
        </section>
      </main>
    </>
  );
}
