import type { KeyboardEvent, ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export interface TabItem<T extends string> {
  id: T;
  label: string;
  icon?: UiIconName;
  badge?: ReactNode;
}

export function Tabs<T extends string>({
  items,
  activeId,
  onChange,
  ariaLabel,
  className,
}: {
  items: readonly TabItem<T>[];
  activeId: T;
  onChange: (id: T) => void;
  ariaLabel: string;
  className?: string;
}) {
  const index = Math.max(0, items.findIndex(item => item.id === activeId));

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Home" && e.key !== "End") return;
    e.preventDefault();
    const nextIdx =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? items.length - 1
          : (index + (e.key === "ArrowRight" ? 1 : -1) + items.length) % items.length;
    const next = items[nextIdx];
    if (next) onChange(next.id);
  }

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
      className={className ? `ui-tabs ${className}` : "ui-tabs"}
    >
      {items.map(item => {
        const selected = item.id === activeId;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={selected}
            tabIndex={selected ? 0 : -1}
            className="ui-tab"
            onClick={() => onChange(item.id)}
          >
            {item.icon && <UiIcon name={item.icon} size="sm" />}
            <span>{item.label}</span>
            {item.badge}
          </button>
        );
      })}
    </div>
  );
}
