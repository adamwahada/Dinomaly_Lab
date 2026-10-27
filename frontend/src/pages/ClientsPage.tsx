import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { api } from "../api/client";
import type { Client, ClientDetail, DeleteResult, Project } from "../api/types";
import { useAuth } from "../app/auth";
import { useLatest, useLive } from "../app/live";
import { Avatar } from "../components/Avatar";
import { projectPath, useCurrentProject } from "../app/project";
import { DeleteDialog, type DeleteTarget } from "../components/DeleteDialog";
import { Icon } from "../components/Icons";
import { Menu } from "../components/Menu";
import { ErrorNotice, Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { ClientModal, ProjectModal } from "../components/RecordModals";
import { useToast } from "../components/ToastProvider";
import { formatDate } from "../lib/format";

type StatusFilter = "active" | "archived" | "all";
type Removal = { kind: "client"; client: Client } | { kind: "project"; project: Project };

export function StatusBadge({ status }: { status: string }) {
  return status === "archived" ? <span className="badge b-warn">Archived</span> : <span className="badge b-ok">Active</span>;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** Clients and their projects. A client's card opens its projects; a project opens its workspace. */
export function ClientsPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const [clients, setClients] = useState<Client[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<StatusFilter>("active");
  const actions = useRecordActions(async () => { await reload(); }, setError);

  const latest = useLatest();
  const reload = useCallback(async () => {
    const ticket = latest.take();
    try {
      // Everything once; search and the status filter work on the loaded list.
      const loaded = (await api<{ clients: Client[] }>("/api/clients")).clients;
      if (latest.isLatest(ticket)) { setClients(loaded); setError(null); }
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(failure);
    }
  }, [latest]);
  useEffect(() => { void reload(); }, [reload]);
  // Clients and projects added, renamed, archived or removed by anyone: reload; search and filter stay.
  useLive((event) => event.type.startsWith("client.") || event.type.startsWith("project."), () => void reload());

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (clients ?? []).filter((client) => (status === "all" || client.status === status)
      && (!needle || client.name.toLowerCase().includes(needle)));
  }, [clients, query, status]);

  return (
    <>
      <PageHeader title="Clients" note="Each client has projects; a project holds its datasets, checkpoints, experiments and training runs.">
        <button type="button" id="create-client" onClick={() => actions.editClient(null)}>Create client</button>
      </PageHeader>
      <main className="clients-page">
        <ErrorNotice error={error} />
        <div className="toolbar">
          <div className="toolbar-search">
            <label htmlFor="client-search" className="visually-hidden">Search clients</label>
            <input id="client-search" type="search" placeholder="Search by client name" autoComplete="off"
              value={query} onChange={(event) => setQuery(event.target.value)} />
          </div>
          <div className="segmented" role="group" aria-label="Show clients">
            {(["active", "archived", "all"] as StatusFilter[]).map((value) => (
              <button key={value} type="button" aria-pressed={status === value} className={status === value ? "on" : undefined}
                onClick={() => setStatus(value)}>
                {value === "active" ? "Active" : value === "archived" ? "Archived" : "All"}
              </button>
            ))}
          </div>
        </div>

        {clients === null && !error ? <p className="meta" role="status">Loading clients…</p>
          : clients && clients.length === 0 ? (
            <section className="card empty-state">
              <Icon name="building" size={36} className="" />
              <h2>No clients yet</h2>
              <p className="meta">Create a client, then a project for it. Datasets, checkpoints and training runs are kept per project.</p>
              <button type="button" onClick={() => actions.editClient(null)}>Create client</button>
            </section>
          ) : visible.length === 0 && clients ? (
            <section className="card empty-state">
              <p className="meta">
                No {status === "all" ? "" : `${status} `}client matches{query.trim() ? ` “${query.trim()}”` : ""}.
              </p>
              {status !== "all" && <button type="button" className="secondary" onClick={() => setStatus("all")}>Show all clients</button>}
            </section>
          ) : (
            <ul className="record-grid" aria-label="Clients">
              {visible.map((client) => (
                <li key={client.id} className={`record-card${client.status === "archived" ? " is-archived" : ""}`}>
                  <div className="record-head">
                    <Link className="record-title" to={`/clients/${client.id}`}>{client.name}</Link>
                    {actions.clientMenu(client)}
                  </div>
                  <div className="record-stats">
                    <span><strong>{client.activeProjectCount}</strong> active</span>
                    <span>{plural(client.projectCount, "project")}</span>
                  </div>
                  <div className="record-foot">
                    <span className="meta">Created {formatDate(client.createdAt)}</span>
                    <span className="record-foot-end"><StatusBadge status={client.status} /><Avatar person={client.createdBy} /></span>
                  </div>
                </li>
              ))}
            </ul>
          )}
      </main>
      {actions.dialogs(clients ?? [], {
        onClientCreated: (saved) => { toast(`Client ${saved.name} created`); navigate(`/clients/${saved.id}`); },
        onProjectCreated: (saved) => navigate(`/clients/${saved.clientId}`),
      })}
    </>
  );
}

/** One client: its description and its projects, with the same actions as the list. */
export function ClientDetailPage() {
  const { clientId } = useParams();
  const id = Number(clientId);
  const navigate = useNavigate();
  const [detail, setDetail] = useState<ClientDetail | null>(null);
  const [clients, setClients] = useState<Client[]>([]);
  const [error, setError] = useState<unknown>(null);

  const latest = useLatest();
  const reload = useCallback(async () => {
    const ticket = latest.take();
    try {
      const [loaded, all] = await Promise.all([
        api<{ client: ClientDetail }>(`/api/clients/${id}`), api<{ clients: Client[] }>("/api/clients"),
      ]);
      if (!latest.isLatest(ticket)) return;
      setDetail(loaded.client);
      setClients(all.clients);
      setError(null);
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(failure);
    }
  }, [id, latest]);
  useEffect(() => { void reload(); }, [reload]);
  // This client, its projects, or what they hold (the cards count datasets, checkpoints and runs) changed.
  useLive((event) => event.client_id === Number(id) || event.type.startsWith("client."), () => void reload());
  const actions = useRecordActions(reload, setError);

  if (!detail) {
    return (
      <>
        <PageHeader title="Client" note="" />
        <main>
          <ErrorNotice error={error} />
          {!error && <p className="meta" role="status">Loading…</p>}
          <p><Link to="/clients">Back to clients</Link></p>
        </main>
      </>
    );
  }
  return (
    <>
      <PageHeader title={detail.name}
        note={`${detail.status === "archived" ? "Archived" : "Active"} client · created ${formatDate(detail.createdAt)} · ${plural(detail.projectCount, "project")}`}>
        <Link to="/clients" className="button-link secondary">All clients</Link>
        {detail.status === "active" && (
          <button type="button" id="client-new-project" onClick={() => actions.newProject(detail.id)}>New project</button>
        )}
        {actions.clientMenu(detail, { withNewProject: false })}
      </PageHeader>
      <main className="clients-page">
        <ErrorNotice error={error} />
        {detail.status !== "active" && (
          <Notice kind="warn">This client is archived. Its projects and their history stay available; reactivate it to add projects or new assets.</Notice>
        )}
        <section className="card">
          <h2>About</h2>
          <p className="pre-line">{detail.description || <span className="meta">No description.</span>}</p>
        </section>
        <section aria-labelledby="client-projects">
          <h2 id="client-projects">Projects</h2>
          {detail.projects.length === 0 ? (
            <section className="card empty-state">
              <p className="meta">No project yet.</p>
              {detail.status === "active" && <button type="button" onClick={() => actions.newProject(detail.id)}>New project</button>}
            </section>
          ) : (
            <ul className="record-grid" aria-label={`Projects of ${detail.name}`}>
              {detail.projects.map((project) => (
                <li key={project.id} className={`record-card${project.status === "archived" ? " is-archived" : ""}`}>
                  <div className="record-head">
                    <Link className="record-title" to={projectPath(project.id)}>{project.name}</Link>
                    {actions.projectMenu(project)}
                  </div>
                  {project.description && <p className="record-desc">{project.description}</p>}
                  <ProjectCounts project={project} />
                  <div className="record-foot">
                    <span className="meta">Created {formatDate(project.createdAt)}</span>
                    <span className="record-foot-end"><StatusBadge status={project.status} /><Avatar person={project.createdBy} /></span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      </main>
      {actions.dialogs(clients, {
        onClientDeleted: () => navigate("/clients"),
      })}
    </>
  );
}

/** Edit, archive/reactivate, create-project and delete actions with their dialogs, shared by both pages. */
function useRecordActions(refresh: () => Promise<void>, setError: (error: unknown) => void) {
  const { user } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const { project: current, reload: reloadCurrent } = useCurrentProject();
  const [editing, setEditing] = useState<{ client: Client | null } | null>(null);
  const [projectForm, setProjectForm] = useState<{ project: Project | null; clientId: number | null } | null>(null);
  const [removal, setRemoval] = useState<Removal | null>(null);

  const refreshAll = async () => {
    await refresh();
    if (current) await reloadCurrent();
  };

  async function setStatus(kind: "clients" | "projects", record: { id: number; name: string }, next: "active" | "archived") {
    try {
      await api(`/api/${kind}/${record.id}/${next === "archived" ? "archive" : "reactivate"}`, { method: "POST" });
      toast(`${record.name} ${next === "archived" ? "archived" : "reactivated"}`);
      await refreshAll();
    } catch (failure) {
      setError(failure);
    }
  }

  // `withNewProject: false` on the client's own page, where the header has the button.
  const clientMenu = (client: Client, { withNewProject = true }: { withNewProject?: boolean } = {}) => (
    <Menu label={`Actions for ${client.name}`} items={[
      { label: "View projects", icon: "datasets", onSelect: () => navigate(`/clients/${client.id}`) },
      { label: "Edit", icon: "edit", onSelect: () => setEditing({ client }) },
      { label: "New project", icon: "folderplus", hidden: !withNewProject || client.status !== "active",
        onSelect: () => setProjectForm({ project: null, clientId: client.id }) },
      client.status === "active"
        ? { label: "Archive", icon: "archive", onSelect: () => void setStatus("clients", client, "archived") }
        : { label: "Reactivate", icon: "restore", onSelect: () => void setStatus("clients", client, "active") },
      { label: "Delete", icon: "trash", danger: true, hidden: !user?.isAdmin,
        onSelect: () => setRemoval({ kind: "client", client }) },
    ]} />
  );

  const projectMenu = (project: Project) => (
    <Menu label={`Actions for ${project.name}`} items={[
      { label: "Open workspace", icon: "datasets", onSelect: () => navigate(projectPath(project.id)) },
      { label: "Edit", icon: "edit", onSelect: () => setProjectForm({ project, clientId: project.clientId }) },
      project.status === "active"
        ? { label: "Archive", icon: "archive", onSelect: () => void setStatus("projects", project, "archived") }
        : { label: "Reactivate", icon: "restore", onSelect: () => void setStatus("projects", project, "active") },
      { label: "Delete", icon: "trash", danger: true, hidden: !user?.isAdmin,
        onSelect: () => setRemoval({ kind: "project", project }) },
    ]} />
  );

  /** The question for the delete dialog. A client must be empty; a project goes with everything in it, so its name is typed. */
  function removalTarget(after: { onClientDeleted?: () => void }): DeleteTarget | null {
    if (!removal) return null;
    if (removal.kind === "client") {
      const { client } = removal;
      return {
        title: `Delete client ${client.name}?`,
        message: "Only a client without projects can be deleted. To keep its history, archive it instead.",
        run: async () => {
          await api(`/api/clients/${client.id}`, { method: "DELETE" });
          toast(`Client ${client.name} deleted`);
          if (after.onClientDeleted) after.onClientDeleted();
          else await refreshAll();
        },
      };
    }
    const { project } = removal;
    const { datasets, checkpoints, sessions, runs } = project.counts;
    return {
      title: `Delete project ${project.name}?`,
      typeToConfirm: project.name,
      message: `This permanently deletes the project with everything in it: ${plural(datasets, "dataset")}, ${plural(checkpoints, "checkpoint")}, `
        + `${plural(sessions, "session")} and ${plural(runs, "run")}, files and records. It cannot be undone. To keep the history, archive the project instead.`,
      run: async () => {
        await api<DeleteResult>(`/api/projects/${project.id}?confirm=${encodeURIComponent(project.name)}`, { method: "DELETE" });
        toast(`Project ${project.name} deleted`);
        if (current?.id === project.id) await refresh(); // the open project is gone: nothing to reload
        else await refreshAll();
      },
    };
  }

  const dialogs = (clients: Client[], after: {
    onClientCreated?: (client: Client) => void; onProjectCreated?: (project: Project) => void; onClientDeleted?: () => void;
  }) => (
    <>
      <ClientModal open={Boolean(editing)} client={editing?.client ?? null} onClose={() => setEditing(null)}
        onSaved={async (saved) => {
          const created = !editing?.client;
          setEditing(null);
          if (created && after.onClientCreated) {
            after.onClientCreated(saved);
            return;
          }
          toast(`Client ${saved.name} saved`);
          await refreshAll();
        }} />
      <ProjectModal open={Boolean(projectForm)} project={projectForm?.project ?? null} clients={clients}
        clientId={projectForm?.clientId ?? null} onClose={() => setProjectForm(null)}
        onSaved={async (saved) => {
          const created = !projectForm?.project;
          setProjectForm(null);
          toast(created ? `Project ${saved.name} created for ${saved.clientName}` : `Project ${saved.name} saved`);
          if (created && after.onProjectCreated) after.onProjectCreated(saved);
          await refreshAll();
        }} />
      <DeleteDialog target={removalTarget(after)} onClose={() => setRemoval(null)} />
    </>
  );

  return {
    clientMenu, projectMenu, dialogs,
    editClient: (client: Client | null) => setEditing({ client }),
    editProject: (project: Project) => setProjectForm({ project, clientId: project.clientId }),
    newProject: (clientId: number | null) => setProjectForm({ project: null, clientId }),
  };
}

export function ProjectCounts({ project }: { project: Project }) {
  const counts = project.counts;
  return (
    <div className="record-stats" aria-label="Assets">
      <span data-tip="Datasets" data-tip-hint="Dataset folders in this project."><strong>{counts.datasets}</strong> datasets</span>
      <span data-tip="Checkpoints" data-tip-hint="Trained model files in this project."><strong>{counts.checkpoints}</strong> checkpoints</span>
      <span data-tip="Runs" data-tip-hint="Training runs recorded by the platform."><strong>{counts.runs}</strong> runs</span>
    </div>
  );
}
