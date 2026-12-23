import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConversationBackup } from "@/components/conversation-backup";
import { ConversationProvider } from "@/components/conversation-provider";
import { MAX_BACKUP_BYTES } from "@/lib/conversation-backup";
import { CHAT_STORAGE_KEY } from "@/lib/conversations";
import { answer } from "./fixtures";

const data = {
  version: 1,
  activeId: "backup",
  conversations: [
    {
      id: "backup",
      createdAt: 1,
      updatedAt: 2,
      title: "Khôi phục",
      pinned: true,
      draft: "Nháp",
      exchanges: [{ id: "turn", question: "Xin chào", answer }],
    },
  ],
};
function mount() {
  render(
    <ConversationProvider>
      <ConversationBackup />
    </ConversationProvider>,
  );
}
function file(raw = JSON.stringify(data), name = "history.json") {
  const selected = new File([raw], name, { type: "application/json" });
  const text = vi.fn().mockResolvedValue(raw);
  Object.defineProperty(selected, "text", { value: text });
  return { selected, text };
}
function choose(selected: File) {
  fireEvent.change(screen.getByLabelText("Chọn file lịch sử JSON"), {
    target: { files: [selected] },
  });
}
beforeEach(() => localStorage.clear());
afterEach(() => vi.useRealTimers());

describe("backup controls", () => {
  it("previews before importing, can cancel, and accepts the same file again", async () => {
    const user = userEvent.setup();
    mount();
    const { selected } = file();
    choose(selected);
    await screen.findByText("1 hội thoại trong file.");
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Hủy nhập" }));
    expect(
      screen.getByRole("button", { name: "Nhập lịch sử JSON" }),
    ).toHaveFocus();
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBeNull();
    choose(selected);
    await screen.findByText("1 hội thoại trong file.");
    await user.click(screen.getByRole("button", { name: "Nhập hội thoại" }));
    expect(screen.getByRole("status")).toHaveTextContent("Đã thêm 1 hội thoại");
    expect(
      JSON.parse(localStorage.getItem(CHAT_STORAGE_KEY)!).conversations[0]
        .title,
    ).toBe("Khôi phục");
  });
  it("rejects an oversized file before reading it", async () => {
    mount();
    const { selected, text } = file();
    Object.defineProperty(selected, "size", { value: MAX_BACKUP_BYTES + 1 });
    choose(selected);
    expect(await screen.findByRole("alert")).toHaveTextContent("File quá lớn");
    expect(text).not.toHaveBeenCalled();
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBeNull();
  });
  it.each(["{PRIVATE_CANARY", JSON.stringify({ version: 2 })])(
    "does not mutate history or echo bad file contents",
    async (raw) => {
      mount();
      choose(file(raw).selected);
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "không đúng định dạng",
      );
      expect(screen.getByRole("alert")).not.toHaveTextContent("PRIVATE_CANARY");
      expect(
        screen.queryByRole("button", { name: "Nhập hội thoại" }),
      ).not.toBeInTheDocument();
      expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBeNull();
    },
  );
  it("reports read failures without importing anything", async () => {
    mount();
    const { selected, text } = file();
    text.mockRejectedValue(new Error("PRIVATE_CANARY"));
    choose(selected);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Không đọc được file",
    );
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBeNull();
  });
  it("downloads validated JSON and releases its object URL", async () => {
    vi.useFakeTimers();
    const create = vi.fn(() => "blob:backup");
    const revoke = vi.fn();
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL = create;
        static revokeObjectURL = revoke;
      },
    );
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(data));
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Xuất lịch sử JSON" }));
    expect(create).toHaveBeenCalledWith(expect.any(Blob));
    expect(click).toHaveBeenCalledOnce();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Đã tạo file sao lưu JSON",
    );
    expect(document.querySelector("a[download]")).toBeNull();
    vi.runAllTimers();
    expect(revoke).toHaveBeenCalledWith("blob:backup");
  });
  it("reports download failures without changing history", async () => {
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL(): string {
          throw new Error("blocked");
        }
      },
    );
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(data));
    const before = localStorage.getItem(CHAT_STORAGE_KEY);
    mount();
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Xuất lịch sử JSON" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Không xuất được file JSON",
    );
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(before);
  });
});
