import type { ButtonHTMLAttributes, ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "icon";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  icon?: UiIconName;
  iconRight?: UiIconName;
  children?: ReactNode;
}

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  icon,
  iconRight,
  disabled,
  className,
  type = "button",
  children,
  ...rest
}: ButtonProps) {
  const iconSize = size === "sm" ? "sm" : "md";
  return (
    <button
      type={type}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      data-variant={variant}
      data-size={size}
      className={className ? `ui-btn ${className}` : "ui-btn"}
      {...rest}
    >
      <span className="ui-btn-label" data-hidden={loading || undefined} style={{ display: "inline-flex", alignItems: "center", gap: "var(--space-1_5)" }}>
        {icon && <UiIcon name={icon} size={iconSize} />}
        {children}
        {iconRight && <UiIcon name={iconRight} size={iconSize} />}
      </span>
      {loading && (
        <span className="ui-btn-spinner" aria-hidden="true">
          <UiIcon name="reload" size={iconSize} className="ui-spin" />
        </span>
      )}
    </button>
  );
}
