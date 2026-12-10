import type { ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";
import { Kbd } from "./Badge";

export function Menu({
  ariaLabel,
  className,
  children,
}: {
  ariaLabel?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      role="menu"
      aria-label={ariaLabel}
      className={className ? `ui-menu ${className}` : "ui-menu"}
    >
      {children}
    </div>
  );
}

export function MenuItem({
  icon,
  shortcut,
  selected = false,
  tone,
  disabled = false,
  onSelect,
  children,
}: {
  icon?: UiIconName;
  shortcut?: string;
  selected?: boolean;
  tone?: "danger";
  disabled?: boolean;
  onSelect?: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      disabled={disabled}
      data-selected={selected || undefined}
      data-tone={tone}
      className="ui-menu-item"
      onClick={onSelect}
    >
      {icon && <UiIcon name={icon} size="md" />}
      <span className="ui-menu-item-label">{children}</span>
      {shortcut && <Kbd>{shortcut}</Kbd>}
      {selected && <UiIcon name="check" size="sm" />}
    </button>
  );
}

export function MenuSeparator() {
  return <div role="separator" className="ui-menu-sep" />;
}
