"use client";

import {
  createContext,
  useContext,
  useState,
  useSyncExternalStore,
} from "react";
import {
  createConversationStore,
  type ConversationStore,
} from "@/lib/conversation-store";

const ConversationContext = createContext<ConversationStore | null>(null);

export function ConversationProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const [store] = useState(() => createConversationStore());
  return <ConversationContext value={store}>{children}</ConversationContext>;
}

export function useConversations() {
  const store = useContext(ConversationContext);
  if (!store) throw new Error("ConversationProvider is required");
  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot,
  );
  return {
    state,
    store,
    active:
      state.conversations.find((chat) => chat.id === state.activeId) ?? null,
  };
}
