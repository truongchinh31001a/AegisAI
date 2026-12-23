import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Assistant } from "@/components/assistant";
import { ApiError, ask } from "@/lib/api";
import type { Readiness } from "@/lib/contracts";
import { answer } from "./fixtures";

const services = vi.hoisted(() => ({
  health: { status: "ok", service: "aegis-ai", version: "0.1.0" },
  readiness: { status: "ready", error_code: null } as Readiness | null,
  checking: false,
  checkedAt: new Date(),
  refresh: vi.fn(),
}));
vi.mock("@/components/service-provider", async (original) => ({
  ...(await original<typeof import("@/components/service-provider")>()),
  useServices: () => services,
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  ask: vi.fn(),
}));

beforeEach(() => {
  services.readiness = { status: "ready", error_code: null };
  vi.mocked(ask).mockReset();
  vi.mocked(ask).mockResolvedValue(answer);
});

describe("assistant interactions", () => {
  it("populates the composer from a suggestion without calling the model", async () => {
    const user = userEvent.setup();
    render(<Assistant />);
    await user.click(
      screen.getByRole("button", { name: /Giải thích một khái niệm/ }),
    );
    expect(
      (screen.getByRole("textbox") as HTMLTextAreaElement).value,
    ).toContain("RAG");
    expect(ask).not.toHaveBeenCalled();
  });
  it("keeps send disabled when the model is warming", () => {
    services.readiness = { status: "warming", error_code: null };
    render(<Assistant />);
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "hello" },
    });
    expect(screen.getByRole("button", { name: "Gửi câu hỏi" })).toBeDisabled();
  });
  it("renders safe plain text and real usage with unverified notice", async () => {
    vi.mocked(ask).mockResolvedValue({
      ...answer,
      answer: '<img src=x onerror="alert(1)">',
    });
    const user = userEvent.setup();
    const { container } = render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "Xin chào{Enter}");
    expect(
      await screen.findByText('<img src=x onerror="alert(1)">'),
    ).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("18 token")).toBeInTheDocument();
    expect(screen.getByText("Chưa xác minh")).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(1);
    expect(ask).toHaveBeenCalledWith("Xin chào", expect.any(AbortSignal));
  });
  it("never converts missing token measurements to zero", async () => {
    vi.mocked(ask).mockResolvedValue({
      ...answer,
      usage: { ...answer.usage, total_tokens: null },
    });
    const user = userEvent.setup();
    render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    expect(await screen.findByText("Token: chưa có số đo")).toBeInTheDocument();
  });
  it("shows classified failure and allows explicit retry", async () => {
    vi.mocked(ask)
      .mockRejectedValueOnce(new ApiError("TIMEOUT"))
      .mockResolvedValue(answer);
    const user = userEvent.setup();
    render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    expect(
      await screen.findByRole("button", { name: /Thử lại câu hỏi/ }),
    ).toBeEnabled();
    await user.click(screen.getByRole("button", { name: /Thử lại câu hỏi/ }));
    expect(await screen.findByText(answer.answer)).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(2);
  });
  it("does not submit with Shift+Enter", async () => {
    const user = userEvent.setup();
    render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "hello");
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(ask).not.toHaveBeenCalled();
  });
  it("blocks overlong questions", () => {
    render(<Assistant />);
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "x".repeat(4001) },
    });
    expect(screen.getByRole("button", { name: "Gửi câu hỏi" })).toBeDisabled();
    expect(
      screen.getByText("Câu hỏi vượt giới hạn 4.000 ký tự."),
    ).toBeInTheDocument();
  });
  it("aborts the browser wait and labels cancellation honestly", async () => {
    vi.mocked(ask).mockImplementation(
      (_question, signal) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener("abort", () =>
            reject(new DOMException("stopped", "AbortError")),
          );
        }),
    );
    const user = userEvent.setup();
    render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    await user.click(
      screen.getByRole("button", { name: "Dừng chờ câu trả lời" }),
    );
    expect(
      await screen.findByText("Đã dừng chờ câu trả lời trên trình duyệt."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Yêu cầu có thể vẫn đang được xử lý ở máy chủ."),
    ).toBeInTheDocument();
  });
  it("clears the current view and suppresses late results on new question", async () => {
    let resolve: (value: typeof answer) => void = () => {};
    vi.mocked(ask).mockImplementation(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    const user = userEvent.setup();
    render(<Assistant />);
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    act(() => {
      window.dispatchEvent(new Event("aegis:new-question"));
    });
    await act(async () => {
      resolve(answer);
    });
    expect(screen.queryByText(answer.answer)).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("");
  });
  it("copies output only on user action", async () => {
    const user = userEvent.setup();
    render(<Assistant />);
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    await user.click(await screen.findByRole("button", { name: "Sao chép" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(answer.answer));
    expect(
      screen.getByRole("button", { name: "Đã sao chép" }),
    ).toBeInTheDocument();
  });
});
