"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import { getHealth, getReadiness } from "@/lib/api";
import type { Health, Readiness } from "@/lib/contracts";

type Services = {
  health: Health | null;
  readiness: Readiness | null;
  checking: boolean;
  checkedAt: Date | null;
  nextRetryAt: number | null;
  refresh: () => void;
};

const ServiceContext = createContext<Services | null>(null);

export function ServiceProvider({ children }: { children: React.ReactNode }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [checking, setChecking] = useState(true);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);
  const [nextRetryAt, setNextRetryAt] = useState<number | null>(null);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      setChecking(true);
      const signal = AbortSignal.any([
        controller.signal,
        AbortSignal.timeout(10_000),
      ]);
      const [live, ready] = await Promise.allSettled([
        getHealth(signal),
        getReadiness(signal).then((value) => ({
          value,
          // Anchor at receipt, not after a possibly slower health request.
          nextRetryAt:
            value.recovery?.next_retry_in_seconds == null
              ? null
              : performance.now() + value.recovery.next_retry_in_seconds * 1000,
        })),
      ]);
      if (controller.signal.aborted) return;
      setHealth(live.status === "fulfilled" ? live.value : null);
      setReadiness(ready.status === "fulfilled" ? ready.value.value : null);
      setNextRetryAt(
        ready.status === "fulfilled" ? ready.value.nextRetryAt : null,
      );
      setChecking(false);
      setCheckedAt(new Date());
      const recovering =
        ready.status === "fulfilled" &&
        ["warming", "not_started", "failed"].includes(ready.value.value.status);
      timer = setTimeout(check, recovering ? 3000 : 15_000);
    }
    void check();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [revision]);

  return (
    <ServiceContext
      value={{ health, readiness, checking, checkedAt, nextRetryAt, refresh }}
    >
      {children}
    </ServiceContext>
  );
}

export function useServices() {
  const context = useContext(ServiceContext);
  if (!context) throw new Error("ServiceProvider is required");
  return context;
}

export function readinessLabel(readiness: Readiness | null, initial: boolean) {
  if (initial) return "Đang kiểm tra";
  if (
    readiness?.recovery &&
    (readiness.status === "failed" ||
      (readiness.status === "warming" && readiness.recovery.retry_in_progress))
  ) {
    return "Đang tự phục hồi";
  }
  switch (readiness?.status) {
    case "ready":
      return "Mô hình sẵn sàng";
    case "warming":
      return "Đang khởi động mô hình";
    case "not_started":
      return "Mô hình chưa khởi động";
    case "unsupported_provider":
      return "Cần cấu hình Ollama";
    case "failed":
      return "Mô hình chưa sẵn sàng";
    default:
      return "Chưa kết nối API";
  }
}
