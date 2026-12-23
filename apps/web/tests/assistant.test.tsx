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
import { ConversationProvider } from "@/components/conversation-provider";
import { ConversationHistory } from "@/components/conversation-history";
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

function renderAssistant() {
  return render(
    <ConversationProvider>
      <Assistant />
    </ConversationProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  services.readiness = { status: "ready", error_code: null };
  vi.mocked(ask).mockReset();
  vi.mocked(ask).mockResolvedValue(answer);
});

describe("assistant interactions", () => {
  it("keeps generation and context intact through sidebar actions and a backup import", async () => {
    let resolve!: (value: typeof answer) => void;
    vi.mocked(ask).mockImplementationOnce(
      () =>
        new Promise((complete) => {
          resolve = complete;
        }),
    );
    const user = userEvent.setup();
    render(
      <ConversationProvider>
        <ConversationHistory onSelect={() => {}} />
        <Assistant />
      </ConversationProvider>,
    );
    await user.type(
      screen.getByRole("textbox", { name: "Câu hỏi của bạn" }),
      "Kế hoạch học tập{Enter}",
    );
    const signal = vi.mocked(ask).mock.calls[0][1];
    await user.click(
      screen.getByRole("button", {
        name: "Đổi tên hội thoại: Kế hoạch học tập",
      }),
    );
    const name = screen.getByRole("textbox", { name: "Tên hội thoại" });
    await user.clear(name);
    await user.type(name, "Dự án riêng{Enter}");
    await user.click(
      screen.getByRole("button", { name: "Ghim hội thoại: Dự án riêng" }),
    );
    expect(
      screen.getByRole("button", { name: "Ghim hội thoại: Dự án riêng" }),
    ).toHaveAttribute("aria-pressed", "true");
    const raw = JSON.stringify({
      version: 1,
      activeId: "restored",
      conversations: [
        {
          id: "restored",
          createdAt: 1,
          updatedAt: 1,
          title: "Bản khôi phục",
          pinned: true,
          draft: "Nháp cũ",
          exchanges: [
            { id: "external-turn", question: "Câu hỏi khác", answer },
          ],
        },
      ],
    });
    const selected = new File([raw], "backup.json", {
      type: "application/json",
    });
    Object.defineProperty(selected, "text", { value: async () => raw });
    fireEvent.change(screen.getByLabelText("Chọn file lịch sử JSON"), {
      target: { files: [selected] },
    });
    await user.click(
      await screen.findByRole("button", { name: "Nhập hội thoại" }),
    );
    expect(
      screen.getByRole("link", { name: "Mở hội thoại: Bản khôi phục" }),
    ).toBeInTheDocument();
    await user.type(
      screen.getByRole("searchbox", { name: "Tìm kiếm hội thoại" }),
      "Không khớp",
    );
    expect(signal.aborted).toBe(false);
    expect(ask).toHaveBeenCalledTimes(1);
    await act(async () => resolve(answer));
    expect(await screen.findByText(answer.answer)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Xóa tìm kiếm" }));
    await user.click(
      screen.getByRole("button", { name: "Ghim hội thoại: Dự án riêng" }),
    );
    await user.type(
      screen.getByRole("textbox", { name: "Câu hỏi của bạn" }),
      "Bước tiếp theo là gì?{Enter}",
    );
    await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
    expect(ask).toHaveBeenLastCalledWith(
      "Bước tiếp theo là gì?",
      expect.any(AbortSignal),
      [
        { role: "user", content: "Kế hoạch học tập" },
        { role: "assistant", content: answer.answer },
      ],
    );
    expect(signal.aborted).toBe(false);
  });
  it("restores history on remount and supplies only the active conversation context", async () => {
    const user = userEvent.setup();
    const first = renderAssistant();
    await user.type(screen.getByRole("textbox"), "Tên tôi là Lan{Enter}");
    await screen.findByText(answer.answer);
    first.unmount();
    const restored = renderAssistant();
    expect(await screen.findByText(answer.answer)).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(1);
    await user.type(screen.getByRole("textbox"), "Tên tôi là gì?{Enter}");
    await waitFor(() => expect(ask).toHaveBeenCalledTimes(2));
    expect(ask).toHaveBeenLastCalledWith(
      "Tên tôi là gì?",
      expect.any(AbortSignal),
      [
        { role: "user", content: "Tên tôi là Lan" },
        { role: "assistant", content: answer.answer },
      ],
    );
    await waitFor(() =>
      expect(screen.getAllByText(answer.answer)).toHaveLength(2),
    );
    act(() => window.dispatchEvent(new Event("aegis:new-question")));
    await user.type(screen.getByRole("textbox"), "Hội thoại khác{Enter}");
    await waitFor(() => expect(ask).toHaveBeenCalledTimes(3));
    expect(ask).toHaveBeenLastCalledWith(
      "Hội thoại khác",
      expect.any(AbortSignal),
    );
    restored.unmount();
  });
  it("cancels pending work on deletion and ignores a late answer", async () => {
    let resolve!: (value: typeof answer) => void;
    vi.mocked(ask).mockImplementation(
      () =>
        new Promise((complete) => {
          resolve = complete;
        }),
    );
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(
      <ConversationProvider>
        <ConversationHistory onSelect={() => {}} />
        <Assistant />
      </ConversationProvider>,
    );
    await user.type(
      screen.getByRole("textbox"),
      "Đừng đưa vào hội thoại khác{Enter}",
    );
    const signal = vi.mocked(ask).mock.calls[0][1];
    await user.click(screen.getByRole("button", { name: /Xóa hội thoại:/ }));
    expect(signal.aborted).toBe(true);
    await act(async () => resolve(answer));
    expect(screen.queryByText(answer.answer)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Mở hội thoại:/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("");
  });
  it("populates the composer from a suggestion without calling the model", async () => {
    const user = userEvent.setup();
    renderAssistant();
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
    renderAssistant();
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
    const { container } = renderAssistant();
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
    renderAssistant();
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    expect(await screen.findByText("Token: chưa có số đo")).toBeInTheDocument();
  });
  it("shows classified failure and allows explicit retry", async () => {
    vi.mocked(ask)
      .mockRejectedValueOnce(new ApiError("TIMEOUT"))
      .mockResolvedValue(answer);
    const user = userEvent.setup();
    renderAssistant();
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
    renderAssistant();
    await user.type(screen.getByRole("textbox"), "hello");
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(ask).not.toHaveBeenCalled();
  });
  it("restores a failed question and lets the user edit without resubmitting", async () => {
    vi.mocked(ask).mockRejectedValue(new ApiError("PROVIDER_UNAVAILABLE"));
    const user = userEvent.setup();
    renderAssistant();
    await user.type(screen.getByRole("textbox"), "Câu hỏi cần giữ lại{Enter}");
    await screen.findByRole("button", { name: "Chỉnh sửa câu hỏi" });
    expect(screen.getByRole("textbox")).toHaveValue("Câu hỏi cần giữ lại");
    await user.clear(screen.getByRole("textbox"));
    await user.click(screen.getByRole("button", { name: "Chỉnh sửa câu hỏi" }));
    expect(screen.getByRole("textbox")).toHaveValue("Câu hỏi cần giữ lại");
    expect(screen.getByRole("textbox")).toHaveFocus();
    expect(ask).toHaveBeenCalledTimes(1);
  });
  it("keeps a newer draft when an older request fails", async () => {
    let reject: (error: Error) => void = () => {};
    vi.mocked(ask).mockImplementation(
      () =>
        new Promise((_resolve, fail) => {
          reject = fail;
        }),
    );
    const user = userEvent.setup();
    renderAssistant();
    await user.type(screen.getByRole("textbox"), "Câu hỏi trước{Enter}");
    await user.type(screen.getByRole("textbox"), "Bản nháp tiếp theo");
    await act(async () => {
      reject(new ApiError("TIMEOUT"));
    });
    expect(screen.getByRole("textbox")).toHaveValue("Bản nháp tiếp theo");
    expect(ask).toHaveBeenCalledTimes(1);
  });
  it("blocks overlong questions", () => {
    renderAssistant();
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
    renderAssistant();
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
    renderAssistant();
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
    renderAssistant();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    await user.type(screen.getByRole("textbox"), "hello{Enter}");
    await user.click(await screen.findByRole("button", { name: "Sao chép" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(answer.answer));
    expect(
      screen.getByRole("button", { name: "Đã sao chép" }),
    ).toBeInTheDocument();
  });
});
