import { useEffect, useId, useRef, useState } from "react";

import { Icon, type IconName } from "./Icons";

export interface MenuItem {
  label: string;
  icon: IconName;
  onSelect: () => void;
  danger?: boolean;
  disabled?: boolean;
  hidden?: boolean;
}

/** A "…" button opening a short list of actions. Escape or a click elsewhere closes it. */
export function Menu({ label, items }: { label: string; items: MenuItem[] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => { if (!ref.current?.contains(event.target as Node)) setOpen(false); };
    const key = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [open]);
  return (
    <div className="menu" ref={ref}>
      <button type="button" className="icon-act menu-button" aria-label={label} aria-haspopup="menu" aria-expanded={open}
        aria-controls={id} data-tip="More actions" onClick={(event) => { event.stopPropagation(); setOpen(!open); }}>
        <Icon name="more" size={17} className="" />
      </button>
      {open && (
        <ul className="menu-list" role="menu" id={id}>
          {items.filter((item) => !item.hidden).map((item) => (
            <li key={item.label} role="none">
              <button type="button" role="menuitem" className={item.danger ? "danger" : undefined} disabled={item.disabled}
                onClick={(event) => { event.stopPropagation(); setOpen(false); item.onSelect(); }}>
                <Icon name={item.icon} size={16} className="" />{item.label}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
