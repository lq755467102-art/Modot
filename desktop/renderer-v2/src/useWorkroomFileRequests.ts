// 接收原会话的工作间打开请求，核对异步领取后会话和有效期是否仍匹配。
import { useEffect, useRef, type RefObject } from "react";
import { api } from "./client";
import { parentEvent } from "./conversationProjection";
import type { EventRow } from "./generated";
import type { WorkroomFileTarget } from "./WorkroomChangeLink";

export function useWorkroomFileRequests(
  selected: string,
  selectionRef: RefObject<string>,
  conversationVisible: boolean,
  events: EventRow[] | undefined,
  onOpen: (target: WorkroomFileTarget) => void,
) {
  const canOpenWorkroom = useRef(conversationVisible);
  canOpenWorkroom.current = conversationVisible;
  const lastFileRequest = useRef("");
  const workroomOpen = events?.filter(event =>
    event.act === "workroom_open_requested" && parentEvent(event)).at(-1)?.workroomOpen as
    { id: string; expiresAt: number } | undefined;
  const openRequestId = workroomOpen?.id;
  const openRequestExpiry = workroomOpen?.expiresAt;

  useEffect(() => {
    if (!selected || !conversationVisible || !openRequestId || !openRequestExpiry ||
        Date.now() >= openRequestExpiry * 1000 || lastFileRequest.current === openRequestId) return;
    lastFileRequest.current = openRequestId;
    const route = "/api/v2/workroom/file-open-response";
    const request = { conversationId: selected, id: openRequestId };
    void api<WorkroomFileTarget>(route, { ...request, state: "claimed" }).then(target => {
      if (selectionRef.current === selected && canOpenWorkroom.current &&
          target.conversationId === selected && Date.now() < openRequestExpiry * 1000) {
        onOpen({ ...target, agentRequestId: openRequestId });
      } else {
        return api(route, { ...request, state: "failed" });
      }
    }).catch(() => { /* 迟到或撤销的请求不会打开工作间。 */ });
  }, [selected, selectionRef, conversationVisible, openRequestId, openRequestExpiry, onOpen]);

  return (file: WorkroomFileTarget) => {
    if (file.conversationId === selectionRef.current) onOpen(file);
  };
}
