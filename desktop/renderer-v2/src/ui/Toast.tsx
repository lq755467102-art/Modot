import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { UiIcon, type UiIconName } from "../UiIcon";
import { Button } from "./Button";
import type { SemanticTone } from "./Badge";

export interface ToastAction {
  label: string;
  onClick: () => void | Promise<void>;
}

export interface ToastMessage {
  id: string;
  title: string;
  description?: string;
  tone?: Exclude<SemanticTone, "neutral">;
  durationMs?: number;
  action?: ToastAction;
}

export type ToastInput = Omit<ToastMessage, "id"> & { id?: string };

const toneIcon: Record<NonNullable<ToastMessage["tone"]>, UiIconName> = {
  accent: "sparkles",
  success: "check-circle",
  warning: "alert",
  danger: "x-circle",
  info: "info",
};

export function ToastItem({
  toast,
  onDismiss,
}: {
  toast: ToastMessage;
  onDismiss: (id: string) => void;
}) {
  const [paused, setPaused] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const duration = toast.durationMs ?? 4500;

  useEffect(() => {
    if (paused || actionBusy || duration <= 0) return;
    const timer = window.setTimeout(() => onDismiss(toast.id), duration);
    return () => window.clearTimeout(timer);
  }, [paused, actionBusy, duration, toast.id, onDismiss]);

  const tone = toast.tone ?? "info";
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      data-tone={tone}
      className="ui-toast"
      onPointerEnter={() => setPaused(true)}
      onPointerLeave={() => setPaused(false)}
    >
      <span className="ui-toast-icon" aria-hidden="true">
        <UiIcon name={toneIcon[tone]} size="md" />
      </span>
      <div className="ui-toast-copy">
        <strong>{toast.title}</strong>
        {toast.description && <span>{toast.description}</span>}
      </div>
      {toast.action && (
        <button
          type="button"
          className="ui-toast-action"
          disabled={actionBusy}
          onClick={async () => {
            if (actionBusy) return;
            setActionBusy(true);
            try {
              await toast.action?.onClick();
            } finally {
              onDismiss(toast.id);
            }
          }}
        >
          {toast.action.label}
        </button>
      )}
      <Button variant="icon" size="sm" icon="close" aria-label="关闭通知" onClick={() => onDismiss(toast.id)} />
    </div>
  );
}

export function ToastViewport({
  toasts,
  onDismiss,
}: {
  toasts: readonly ToastMessage[];
  onDismiss: (id: string) => void;
}) {
  if (!toasts.length) return null;
  return (
    <div className="ui-toast-stack" aria-live="polite">
      {toasts.map(toast => (
        <ToastItem key={toast.id} toast={toast} onDismiss={onDismiss} />
      ))}
    </div>
  );
}

interface ToastContextValue {
  toasts: readonly ToastMessage[];
  toast: (input: ToastInput) => string;
  dismiss: (id: string) => void;
}

const noopContext: ToastContextValue = {
  toasts: [],
  toast: () => "",
  dismiss: () => {},
};

const ToastContext = createContext<ToastContextValue>(noopContext);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const serial = useRef(0);

  const dismiss = useCallback((id: string) => {
    setToasts(old => old.filter(item => item.id !== id));
  }, []);

  const toast = useCallback((input: ToastInput) => {
    const id = input.id ?? `toast-${++serial.current}`;
    const entry: ToastMessage = { ...input, id };
    setToasts(old => {
      const next = old.filter(item => item.id !== id);
      return [...next, entry].slice(-3);
    });
    return id;
  }, []);

  const value = useMemo(() => ({ toasts, toast, dismiss }), [toasts, toast, dismiss]);
  return <ToastContext.Provider value={value}>{children}</ToastContext.Provider>;
}

export function useToast() {
  const { toast, dismiss } = useContext(ToastContext);
  return { toast, dismiss };
}

export function ToastHost() {
  const { toasts, dismiss } = useContext(ToastContext);
  return <ToastViewport toasts={toasts} onDismiss={dismiss} />;
}
