import { Link, NavLink, useMatch } from "react-router";

import { useAuth } from "../app/auth";
import { projectPath, useCurrentProject } from "../app/project";
import { OctomiroLogo } from "./Brand";
import { Icon, type IconName } from "./Icons";

const initials = (name: string) =>
  name.split(/[\s._@-]+/).filter(Boolean).slice(0, 2).map((word) => word[0].toUpperCase()).join("") || "?";

function Item({ to, icon, label }: { to: string; icon: IconName; label: string }) {
  return (
    <NavLink to={to} className={({ isActive }) => `side-item${isActive ? " current" : ""}`}>
      <Icon name={icon} /><span>{label}</span>
    </NavLink>
  );
}

/** The docked sidebar, as on the YOLO platform: sections, the account at the bottom, hideable. */
export function Sidebar({ onHide }: { onHide: () => void }) {
  const { user, signOut } = useAuth();
  const name = user?.name ?? "";
  // The workspace being worked in: only on a project's own pages, once that project has loaded.
  const inProject = useMatch("/projects/:projectId/*");
  const { project } = useCurrentProject();
  const workspace = inProject && project && project.id === Number(inProject.params.projectId) ? project : null;
  const paused = workspace ? workspace.status === "archived" || workspace.clientStatus === "archived" : false;
  return (
    <aside className="sidebar" id="sidebar" aria-label="Sidebar">
      <div className="side-brand">
        <Link to="/" className="side-home" aria-label="Dinomaly, first page">
          <OctomiroLogo width={128} />
        </Link>
        <button className="icon-btn" type="button" onClick={onHide} aria-label="Hide the sidebar" data-tip="Hide the sidebar"
          aria-expanded="true" aria-controls="sidebar">
          <Icon name="panel" />
        </button>
      </div>
      <nav className="side-nav" aria-label="Main">
        <div className="side-section">Workspace</div>
        <Item to="/clients" icon="building" label="Clients" />
        <div className="side-section">Training</div>
        <Item to="/queue" icon="queue" label="Queue" />
        {user?.isAdmin && (
          <>
            <div className="side-section">Administration</div>
            <Item to="/users" icon="users" label="Users" />
          </>
        )}
      </nav>
      {workspace && (
        <Link to={projectPath(workspace.id)} className="side-workspace" id="active-workspace"
          title={`${workspace.clientName} / ${workspace.name}${paused ? " (archived)" : ""}`}>
          <span className="side-workspace-icon" aria-hidden="true"><Icon name="layers" size={18} className="" /></span>
          <span className="side-who">
            <small className="side-workspace-label">Active workspace</small>
            <strong>{workspace.clientName} / {workspace.name}</strong>
          </span>
          <span className={`side-dot${paused ? " archived" : ""}`} role="img" aria-label={paused ? "Archived" : "Active"} />
        </Link>
      )}
      <div className="side-account">
        <NavLink to="/account" className={({ isActive }) => `side-user${isActive ? " current" : ""}`} data-tip="My account" data-tip-hint="Your profile and password.">
          <span className="side-avatar" aria-hidden="true">{initials(name)}</span>
          <span className="side-who">
            <strong id="current-user">{name}</strong>
            <small>{user?.email}{user?.isAdmin ? " · admin" : ""}</small>
          </span>
        </NavLink>
        <button id="logout" className="side-item side-signout" type="button" onClick={signOut}>
          <Icon name="logout" /><span>Sign out</span>
        </button>
      </div>
    </aside>
  );
}
