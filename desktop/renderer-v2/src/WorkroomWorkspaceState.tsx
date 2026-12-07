// 缓存属于工作间窗口，项目切换只更换消费方，各检出目录保留自己的界面状态。
import {
  createContext, useCallback, useContext, useRef, useSyncExternalStore,
  type Dispatch, type ReactNode, type SetStateAction,
} from "react";

function createWorkspaceCache() {
  return { values: new Map<string, unknown>(), listeners: new Map<string, Set<() => void>>() };
}

const WorkspaceCache = createContext(createWorkspaceCache());

export function WorkroomWorkspaceState({ children }: { children: ReactNode }) {
  const cache = useRef(createWorkspaceCache());
  return <WorkspaceCache.Provider value={cache.current}>{children}</WorkspaceCache.Provider>;
}

export function useWorkspaceState<T>(
  workspace: string, name: string, initial: T | (() => T),
): [T, Dispatch<SetStateAction<T>>] {
  const cache = useContext(WorkspaceCache);
  const key = workspace + ":" + name;
  if (!cache.values.has(key)) cache.values.set(key, typeof initial === "function" ? (initial as () => T)() : initial);
  const snapshot = useCallback(() => cache.values.get(key) as T, [cache, key]);
  const subscribe = useCallback((listener: () => void) => {
    let listeners = cache.listeners.get(key);
    if (!listeners) {
      listeners = new Set();
      cache.listeners.set(key, listeners);
    }
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
      if (!listeners.size) cache.listeners.delete(key);
    };
  }, [cache, key]);
  const value = useSyncExternalStore(subscribe, snapshot);
  const update = useCallback<Dispatch<SetStateAction<T>>>(action => {
    const previous = cache.values.get(key) as T;
    const next = typeof action === "function" ? (action as (value: T) => T)(previous) : action;
    if (Object.is(previous, next)) return;
    cache.values.set(key, next);
    cache.listeners.get(key)?.forEach(listener => listener());
  }, [cache, key]);
  return [value, update];
}
