// 按会话保存准备发送的附件，导入和移除的回执只更新发起会话。
import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, loadJSON, saveJSON } from "./client";
import { attachmentImageKey } from "./ComposerInputs";
import type { Attachment } from "./generated";

const selectionKey = "composer-attachments-v1";

export function useConversationAttachments(
  selected: string,
  busy: boolean,
  otherScopeBusy: boolean,
  isSubmitting: (owner: string) => boolean,
  refreshScope: () => Promise<unknown>,
  fail: (error: unknown, owner?: string) => void,
) {
  const queryClient = useQueryClient();
  const [attachmentsOpen, setAttachmentsOpen] = useState(false);
  const [attachmentDrafts, setAttachmentDrafts] = useState(() =>
    loadJSON<Record<string, { id: string; imported: boolean }[]>>(selectionKey, {}));
  const [removingAttachments, setRemovingAttachments] = useState<Record<string, boolean>>({});
  const [attachmentOwners, setAttachmentOwners] = useState<Record<string, boolean>>({});
  const [incomingFiles, setIncomingFiles] = useState<{ owner: string; files: File[]; id: string }>();
  const attachmentBusy = !!attachmentOwners[selected] || !!removingAttachments[selected];
  const scopeBusy = otherScopeBusy || attachmentBusy;
  const selectedAttachmentIds = attachmentDrafts[selected]?.map(item => item.id) ?? [];
  const pendingCancellation = selected ? loadJSON<string>("attachment-cancel-" + selected, "") : "";
  const attachments = useQuery<{ attachments: Attachment[] }>({
    queryKey: ["attachments", selected],
    queryFn: () => api(`/api/v2/conversations/threads/${selected}/attachments`),
    enabled: !!selected,
    refetchInterval: 3000,
  });

  useEffect(() => { saveJSON(selectionKey, attachmentDrafts); }, [attachmentDrafts]);
  useEffect(() => {
    setAttachmentsOpen(!!(selected && loadJSON<string>("attachment-cancel-" + selected, "")));
  }, [selected]);

  const consumeIncomingFiles = useCallback((id: string) => {
    setIncomingFiles(batch => batch?.id === id ? undefined : batch);
  }, []);

  function setAttachmentBusy(value: boolean, owner = selected) {
    setAttachmentOwners(old => old[owner] === value ? old : { ...old, [owner]: value });
  }

  function importFiles(files: File[]) {
    if (!files.length) return;
    if (busy || scopeBusy) {
      fail(Error("当前仍在导入或核对资料，本次文件未导入；请等待输入区加号可用后再添加。"));
      return;
    }
    if (selected && !isSubmitting(selected)) {
      setIncomingFiles({ owner: selected, files, id: crypto.randomUUID() });
    }
  }

  function addAttachmentSelection(owner: string, id: string, imported: boolean) {
    setAttachmentDrafts(old => old[owner]?.some(item => item.id === id) ? old :
      { ...old, [owner]: [...old[owner] ?? [], { id, imported }] });
  }

  function discardAttachmentSelection(owner: string, ids: readonly string[]) {
    setAttachmentDrafts(old => {
      const remaining = old[owner]?.filter(item => !ids.includes(item.id));
      if (!remaining || remaining.length === old[owner].length) return old;
      const next = { ...old };
      if (remaining.length) next[owner] = remaining;
      else delete next[owner];
      return next;
    });
  }

  function attachmentRemoved(owner: string, id: string) {
    discardAttachmentSelection(owner, [id]);
    void queryClient.invalidateQueries({ queryKey: attachmentImageKey(owner) });
  }

  async function removeComposerAttachment(id: string) {
    const owner = selected;
    if (!owner || busy || scopeBusy) return;
    // 取消复用的附件时，原消息仍可查看该附件。
    if (!attachmentDrafts[owner]?.find(item => item.id === id)?.imported) {
      discardAttachmentSelection(owner, [id]);
      return;
    }
    setRemovingAttachments(old => ({ ...old, [owner]: true }));
    try {
      await api("/api/v2/conversations/threads/" + encodeURIComponent(owner) + "/attachments", { remove: id });
      attachmentRemoved(owner, id);
      await Promise.all([attachments.refetch(), refreshScope()]);
    } catch (error) {
      fail(error, owner);
    } finally {
      setRemovingAttachments(old => ({ ...old, [owner]: false }));
    }
  }

  return {
    attachments, attachmentsOpen, setAttachmentsOpen, scopeBusy, selectedAttachmentIds, pendingCancellation,
    setAttachmentBusy, incomingFiles, consumeIncomingFiles, importFiles, addAttachmentSelection,
    discardAttachmentSelection, attachmentRemoved, removeComposerAttachment,
  };
}
