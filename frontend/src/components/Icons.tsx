import type { ReactNode } from "react";

const PATHS = {
  train: <path d="M8 5v14l11-7z" />,
  datasets: <path d="M3 7h6l2 2h10v10H3z" />,
  checkpoints: <><path d="M12 3l8 4v10l-8 4-8-4V7z" /><path d="M12 12l8-4M12 12v9M12 12L4 8" /></>,
  queue: <path d="M4 6h16M4 12h16M4 18h10" />,
  sessions: <path d="M8 6h13M8 12h13M8 18h13M4 6h.01M4 12h.01M4 18h.01" />,
  users: (
    <>
      <circle cx="9" cy="8" r="3.5" />
      <path d="M2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6" />
      <path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.3c2.1.7 3.5 2.6 3.5 5.7" />
    </>
  ),
  logout: <><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><path d="M16 17l5-5-5-5M21 12H9" /></>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></>,
  trash: <><path d="M3 6h18" /><path d="M8 6V4h8v2" /><path d="M19 6l-1 14H6L5 6" /><path d="M10 11v6M14 11v6" /></>,
  key: <><circle cx="7.5" cy="15.5" r="4.5" /><path d="M10.7 12.3L21 2" /><path d="M16 7l3 3" /><path d="M18 5l2 2" /></>,
  ban: <><circle cx="12" cy="12" r="9" /><path d="M5.6 5.6l12.8 12.8" /></>,
  unban: <><circle cx="12" cy="12" r="9" /><path d="M8 12.5l3 3 5-6" /></>,
  building: (
    <>
      <rect x="4" y="3" width="16" height="18" rx="1.5" />
      <path d="M9 7h1M14 7h1M9 11h1M14 11h1M9 15h1M14 15h1M10 21v-3h4v3" />
    </>
  ),
  folder: <path d="M3 7h6l2 2h10v10H3z" />,
  folderplus: <><path d="M3 7h6l2 2h10v10H3z" /><path d="M12 12v5M9.5 14.5h5" /></>,
  more: <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
  edit: <><path d="M4 20h4L19 9l-4-4L4 16z" /><path d="M13.5 6.5l4 4" /></>,
  archive: <><rect x="3" y="4" width="18" height="4" rx="1" /><path d="M5 8v12h14V8" /><path d="M10 12h4" /></>,
  restore: <><path d="M3 12a9 9 0 1 0 3-6.7" /><path d="M3 4v5h5" /></>,
  search: <><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></>,
  refresh: <><path d="M20 12a8 8 0 1 1-2.6-5.9" /><path d="M20 4v5h-5" /></>,
  filter: <path d="M4 5h16l-6 8v6l-4-2v-4z" />,
  download: <><path d="M12 4v11" /><path d="M7 11l5 5 5-5" /><path d="M5 20h14" /></>,
  copy: <><rect x="9" y="9" width="12" height="12" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h9" /></>,
  palette: (
    <>
      <path d="M12 3a9 9 0 1 0 0 18c1.5 0 2.2-1 2.2-2.1 0-1.6-1.3-1.9-1.3-3.1 0-1 .8-1.8 1.8-1.8H17a4 4 0 0 0 4-4C21 6.6 17 3 12 3z" />
      <circle cx="7.5" cy="11.5" r=".8" /><circle cx="10.5" cy="7.5" r=".8" /><circle cx="15" cy="7.8" r=".8" />
    </>
  ),
  layers: <><path d="M12 2.5l9 5-9 5-9-5z" /><path d="M3 12.5l9 5 9-5" /><path d="M3 17.5l9 5 9-5" /></>,
  chart: <><path d="M4 20V4" /><path d="M4 20h16" /><path d="M8 16v-4M12 16V8M16 16v-6" /></>,
  eye: <><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z" /><circle cx="12" cy="12" r="3" /></>,
  sort: <><path d="M7 4v16M7 20l-3-3M7 20l3-3" /><path d="M17 20V4M17 4l-3 3M17 4l3 3" /></>,
  move: <><rect x="3" y="5" width="9" height="14" rx="1.5" /><path d="M15 12h6M18 9l3 3-3 3" /></>,
  history: <><path d="M3 12a9 9 0 1 0 3-6.7" /><path d="M3 4v5h5" /><path d="M12 8v4l3 2" /></>,
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  chevleft: <path d="M15 18l-6-6 6-6" />,
  chevright: <path d="M9 6l6 6-6 6" />,
  lock: <><rect x="4" y="11" width="16" height="10" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></>,
  userplus: (
    <>
      <circle cx="9" cy="8" r="4" />
      <path d="M2.5 21c0-4 3-6.5 6.5-6.5s6.5 2.5 6.5 6.5" />
      <path d="M19 8v6M16 11h6" />
    </>
  ),
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18, className = "icon" }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {PATHS[name]}
    </svg>
  );
}

/** An icon that is a link (a download): looks and speaks like an IconButton. */
export function IconLink({ icon, label, tip, hint, href, download }: {
  icon: IconName; label: string; tip: string; hint?: string; href: string; download?: string;
}) {
  return (
    <a className="icon-act" href={href} download={download} aria-label={label} data-tip={tip} data-tip-hint={hint}>
      <Icon name={icon} size={17} className="" />
    </a>
  );
}

/** A square icon button for row actions; `label` is the accessible name, `tip` the tooltip's title and `hint`
 * the one line under it saying what the button does exactly (see components/Tooltip.tsx). */
export function IconButton({ icon, label, tip, hint, onClick, danger = false, disabled = false }: {
  icon: IconName; label: string; tip: string; hint?: string; onClick: () => void; danger?: boolean; disabled?: boolean;
}) {
  return (
    <button type="button" className={`icon-act${danger ? " danger" : ""}`} onClick={onClick} aria-label={label}
      data-tip={tip} data-tip-hint={hint} disabled={disabled}>
      <Icon name={icon} size={17} className="" />
    </button>
  );
}
