import { useEffect, useState } from "react";
import { Outlet } from "react-router";

import { LiveProvider } from "../app/live";
import { CurrentProjectProvider } from "../app/project";
import { Icon } from "./Icons";
import { ForcedPasswordModal } from "./PasswordForms";
import { Sidebar } from "./Sidebar";
import { TooltipLayer } from "./Tooltip";

const KEY = "dinomaly.sidebar";
const narrow = () => window.matchMedia?.("(max-width: 860px)").matches ?? false;

function savedOpen(): boolean {
  try {
    const value = localStorage.getItem(KEY);
    if (value === "open") return true;
    if (value === "closed") return false;
  } catch {
    // Storage blocked (private mode): use the default.
  }
  return !narrow(); // open by default, closed on a phone where it would fill the screen
}

/** Signed-in pages: the docked sidebar (hideable, remembered) beside the page's own header and main. */
export function AppLayout() {
  const [open, setOpen] = useState(savedOpen);
  useEffect(() => {
    try {
      localStorage.setItem(KEY, open ? "open" : "closed");
    } catch {
      // Not remembered when storage is blocked.
    }
  }, [open]);
  return (
    <LiveProvider>
    <CurrentProjectProvider>
    <div className={`shell${open ? "" : " collapsed"}`}>
      {open && <Sidebar onHide={() => setOpen(false)} />}
      <div className="shell-main">
        {!open && (
          <button className="icon-btn side-reopen" type="button" onClick={() => setOpen(true)}
            data-tip="Show the sidebar" aria-label="Show the sidebar" aria-expanded="false" aria-controls="sidebar">
            <Icon name="panel" />
          </button>
        )}
        <Outlet />
      </div>
      <ForcedPasswordModal />
      <TooltipLayer />
    </div>
    </CurrentProjectProvider>
    </LiveProvider>
  );
}
