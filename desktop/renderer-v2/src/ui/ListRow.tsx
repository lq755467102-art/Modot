import type { ButtonHTMLAttributes, ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export interface ListRowProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  icon?: UiIconName;
  selected?: boolean;
  meta?: ReactNode;
  depth?: number;
  children: ReactNode;
}

export function ListRow({
  icon,
  selected = false,
  meta,
  depth = 0,
  className,
  style,
  children,
  ...rest
}: ListRowProps) {
  return (
    <button
      type="button"
      data-selected={selected || undefined}
      aria-current={selected ? "page" : undefined}
      className={className ? `ui-list-row ${className}` : "ui-list-row"}
      style={depth > 0 ? { paddingInlineStart: `calc(var(--space-2) + ${depth * 14}px)`, ...style } : style}
      {...rest}
    >
      {icon && <UiIcon name={icon} size="md" />}
      <span className="ui-list-row-label">{children}</span>
      {meta && <span className="ui-list-row-meta">{meta}</span>}
    </button>
  );
}
