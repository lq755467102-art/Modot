import type { ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";
import type { SemanticTone } from "./Badge";

export function Skeleton({
  width = "100%",
  height = 14,
  shape = "rect",
  className,
}: {
  width?: number | string;
  height?: number | string;
  shape?: "rect" | "circle";
  className?: string;
}) {
  return (
    <span
      aria-hidden="true"
      data-shape={shape}
      className={className ? `ui-skeleton ${className}` : "ui-skeleton"}
      style={{ width, height }}
    />
  );
}

export function EmptyState({
  icon,
  title,
  description,
  actions,
}: {
  icon: UiIconName;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="ui-empty">
      <div className="ui-empty-icon" aria-hidden="true">
        <UiIcon name={icon} size="xl" />
      </div>
      <h3>{title}</h3>
      {description && <p>{description}</p>}
      {actions && <div className="ui-empty-actions">{actions}</div>}
    </div>
  );
}

const alertIcons: Record<Exclude<SemanticTone, "neutral">, UiIconName> = {
  accent: "sparkles",
  success: "check-circle",
  warning: "alert",
  danger: "x-circle",
  info: "info",
};

export function InlineAlert({
  tone = "info",
  title,
  description,
  action,
}: {
  tone?: Exclude<SemanticTone, "neutral">;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div role={tone === "danger" ? "alert" : "status"} data-tone={tone} className="ui-alert">
      <span className="ui-alert-icon" aria-hidden="true">
        <UiIcon name={alertIcons[tone]} size="md" />
      </span>
      <div className="ui-alert-body">
        <strong>{title}</strong>
        {description && <span>{description}</span>}
      </div>
      {action}
    </div>
  );
}
