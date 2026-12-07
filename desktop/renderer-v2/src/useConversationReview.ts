// 按会话保存变更审查位置，证据查看器单独保留原动作的归属。
import { useEffect, useRef, useState } from "react";
import type { EvidenceGap } from "./checkEvidence";
import type { ReviewBookmark } from "./CodeReviewDrawer";
import type { ReviewLocation } from "./InlineCodeChanges";

export function useConversationReview(
  selected: string,
  revealConversation: () => boolean,
  openSideTab: (tab: "changes") => void,
  closeSideTab: (tab: "changes") => void,
) {
  const [reviews, setReviews] = useState<{ owner: string; initial: ReviewLocation; key: number }[]>([]);
  const reviewSerial = useRef(0);
  const reviewBookmarks = useRef(new Map<string, { navigation: number; position: ReviewBookmark }>());
  const reviewOpener = useRef<HTMLElement | null>(null);
  const review = reviews.find(item => item.owner === selected);
  const reviewNavigation = review?.key ?? 0;
  const savedReview = reviewBookmarks.current.get(selected);
  const reviewBookmark = savedReview?.navigation === reviewNavigation ? savedReview.position : undefined;

  function rememberReview(position: ReviewBookmark) {
    reviewBookmarks.current.set(selected, { navigation: reviewNavigation, position });
  }

  function openCodeReview(initial?: ReviewLocation) {
    if (!selected) return;
    reviewOpener.current = document.activeElement as HTMLElement;
    if (initial) {
      const key = ++reviewSerial.current;
      setReviews(old => [...old.filter(item => item.owner !== selected), { owner: selected, initial, key }]);
    }
    openSideTab("changes");
  }

  function closeCodeReview() {
    closeSideTab("changes");
    const opener = reviewOpener.current;
    (opener?.isConnected ? opener : document.querySelector<HTMLElement>('.conversation-header [aria-label="查看代码改动"]'))?.focus();
  }

  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceAction, selectEvidence] = useState<string | null>(null);
  const [evidenceRun, setEvidenceRun] = useState("");
  const [evidenceOwner, setEvidenceOwner] = useState("");
  const [evidenceRequest, setEvidenceRequest] = useState(0);
  const [evidenceGap, setEvidenceGap] = useState<EvidenceGap>();

  useEffect(() => {
    setEvidenceOpen(false);
    selectEvidence(null);
    setEvidenceRun("");
    setEvidenceOwner("");
    setEvidenceGap(undefined);
  }, [selected]);

  function inspectEvidence(action: string | null, run = "", owner = "", gap?: EvidenceGap) {
    if (!revealConversation()) return;
    setEvidenceOwner(owner);
    selectEvidence(action);
    setEvidenceRequest(request => request + 1);
    setEvidenceRun(run);
    setEvidenceGap(gap);
    setEvidenceOpen(true);
  }

  function inspectReviewEvidence(owner: string, action: string | null, run?: string) {
    inspectEvidence(action, run, owner === selected ? "" : owner);
  }

  function closeEvidence() {
    setEvidenceOpen(false);
  }

  function reviewFromEvidence(location: ReviewLocation) {
    closeEvidence();
    openCodeReview(location);
  }

  return {
    review, reviewNavigation, reviewBookmark, rememberReview, openCodeReview, closeCodeReview,
    evidence: evidenceOpen ? {
      action: evidenceAction, run: evidenceRun, owner: evidenceOwner, request: evidenceRequest, gap: evidenceGap,
    } : undefined,
    inspectEvidence, inspectReviewEvidence, selectEvidence, closeEvidence, reviewFromEvidence,
  };
}
