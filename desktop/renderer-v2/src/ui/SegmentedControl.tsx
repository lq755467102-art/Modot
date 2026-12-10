import type { KeyboardEvent } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  icon?: UiIconName;
  disabled?: boolean;
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  className,
}: {
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  className?: string;
}) {
  const activeIndex = Math.max(
    0,
    options.findIndex(o => o.value === value),
  );
  const count = Math.max(1, options.length);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const dir = e.key === "ArrowRight" ? 1 : -1;
    for (let step = 1; step <= options.length; step++) {
      const next = options[(activeIndex + dir * step + options.length) % options.length];
      if (next && !next.disabled) {
        onChange(next.value);
        break;
      }
    }
  }

  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
      className={className ? `ui-segmented ${className}` : "ui-segmented"}
    >
      <span
        aria-hidden="true"
        className="ui-segmented-thumb"
        style={{
          width: `calc((100% - 4px) / ${count})`,
          transform: `translateX(${activeIndex * 100}%)`,
        }}
      />
      {options.map(option => {
        const checked = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={checked}
            disabled={option.disabled}
            tabIndex={checked ? 0 : -1}
            className="ui-segmented-item"
            onClick={() => onChange(option.value)}
          >
            {option.icon && <UiIcon name={option.icon} size="sm" />}
            <span>{option.label}</span>
          </button>
        );
      })}
    </div>
  );
}
