// 统一会话切换的设置离开检查、历史定位重置和窄屏侧栏焦点。
import { useRef } from "react";

export function useConversationNavigation(
  selected: string,
  select: (id: string) => void,
  sidebarDrawerOpen: boolean,
  onHideSidebar: () => void,
  canLeaveSettings: () => boolean,
  resetHistory: () => void,
) {
  const selectionRef = useRef(selected);
  selectionRef.current = selected;
  const drawerActive = useRef(sidebarDrawerOpen);
  drawerActive.current = sidebarDrawerOpen;
  const readerHeading = useRef<HTMLHeadingElement>(null);

  function showConversation(id: string) {
    if (!canLeaveSettings()) return;
    if (id !== selected) resetHistory();
    selectionRef.current = id;
    select(id);
  }

  function closeSidebarDrawer() {
    if (!drawerActive.current) return false;
    onHideSidebar();
    return true;
  }

  function focusReader(id?: string, waitForDrawer = false) {
    requestAnimationFrame(() => {
      if (id !== undefined && selectionRef.current !== id) return;
      if (waitForDrawer && drawerActive.current) return;
      readerHeading.current?.focus({ preventScroll: true });
    });
  }

  function selectFromSidebar(id: string, focus = false) {
    showConversation(id);
    if (closeSidebarDrawer() || focus) focusReader(id, true);
  }

  return { selectionRef, drawerActive, readerHeading, showConversation, closeSidebarDrawer, selectFromSidebar, focusReader };
}
