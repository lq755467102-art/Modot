// 现有会话和建档页共用草稿与在途提问，异步回执按原所有者和消息 ID 写回。
import { useCallback, useEffect, useRef, useState } from "react";
import { loadJSON, saveJSON } from "./client";
import type { PendingUserMessage } from "./ConversationTimeline";
import { appendDraftText } from "./ToolHandoff";

const draftKey = "conversation-drafts";

export function useComposerDrafts(inputOwner: string) {
  const [drafts, updateDrafts] = useState<Record<string, string>>(() => loadJSON(draftKey, {}));
  const draftStore = useRef(drafts);
  const [busyOwners, setBusyOwners] = useState<Record<string, boolean>>({});
  const busyKeys = useRef(new Set<string>());
  const [pendingMessages, setPendingMessages] = useState<Record<string, PendingUserMessage>>({});
  useEffect(() => { saveJSON(draftKey, drafts); }, [drafts]);

  function setDrafts(update: (old: Record<string, string>) => Record<string, string>) {
    const next = update(draftStore.current);
    draftStore.current = next;
    updateDrafts(next);
  }

  function readDraft(owner: string) {
    return draftStore.current[owner] || "";
  }

  function persistDrafts() {
    saveJSON(draftKey, draftStore.current);
  }

  function appendSavedDraft(owner: string, text: string) {
    const next = { ...draftStore.current, [owner]: appendDraftText(draftStore.current[owner], text) };
    if (!saveJSON(draftKey, next, true)) throw Error("草稿未能保存，请检查本机存储后重试。");
    setDrafts(() => next);
  }

  function isSubmitting(owner: string) {
    return busyKeys.current.has(owner);
  }

  function setBusy(value: boolean, owner = inputOwner) {
    if (value) busyKeys.current.add(owner);
    else busyKeys.current.delete(owner);
    setBusyOwners(old => old[owner] === value ? old : { ...old, [owner]: value });
  }

  function presentMessage(owner: string, text: string, attachments?: PendingUserMessage["attachments"]) {
    const message = { id: crypto.randomUUID(), text: text.trim(), submittedAt: Date.now(), attachments };
    setPendingMessages(previous => ({ ...previous, [owner]: message }));
    return message;
  }

  const settleMessage = useCallback((owner: string, id: string, runId?: string) => {
    setPendingMessages(previous => {
      if (previous[owner]?.id !== id) return previous;
      const next = { ...previous };
      if (runId) next[owner] = { ...previous[owner], runId };
      else delete next[owner];
      return next;
    });
  }, []);

  function movePendingMessage(owner: string, destination: string, id: string) {
    setPendingMessages(previous => {
      if (previous[owner]?.id !== id) return previous;
      const next = { ...previous, [destination]: previous[owner] };
      delete next[owner];
      return next;
    });
  }

  return {
    drafts, draft: drafts[inputOwner] || "", setDrafts, readDraft, persistDrafts, appendSavedDraft,
    busy: !!busyOwners[inputOwner], isSubmitting, setBusy,
    pendingMessage: pendingMessages[inputOwner], presentMessage, settleMessage, movePendingMessage,
  };
}
