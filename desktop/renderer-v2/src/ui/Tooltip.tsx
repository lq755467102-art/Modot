import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Kbd } from "./Badge";

export function Tooltip({
  content,
  shortcut,
  side = "top",
  delay = 400,
  children,
}: {
  content: ReactNode;
  shortcut?: string;
  side?: "top" | "bottom";
  delay?: number;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const id = useId();

  useEffect(() => () => window.clearTimeout(timer.current), []);

  function show(immediate = false) {
    window.clearTimeout(timer.current);
    if (immediate) setOpen(true);
    else timer.current = window.setTimeout(() => setOpen(true), delay);
  }
  function hide() {
    window.clearTimeout(timer.current);
    setOpen(false);
  }

  return (
    <span
      className="ui-tooltip-anchor"
      onPointerEnter={() => show(false)}
      onPointerLeave={hide}
      onFocus={() => show(true)}
      onBlur={hide}
      aria-describedby={open ? id : undefined}
    >
      {children}
      {open && (
        <span id={id} role="tooltip" data-side={side} className="ui-tooltip">
          <span>{content}</span>
          {shortcut && <Kbd>{shortcut}</Kbd>}
        </span>
      )}
    </span>
  );
}
