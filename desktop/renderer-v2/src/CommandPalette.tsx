// 全局命令面板（Ctrl+K）：支持最近会话跳转、一键切换默认模型、视图切换、快捷动作、外观主题与密度一键切换。
// 主要引用方包括 `App.tsx`。

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { UiIcon, type UiIconName } from "./UiIcon";
import { Badge, Kbd } from "./ui";
import { useUiLanguage } from "./UiLanguage";
import "./command-palette.css";

export type CommandPaletteItem = {
  id: string;
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: UiIconName;
  leading?: ReactNode;
  shortcut?: string;
  badge?: string;
  disabled?: boolean;
  onlyWhenSearching?: boolean;
  onSelect: () => void;
};

export function CommandPalette({
  open,
  items,
  onClose,
}: {
  open: boolean;
  items: readonly CommandPaletteItem[];
  onClose: () => void;
}) {
  const { t } = useUiLanguage();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const previousFocus = useRef<HTMLElement | null>(null);
  const listboxId = useId();

  useEffect(() => {
    if (!open) return;
    previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery("");
    setActiveIndex(0);
    requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }));
    return () => {
      const target = previousFocus.current;
      previousFocus.current = null;
      if (target?.isConnected && !target.closest("[inert],[hidden]")) {
        requestAnimationFrame(() => target.focus({ preventScroll: true }));
      }
    };
  }, [open]);

  const filtered = useMemo(() => {
    const terms = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return items.filter(item => !item.onlyWhenSearching);
    return items.filter(item => {
      const haystack = `${item.label} ${item.hint ?? ""} ${item.group} ${item.keywords ?? ""}`.toLocaleLowerCase();
      return terms.every(term => haystack.includes(term));
    });
  }, [items, query]);

  const grouped = useMemo(() => {
    const map = new Map<string, Array<{ item: CommandPaletteItem; index: number }>>();
    filtered.forEach((item, index) => {
      const bucket = map.get(item.group) ?? [];
      bucket.push({ item, index });
      map.set(item.group, bucket);
    });
    return Array.from(map.entries());
  }, [filtered]);

  useEffect(() => {
    setActiveIndex(current => {
      if (!filtered.length) return 0;
      const clamped = Math.min(current, filtered.length - 1);
      if (!filtered[clamped]?.disabled) return clamped;
      const firstEnabled = filtered.findIndex(item => !item.disabled);
      return firstEnabled >= 0 ? firstEnabled : 0;
    });
  }, [filtered]);

  useEffect(() => {
    if (!open) return;
    const active = listRef.current?.querySelector<HTMLElement>('[data-active="true"]');
    active?.scrollIntoView({ block: "nearest" });
  }, [open, activeIndex, query]);

  if (!open) return null;

  function move(delta: number) {
    if (!filtered.length) return;
    let next = activeIndex;
    for (let step = 0; step < filtered.length; step++) {
      next = (next + delta + filtered.length) % filtered.length;
      if (!filtered[next]?.disabled) {
        setActiveIndex(next);
        return;
      }
    }
  }

  function run(item: CommandPaletteItem | undefined) {
    if (!item || item.disabled) return;
    onClose();
    item.onSelect();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      move(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(-1);
    } else if (event.key === "Home") {
      event.preventDefault();
      const first = filtered.findIndex(item => !item.disabled);
      if (first >= 0) setActiveIndex(first);
    } else if (event.key === "End") {
      event.preventDefault();
      for (let i = filtered.length - 1; i >= 0; i--) {
        if (!filtered[i]?.disabled) {
          setActiveIndex(i);
          break;
        }
      }
    } else if (event.key === "Enter") {
      event.preventDefault();
      run(filtered[activeIndex]);
    }
  }

  const activeItem = filtered[activeIndex];
  const activeOptionId = activeItem ? `${listboxId}-opt-${activeIndex}` : undefined;

  return (
    <div
      className="global-palette-backdrop"
      onPointerDown={event => {
        if (event.target === event.currentTarget) onClose();
      }}
      onKeyDown={handleKeyDown}
    >
      <div
        className="global-palette"
        role="dialog"
        aria-modal="true"
        aria-label={t("命令面板")}
      >
        <div className="global-palette-header">
          <UiIcon name="search" size="md" />
          <input
            ref={inputRef}
            type="search"
            className="global-palette-input"
            role="combobox"
            aria-expanded="true"
            aria-controls={listboxId}
            aria-activedescendant={activeOptionId}
            aria-label={t("搜索命令或跳转…")}
            placeholder={t("搜索会话、模型、视图或命令…")}
            value={query}
            onChange={event => {
              setQuery(event.currentTarget.value);
              setActiveIndex(0);
            }}
          />
          <Kbd>Esc</Kbd>
        </div>

        <div ref={listRef} id={listboxId} role="listbox" className="global-palette-list">
          {!grouped.length ? (
            <div className="global-palette-empty">{t("没有匹配的命令")}</div>
          ) : (
            grouped.map(([group, entries]) => (
              <div className="global-palette-group" key={group} role="group" aria-label={group}>
                <div className="global-palette-group-title">{group}</div>
                {entries.map(({ item, index }) => {
                  const active = index === activeIndex && !item.disabled;
                  return (
                    <button
                      key={item.id}
                      id={`${listboxId}-opt-${index}`}
                      type="button"
                      role="option"
                      aria-selected={active}
                      data-active={active || undefined}
                      disabled={item.disabled}
                      className="global-palette-item"
                      onPointerMove={() => {
                        if (!item.disabled && activeIndex !== index) setActiveIndex(index);
                      }}
                      onClick={() => run(item)}
                    >
                      {item.leading ? (
                        <span className="global-palette-item-leading" aria-hidden="true">
                          {item.leading}
                        </span>
                      ) : (
                        <span className="global-palette-item-icon">
                          <UiIcon name={item.icon ?? "command"} size="md" />
                        </span>
                      )}
                      <span className="global-palette-item-copy">
                        <span className="global-palette-item-label">{item.label}</span>
                        {item.hint && <span className="global-palette-item-hint">{item.hint}</span>}
                      </span>
                      <span className="global-palette-item-meta">
                        {item.badge && <Badge tone="accent">{item.badge}</Badge>}
                        {item.shortcut && <Kbd>{item.shortcut}</Kbd>}
                      </span>
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <footer className="global-palette-footer">
          <div className="global-palette-hints">
            <span><Kbd>↑↓</Kbd> {t("选择")}</span>
            <span><Kbd>Enter</Kbd> {t("执行")}</span>
            <span><Kbd>Esc</Kbd> {t("关闭")}</span>
          </div>
          <span>Modot</span>
        </footer>
      </div>
    </div>
  );
}
