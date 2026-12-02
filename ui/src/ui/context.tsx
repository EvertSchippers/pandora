import { createContext, useContext, useEffect, useState } from 'react';
import { useStore } from 'zustand';
import type { App, AppActions } from '../core/app';
import type { AppState } from '../core/state';

export interface AppContextValue {
  app: App;
  /** Running against the in-memory FakeApi. */
  demo: boolean;
}

export const AppContext = createContext<AppContextValue | null>(null);

function useAppContext(): AppContextValue {
  const value = useContext(AppContext);
  if (!value) throw new Error('AppContext is missing');
  return value;
}

export const useActions = (): AppActions => useAppContext().app.actions;
export const useIsDemo = (): boolean => useAppContext().demo;

/** Subscribe to a slice of the core state. The selector must return a stable value (no fresh arrays/objects). */
export function useAppState<T>(selector: (state: AppState) => T): T {
  return useStore(useAppContext().app.store, selector);
}

/** The value, but only after it has stopped changing for `delayMs` (slider "settle"). */
export function useSettled<T>(value: T, delayMs: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return settled;
}
