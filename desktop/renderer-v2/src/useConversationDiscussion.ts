// 按来源会话保存讨论草稿，创建回执只结算提交时的草稿。
import { useEffect, useState, type RefObject } from "react";
import { api, loadJSON, saveJSON } from "./client";
import type { DiscussionDraft } from "./DiscussionContext";
import type { Conversation } from "./generated";

const draftKey = "discussion-drafts";

export function useConversationDiscussion(
  selected: string,
  thread: Conversation | undefined,
  selectionRef: RefObject<string>,
  select: (id: string) => void,
  openConversationDetails: () => void,
  refreshConversations: () => Promise<unknown>,
) {
  const [drafts, setDrafts] = useState<Record<string, DiscussionDraft>>(() => loadJSON(draftKey, {}));
  const [owners, setOwners] = useState<Record<string, { draft: DiscussionDraft; busy: boolean; error?: string }>>({});
  const draft = drafts[selected];
  useEffect(() => { saveJSON(draftKey, drafts); }, [drafts]);

  function updateDiscussion(value: DiscussionDraft) {
    setDrafts(old => ({ ...old, [value.sourceId]: value }));
  }

  function closeDiscussion() {
    setDrafts(old => {
      const next = { ...old };
      delete next[selected];
      return next;
    });
  }

  function openDiscussion(text: string) {
    if (!selected) return;
    openConversationDetails();
    updateDiscussion({
      sourceId: selected,
      projectId: thread?.projectId ?? null,
      title: "讨论：" + (thread?.title || "当前事项").slice(0, 50),
      background: text.slice(0, 10000),
      excerpted: text.length > 10000,
      associateProject: false,
    });
  }

  async function createDiscussion() {
    const value = draft;
    if (!value || owners[value.sourceId]?.busy) return;
    const owner = value.sourceId;
    let failure = "";
    setOwners(old => ({ ...old, [owner]: { draft: value, busy: true } }));
    try {
      if (value.associateProject && value.projectId === undefined)
        throw Error("旧草稿缺少项目关联快照，请重新打开背景后核对。");
      const child = await api<Conversation>("/api/v2/conversations/threads/" + owner + "/discussions", {
        title: value.title,
        background: value.background,
        associateProject: value.associateProject,
        expectedProjectId: value.projectId,
      });
      setDrafts(old => {
        if (old[owner] !== value) return old;
        const next = { ...old };
        delete next[owner];
        return next;
      });
      await refreshConversations();
      if (selectionRef.current === owner) select(child.id);
    } catch (error) {
      failure = error instanceof Error ? error.message : String(error);
    } finally {
      setOwners(old => {
        const next = { ...old };
        if (failure) next[owner] = { draft: value, busy: false, error: failure };
        else delete next[owner];
        return next;
      });
    }
  }

  return {
    openDiscussion, closeDiscussion,
    discussion: draft && {
      value: draft,
      busy: !!owners[selected]?.busy,
      error: owners[selected]?.draft === draft ? owners[selected]?.error : undefined,
      onChange: updateDiscussion,
      onCreate: createDiscussion,
    },
  };
}
