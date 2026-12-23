import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { ConversationHistory } from "@/components/conversation-history";
import { ConversationProvider } from "@/components/conversation-provider";
import { CHAT_STORAGE_KEY, parseConversations } from "@/lib/conversations";
import { answer } from "./fixtures";

function mount() {
  return render(
    <ConversationProvider>
      <ConversationHistory onSelect={() => {}} />
    </ConversationProvider>,
  );
}
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem(
    CHAT_STORAGE_KEY,
    JSON.stringify({
      version: 1,
      activeId: "first",
      conversations: [
        {
          id: "first",
          createdAt: 1,
          updatedAt: 2,
          draft: "",
          exchanges: [
            {
              id: "one",
              question: "Kế hoạch học tập",
              answer: { ...answer, answer: "Đọc tài liệu TypeScript" },
            },
          ],
        },
        {
          id: "second",
          createdAt: 3,
          updatedAt: 3,
          draft: "",
          exchanges: [{ id: "two", question: "Du lịch Đà Nẵng", answer }],
        },
      ],
    }),
  );
});

describe("sidebar search and rename", () => {
  it("pins to the top, restores on reload and unpins with the keyboard without switching chat", async () => {
    const user = userEvent.setup();
    const view = mount();
    const links = () =>
      screen.getAllByRole("link").map((link) => link.textContent);
    expect(links()).toEqual(["Du lịch Đà Nẵng", "Kế hoạch học tập"]);
    const pin = screen.getByRole("button", {
      name: "Ghim hội thoại: Kế hoạch học tập",
    });
    expect(pin).toHaveAttribute("aria-pressed", "false");
    await user.click(pin);
    expect(pin).toHaveAttribute("aria-pressed", "true");
    expect(links()).toEqual(["Kế hoạch học tập", "Du lịch Đà Nẵng"]);
    view.unmount();
    mount();
    const restored = screen.getByRole("button", {
      name: "Ghim hội thoại: Kế hoạch học tập",
    });
    expect(restored).toHaveAttribute("aria-pressed", "true");
    expect(links()).toEqual(["Kế hoạch học tập", "Du lịch Đà Nẵng"]);
    restored.focus();
    await user.keyboard(" ");
    expect(restored).toHaveAttribute("aria-pressed", "false");
    expect(restored).toHaveFocus();
    expect(links()).toEqual(["Du lịch Đà Nẵng", "Kế hoạch học tập"]);
    await user.click(
      screen.getByRole("button", { name: "Ghim hội thoại: Du lịch Đà Nẵng" }),
    );
    expect(
      parseConversations(localStorage.getItem(CHAT_STORAGE_KEY)!).activeId,
    ).toBe("first");
  });
  it("preserves the search filter when pinning and keeps unmatched pinned chats filtered out", async () => {
    const user = userEvent.setup();
    mount();
    await user.type(
      screen.getByRole("searchbox", { name: "Tìm kiếm hội thoại" }),
      "hoc tap",
    );
    await user.click(
      screen.getByRole("button", { name: "Ghim hội thoại: Kế hoạch học tập" }),
    );
    expect(screen.getAllByRole("link")).toHaveLength(1);
    await user.clear(
      screen.getByRole("searchbox", { name: "Tìm kiếm hội thoại" }),
    );
    await user.type(
      screen.getByRole("searchbox", { name: "Tìm kiếm hội thoại" }),
      "da nang",
    );
    expect(
      screen.queryByRole("link", { name: /Kế hoạch/ }),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Xóa tìm kiếm" }));
    expect(screen.getAllByRole("link")[0]).toHaveTextContent(
      "Kế hoạch học tập",
    );
  });
  it("filters locally, reports no results, and clears without changing the active chat", async () => {
    const user = userEvent.setup();
    mount();
    const search = screen.getByRole("searchbox", {
      name: "Tìm kiếm hội thoại",
    });
    await user.type(search, "  DOC TAI LIEU  ");
    expect(
      screen.getByRole("link", { name: "Mở hội thoại: Kế hoạch học tập" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Du lịch/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 / 2 hội thoại");
    await user.clear(search);
    await user.type(search, "không tìm thấy");
    expect(
      screen.getByText("Không tìm thấy hội thoại phù hợp."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Xóa tìm kiếm" }));
    expect(search).toHaveFocus();
    expect(screen.getAllByRole("link")).toHaveLength(2);
    expect(
      parseConversations(localStorage.getItem(CHAT_STORAGE_KEY)!).activeId,
    ).toBe("first");
  });
  it("validates on blur, cancels with Escape, and restores focus to the edit button", async () => {
    const user = userEvent.setup();
    mount();
    const button = screen.getByRole("button", {
      name: "Đổi tên hội thoại: Kế hoạch học tập",
    });
    await user.click(button);
    const input = screen.getByRole("textbox", { name: "Tên hội thoại" });
    expect(input).toHaveFocus();
    await user.clear(input);
    await user.tab();
    expect(screen.getByRole("alert")).toHaveTextContent("1 đến 80 ký tự");
    await user.click(screen.getByRole("button", { name: "Lưu tên hội thoại" }));
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: "x".repeat(81) } });
    await user.click(screen.getByRole("button", { name: "Lưu tên hội thoại" }));
    expect(input).toHaveAttribute("aria-invalid", "true");
    await user.click(input);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Đổi tên hội thoại: Kế hoạch học tập",
      }),
    ).toHaveFocus();
    expect(
      parseConversations(localStorage.getItem(CHAT_STORAGE_KEY)!)
        .conversations[0].title,
    ).toBeUndefined();
  });
  it("saves trimmed names with Enter, restores after remount, and renders names as text", async () => {
    const user = userEvent.setup();
    const view = mount();
    await user.click(
      screen.getByRole("button", {
        name: "Đổi tên hội thoại: Kế hoạch học tập",
      }),
    );
    const input = screen.getByRole("textbox", { name: "Tên hội thoại" });
    await user.clear(input);
    await user.type(input, "  <img src=x onerror=alert(1)>  {Enter}");
    const label = "Mở hội thoại: <img src=x onerror=alert(1)>";
    await waitFor(() =>
      expect(screen.getByRole("link", { name: label })).toBeInTheDocument(),
    );
    expect(view.container.querySelector("img")).toBeNull();
    view.unmount();
    mount();
    expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
    expect(screen.getAllByRole("link")).toHaveLength(2);
  });
  it("keeps the original name when cancelling with the cancel button", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(
      screen.getByRole("button", {
        name: "Đổi tên hội thoại: Kế hoạch học tập",
      }),
    );
    await user.clear(screen.getByRole("textbox", { name: "Tên hội thoại" }));
    await user.type(
      screen.getByRole("textbox", { name: "Tên hội thoại" }),
      "Không lưu",
    );
    await user.click(screen.getByRole("button", { name: "Hủy đổi tên" }));
    expect(
      screen.getByRole("link", { name: "Mở hội thoại: Kế hoạch học tập" }),
    ).toBeInTheDocument();
  });
});
