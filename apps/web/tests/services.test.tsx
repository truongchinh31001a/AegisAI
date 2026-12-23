import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ServiceProvider, useServices } from "@/components/service-provider";
import { RecoveryStatus } from "@/components/recovery-status";
import { getHealth, getReadiness } from "@/lib/api";

vi.mock("@/lib/api", () => ({ getHealth: vi.fn(), getReadiness: vi.fn() }));

function Probe() {
  const { health, readiness, checking, refresh } = useServices();
  return (
    <>
      <span>{health?.service ?? "offline"}</span>
      <span>{readiness?.status ?? "unavailable"}</span>
      <button disabled={checking} onClick={refresh}>
        Refresh
      </button>
    </>
  );
}

beforeEach(() => {
  vi.mocked(getHealth).mockResolvedValue({
    status: "ok",
    service: "aegis-ai",
    version: "0.1.0",
  });
  vi.mocked(getReadiness).mockResolvedValue({
    status: "ready",
    error_code: null,
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe("service status lifecycle", () => {
  it("loads health and model readiness independently", async () => {
    vi.mocked(getReadiness).mockResolvedValue({
      status: "warming",
      error_code: null,
    });
    render(
      <ServiceProvider>
        <Probe />
      </ServiceProvider>,
    );
    expect(await screen.findByText("aegis-ai")).toBeInTheDocument();
    expect(screen.getByText("warming")).toBeInTheDocument();
  });
  it("keeps the API alive label when only readiness fails", async () => {
    vi.mocked(getReadiness).mockRejectedValue(new Error("not connected"));
    render(
      <ServiceProvider>
        <Probe />
      </ServiceProvider>,
    );
    expect(await screen.findByText("aegis-ai")).toBeInTheDocument();
    expect(screen.getByText("unavailable")).toBeInTheDocument();
  });
  it("clears stale ready state after a failed refresh", async () => {
    render(
      <ServiceProvider>
        <Probe />
      </ServiceProvider>,
    );
    expect(await screen.findByText("ready")).toBeInTheDocument();
    vi.mocked(getHealth).mockRejectedValue(new Error("offline"));
    vi.mocked(getReadiness).mockRejectedValue(new Error("offline"));
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("offline")).toBeInTheDocument();
    expect(screen.getByText("unavailable")).toBeInTheDocument();
  });
  it.each(["warming", "failed"] as const)(
    "polls %s and resumes automatically without refresh or page reload",
    async (status) => {
      vi.useFakeTimers();
      vi.mocked(getReadiness).mockResolvedValueOnce({
        status,
        error_code: null,
      });
      const view = render(
        <ServiceProvider>
          <Probe />
        </ServiceProvider>,
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText(status)).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(screen.getByText("ready")).toBeInTheDocument();
      expect(getReadiness).toHaveBeenCalledTimes(2);
      view.unmount();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(getReadiness).toHaveBeenCalledTimes(2);
    },
  );
  it("aborts pending status requests on unmount", async () => {
    let requestSignal: AbortSignal | undefined;
    vi.mocked(getReadiness).mockImplementation((signal) => {
      requestSignal = signal;
      return new Promise(() => {});
    });
    const view = render(
      <ServiceProvider>
        <Probe />
      </ServiceProvider>,
    );
    await waitFor(() => expect(requestSignal).toBeDefined());
    view.unmount();
    expect(requestSignal?.aborted).toBe(true);
  });
  it("ages the retry countdown while a slower health request is pending", async () => {
    vi.useFakeTimers();
    vi.mocked(getHealth).mockImplementation(
      () =>
        new Promise((resolve) => {
          setTimeout(
            () =>
              resolve({ status: "ok", service: "aegis-ai", version: "0.1.0" }),
            4000,
          );
        }),
    );
    vi.mocked(getReadiness).mockResolvedValue({
      status: "failed",
      error_code: "PROVIDER_UNAVAILABLE",
      recovery: {
        retry_count: 2,
        retry_in_progress: false,
        next_retry_in_seconds: 5,
      },
    });
    let now = 0;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const view = render(
      <ServiceProvider>
        <RecoveryStatus />
      </ServiceProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    now = 4000;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    expect(screen.getByText("Thử tiếp sau 1 giây")).toBeInTheDocument();
    view.unmount();
    vi.restoreAllMocks();
  });
});
