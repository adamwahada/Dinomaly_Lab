import { useEffect, useLayoutEffect, useRef, useState } from "react";

/** One tooltip for the whole app. Anything with `data-tip` (the title) and, optionally, `data-tip-hint` (one short
 * line saying what it does) gets a small grey bubble on hover or keyboard focus: above the element, or below when
 * there is no room, kept inside the window. It lives in the browser's top layer (popover), so it also shows over an
 * open dialog and is never clipped by a scrolling table. It is for sighted pointers only: the buttons keep their
 * own aria-label, so the bubble is hidden from screen readers. */

interface Tip { title: string; hint: string; rect: DOMRect }

const DELAY_MS = 250;
const GAP = 10;
const MARGIN = 8;

type PopoverNode = HTMLDivElement & { showPopover?: () => void; hidePopover?: () => void };

export function TooltipLayer() {
  const node = useRef<PopoverNode>(null);
  const [tip, setTip] = useState<Tip | null>(null);

  useEffect(() => {
    let timer = 0;
    let target: HTMLElement | null = null;
    const hide = () => { window.clearTimeout(timer); target = null; setTip(null); };
    const show = (element: HTMLElement, delay: number) => {
      window.clearTimeout(timer);
      target = element;
      timer = window.setTimeout(() => {
        if (!element.isConnected) { hide(); return; }
        setTip({ title: element.dataset.tip ?? "", hint: element.dataset.tipHint ?? "", rect: element.getBoundingClientRect() });
      }, delay);
    };
    const tipped = (event: Event) => (event.target as Element | null)?.closest?.<HTMLElement>("[data-tip]") ?? null;

    const over = (event: PointerEvent) => {
      if (event.pointerType === "touch") return;
      const element = tipped(event);
      if (element === target) return;
      if (!element) { hide(); return; }
      setTip(null);
      show(element, DELAY_MS);
    };
    const focus = (event: FocusEvent) => {
      const element = tipped(event);
      if (element?.matches(":focus-visible")) { setTip(null); show(element, 0); }
    };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") hide(); };

    document.addEventListener("pointerover", over);
    document.addEventListener("focusin", focus);
    document.addEventListener("focusout", hide);
    document.addEventListener("pointerdown", hide, true);
    document.addEventListener("keydown", escape);
    document.documentElement.addEventListener("pointerleave", hide);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("pointerover", over);
      document.removeEventListener("focusin", focus);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("pointerdown", hide, true);
      document.removeEventListener("keydown", escape);
      document.documentElement.removeEventListener("pointerleave", hide);
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
    };
  }, []);

  useLayoutEffect(() => {
    const element = node.current;
    if (!element) return;
    if (!tip) {
      if (element.matches(":popover-open")) element.hidePopover?.();
      return;
    }
    if (!element.matches(":popover-open")) element.showPopover?.();
    const { width, height } = element.getBoundingClientRect();
    const centre = tip.rect.left + tip.rect.width / 2;
    const left = Math.min(Math.max(centre - width / 2, MARGIN), Math.max(MARGIN, window.innerWidth - width - MARGIN));
    const above = tip.rect.top - height - GAP >= MARGIN;
    element.style.left = `${left}px`;
    element.style.top = `${above ? tip.rect.top - height - GAP : tip.rect.bottom + GAP}px`;
    element.dataset.side = above ? "top" : "bottom";
    element.style.setProperty("--arrow-x", `${Math.min(Math.max(centre - left, 14), width - 14)}px`);
  }, [tip]);

  return (
    <div ref={node} className="tip" role="tooltip" aria-hidden="true" {...({ popover: "manual" } as object)}>
      {tip && <strong>{tip.title}</strong>}
      {tip?.hint && <span>{tip.hint}</span>}
    </div>
  );
}
