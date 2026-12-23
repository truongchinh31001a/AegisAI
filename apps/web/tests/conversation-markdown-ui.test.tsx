import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { ConversationMarkdownExport } from "@/components/conversation-markdown-export";
import { ConversationProvider } from "@/components/conversation-provider";
import { CHAT_STORAGE_KEY } from "@/lib/conversations";
import { answer } from "./fixtures";

const data = {
  version: 1,
  activeId: "first",
  conversations: [
    {
      id: "first",
      createdAt: 0,
      updatedAt: 1,
      draft: "Unsent",
      exchanges: [{ id: "q", question: "Export me", answer }],
    },
    {
      id: "second",
      createdAt: 0,
      updatedAt: 1,
      title: "Other",
      draft: "",
      exchanges: [{ id: "other", question: "Do not export me", answer }],
    },
  ],
};
const mount = () =>
  render(
    <ConversationProvider>
      <ConversationMarkdownExport />
    </ConversationProvider>,
  );
beforeEach(() => localStorage.clear());
afterEach(() => vi.useRealTimers());

describe("Markdown download control", () => {
  it("disables export for a conversation with no sent turns", () => {
    mount();
    expect(
      screen.getByRole("button", { name: "Xuất hội thoại Markdown" }),
    ).toBeDisabled();
  });
  it("downloads only the active transcript and cleans up the link and object URL", () => {
    vi.useFakeTimers();
    const create = vi
      .fn<(content: Blob) => string>()
      .mockReturnValue("blob:markdown");
    const revoke = vi.fn();
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL = create;
        static revokeObjectURL = revoke;
      },
    );
    let filename = "";
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      filename = this.download;
    });
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(data));
    const before = localStorage.getItem(CHAT_STORAGE_KEY);
    mount();
    fireEvent.click(
      screen.getByRole("button", { name: "Xuất hội thoại Markdown" }),
    );
    expect(create.mock.calls[0][0]).toBeInstanceOf(Blob);
    expect((create.mock.calls[0][0] as Blob).type).toBe(
      "text/markdown;charset=utf-8",
    );
    expect(filename).toMatch(/^aegis-export-me-.*\.md$/);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Đã tạo file Markdown",
    );
    expect(document.querySelector("a[download]")).toBeNull();
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(before);
    act(() => vi.runAllTimers());
    expect(revoke).toHaveBeenCalledWith("blob:markdown");
  });
  it("reports download failures without changing the conversation", () => {
    vi.stubGlobal(
      "URL",
      class extends URL {
        static createObjectURL(): string {
          throw new Error("PRIVATE_CANARY");
        }
      },
    );
    localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(data));
    const before = localStorage.getItem(CHAT_STORAGE_KEY);
    mount();
    fireEvent.click(
      screen.getByRole("button", { name: "Xuất hội thoại Markdown" }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Không xuất được Markdown",
    );
    expect(screen.getByRole("alert")).not.toHaveTextContent("PRIVATE_CANARY");
    expect(localStorage.getItem(CHAT_STORAGE_KEY)).toBe(before);
  });
});
