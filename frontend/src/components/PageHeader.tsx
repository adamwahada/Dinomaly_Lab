import type { ReactNode } from "react";

// The browser tab always reads "Dinomaly LAB" (index.html); pages do not change it.
export function PageHeader({ title, note, children }: { title: string; note?: string; children?: ReactNode }) {
  return (
    <header className={children ? "with-actions" : undefined}>
      <div>
        <h1>{title}</h1>
        {note && <p className="note">{note}</p>}
      </div>
      {children && <div className="header-actions">{children}</div>}
    </header>
  );
}
