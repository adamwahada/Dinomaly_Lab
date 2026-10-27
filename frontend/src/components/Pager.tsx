import { useEffect, useMemo, useState } from "react";

import { Icon } from "./Icons";

export interface Paging {
  total: number;
  /** 0-based current page. */
  page: number;
  size: number;
  pages: number;
  setPage: (page: number) => void;
  setSize: (size: number) => void;
}

/** Client-side paging of a list. `resetKey` sends the list back to page 1 when a search or filter changes. */
export function usePaging<T>(items: T[], resetKey = "", initialSize = 10): { slice: T[]; paging: Paging } {
  const [size, setSize] = useState(initialSize);
  const [page, setPage] = useState(0);
  useEffect(() => setPage(0), [size, resetKey]);
  const pages = Math.max(1, Math.ceil(items.length / size));
  const current = Math.min(page, pages - 1); // a shorter list never leaves you on a missing page
  const slice = useMemo(() => items.slice(current * size, current * size + size), [items, current, size]);
  return { slice, paging: { total: items.length, page: current, size, pages, setPage, setSize } };
}

/** "Items per page [10 ▾]   1 – 10 of 16   ‹ ›" */
export function Pager({ paging, sizes = [10, 25, 50, 100], label = "Items per page" }: {
  paging: Paging; sizes?: number[]; label?: string;
}) {
  const { total, page, size, pages, setPage, setSize } = paging;
  const first = total === 0 ? 0 : page * size + 1;
  const last = Math.min(total, (page + 1) * size);
  const id = useMemo(() => `pager-${Math.random().toString(36).slice(2, 8)}`, []);
  return (
    <div className="pager">
      <label htmlFor={id}>{label}</label>
      <select id={id} value={size} onChange={(event) => setSize(Number(event.target.value))}>
        {sizes.map((value) => <option key={value} value={value}>{value}</option>)}
      </select>
      <span className="pager-range" aria-live="polite">{first} – {last} of {total}</span>
      <button type="button" className="icon-act" aria-label="Previous page" disabled={page <= 0} onClick={() => setPage(page - 1)}>
        <Icon name="chevleft" size={17} className="" />
      </button>
      <button type="button" className="icon-act" aria-label="Next page" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>
        <Icon name="chevright" size={17} className="" />
      </button>
    </div>
  );
}
