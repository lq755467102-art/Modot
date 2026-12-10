import type { ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export type SemanticTone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

export function Badge({
  tone = "neutral",
  icon,
  dot = false,
  live = false,
  className,
  children,
}: {
  tone?: SemanticTone;
  icon?: UiIconName;
  dot?: boolean;
  live?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <span data-tone={tone} className={className ? `ui-badge ${className}` : "ui-badge"}>
      {(dot || live) && <span className="ui-badge-dot" data-live={live || undefined} aria-hidden="true" />}
      {icon && <UiIcon name={icon} size="sm" />}
      <span>{children}</span>
    </span>
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return <kbd className={className ? `ui-kbd ${className}` : "ui-kbd"}>{children}</kbd>;
}
