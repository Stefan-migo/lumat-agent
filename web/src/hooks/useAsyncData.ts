import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api";

export type AsyncDataState = "loading" | "ready" | "empty" | "error" | "denied";

export interface AsyncData<T> {
  data: T | null;
  state: AsyncDataState;
  retry: () => void;
  mutate: (next: T) => void;
  error: unknown;
}

function isEmpty<T>(data: T): boolean {
  return Array.isArray(data) && data.length === 0;
}

export interface AsyncDataOptions {
  /** Keep the current data and state while a `refreshKey` reload is in flight.
   *  A background invalidation (the sidebar's realtime refresh, T6/S2) must not
   *  blank the surface the operator is looking at while it refetches. */
  keepData?: boolean;
}

export function useAsyncData<T>(fetcher: () => Promise<T>, enabled = true, refreshKey: string | number = 0, options: AsyncDataOptions = {}): AsyncData<T> {
  const [data, setData] = useState<T | null>(null);
  const [state, setState] = useState<AsyncDataState>("loading");
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState<unknown>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const keepDataRef = useRef(options.keepData);
  keepDataRef.current = options.keepData;
  const loadedRef = useRef(false);
  const requestIdRef = useRef(0);
  const retry = useCallback(() => setAttempt((current) => current + 1), []);
  const mutate = useCallback((next: T) => {
    requestIdRef.current += 1;
    loadedRef.current = true;
    setData(next);
    setState(isEmpty(next) ? "empty" : "ready");
    setError(null);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    const requestId = ++requestIdRef.current;
    if (!keepDataRef.current || !loadedRef.current) setState("loading");
    setError(null);
    fetcherRef.current().then(
      (next) => {
        if (!active || requestIdRef.current !== requestId) return;
        loadedRef.current = true;
        setData(next);
        setState(isEmpty(next) ? "empty" : "ready");
      },
      (error: unknown) => {
        if (!active || requestIdRef.current !== requestId) return;
        setState(error instanceof ApiError && error.status === 403 ? "denied" : "error");
        setError(error);
      },
    );
    return () => {
      active = false;
    };
  }, [attempt, enabled, refreshKey]);

  return { data, state, retry, mutate, error };
}
