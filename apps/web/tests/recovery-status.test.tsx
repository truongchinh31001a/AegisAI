import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecoveryStatus } from "@/components/recovery-status";
import { readinessLabel } from "@/components/service-provider";
import type { Readiness } from "@/lib/contracts";

const service = vi.hoisted(() => ({
  readiness: null as Readiness | null,
  nextRetryAt: null as number | null,
}));
vi.mock("@/components/service-provider", async (original) => ({
  ...(await original<typeof import("@/components/service-provider")>()),
  useServices: () => service,
}));

let now = 1000;
beforeEach(() => {
  vi.useFakeTimers();
  now = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  service.readiness = {
    status: "failed",
    error_code: "PROVIDER_UNAVAILABLE",
    recovery: {
      retry_count: 2,
      retry_in_progress: false,
      next_retry_in_seconds: 5,
    },
  };
  service.nextRetryAt = 6000;
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("recovery status", () => {
  it("counts down locally and waits for telemetry at zero without dispatching requests", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const view = render(<RecoveryStatus />);
    expect(readinessLabel(service.readiness, false)).toBe("Đang tự phục hồi");
    expect(screen.getByText("Số lần thử lại: 2")).toBeInTheDocument();
    expect(screen.getByText("Thử tiếp sau 5 giây")).toBeInTheDocument();
    now = 3000;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getByText("Thử tiếp sau 3 giây")).toBeInTheDocument();
    now = 12000;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(
      screen.getByText("Đang chờ cập nhật lượt thử tiếp…"),
    ).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
  it("resynchronizes when the server schedules the next attempt", () => {
    const view = render(<RecoveryStatus />);
    now = 3000;
    service.nextRetryAt = 13000;
    service.readiness!.recovery!.retry_count = 3;
    view.rerender(<RecoveryStatus />);
    expect(screen.getByText("Số lần thử lại: 3")).toBeInTheDocument();
    expect(screen.getByText("Thử tiếp sau 10 giây")).toBeInTheDocument();
  });
  it("shows in-progress warmup without inventing a deadline", () => {
    service.readiness = {
      status: "warming",
      error_code: null,
      recovery: {
        retry_count: 3,
        retry_in_progress: true,
        next_retry_in_seconds: null,
      },
    };
    service.nextRetryAt = null;
    render(<RecoveryStatus />);
    expect(screen.getByText("Đang warm-up lại…")).toBeInTheDocument();
    expect(screen.queryByText(/Thử tiếp sau/)).not.toBeInTheDocument();
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each(["ready", "not_started", "unsupported_provider", "warming"] as const)(
    "does not show recovery for %s with no recovery attempt",
    (status) => {
      service.readiness = {
        status,
        error_code: null,
        recovery: {
          retry_count: 0,
          retry_in_progress: false,
          next_retry_in_seconds: null,
        },
      };
      const { container } = render(<RecoveryStatus />);
      expect(container).toBeEmptyDOMElement();
    },
  );
  it("removes stale counters and timers when status is lost", () => {
    const view = render(<RecoveryStatus />);
    service.readiness = null;
    service.nextRetryAt = null;
    view.rerender(<RecoveryStatus />);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(vi.getTimerCount()).toBe(0);
    expect(readinessLabel(null, false)).toBe("Chưa kết nối API");
  });
  it("does not invent counts for an older backend without telemetry", () => {
    service.readiness = {
      status: "failed",
      error_code: "PROVIDER_UNAVAILABLE",
    };
    const { container } = render(<RecoveryStatus />);
    expect(container).toBeEmptyDOMElement();
    expect(readinessLabel(service.readiness, false)).toBe(
      "Mô hình chưa sẵn sàng",
    );
  });
});
