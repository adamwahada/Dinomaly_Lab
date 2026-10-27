import type { ReactNode } from "react";

import { Icon } from "./Icons";
import { Pager, type Paging } from "./Pager";

/** A list wrapped in one card: a header bar (title, search, actions), the table, and the pager. */
export function TableCard({ title, search, onSearch, searchLabel, searchPlaceholder = "Search", actions, filters, note, paging, pageSizes, children, id }: {
  title?: ReactNode;
  search?: string;
  onSearch?: (value: string) => void;
  searchLabel?: string;
  searchPlaceholder?: string;
  actions?: ReactNode;
  /** Extra controls shown in a bar under the header (e.g. date range). */
  filters?: ReactNode;
  note?: ReactNode;
  paging?: Paging;
  pageSizes?: number[];
  children: ReactNode;
  id?: string;
}) {
  return (
    <section className="table-card card" id={id}>
      <div className="table-card-head">
        {title && <h2>{title}</h2>}
        {onSearch && (
          <label className="table-search">
            <Icon name="search" size={16} className="" />
            <span className="visually-hidden">{searchLabel ?? "Search"}</span>
            <input type="search" value={search ?? ""} placeholder={searchPlaceholder} autoComplete="off" spellCheck={false}
              onChange={(event) => onSearch(event.target.value)} />
          </label>
        )}
        {actions && <div className="table-actions">{actions}</div>}
      </div>
      {filters && <div className="table-filters">{filters}</div>}
      {note && <p className="table-note">{note}</p>}
      <div className="table-scroll">{children}</div>
      {paging && <Pager paging={paging} sizes={pageSizes} />}
    </section>
  );
}
