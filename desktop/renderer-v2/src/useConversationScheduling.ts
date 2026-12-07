// 保留会话关联定时计划的打开请求，并将已定位的运行交回会话历史。
import { useState } from "react";
import { useScheduledPlans } from "./ScheduledTasks";

type ScheduleNavigation = {
  onOpenSchedules: () => void;
  onOpenChat: () => void;
  closeHistoryMenu: () => void;
  closeSidebarDrawer: () => boolean;
  selectFromSidebar: (id: string, focus: boolean) => void;
  focusReader: () => void;
  jumpToRound: (id: string, runId: string) => void;
  refreshConversations: () => Promise<unknown>;
};

export function useConversationScheduling(
  scheduledPlanId: string | undefined,
  conversationVisible: boolean,
  navigation: ScheduleNavigation,
) {
  const [scheduleRequest, setScheduleRequest] = useState<{ id: string }>();
  const schedules = useScheduledPlans(conversationVisible && !!scheduledPlanId);
  const scheduledPlan = schedules.data?.plans.find(plan => plan.id === scheduledPlanId);

  function openScheduledPage(planId?: string) {
    navigation.closeHistoryMenu();
    if (planId) setScheduleRequest({ id: planId });
    navigation.onOpenSchedules();
    navigation.closeSidebarDrawer();
  }

  function closeScheduledPage() {
    navigation.onOpenChat();
    navigation.focusReader();
  }

  function openScheduledConversation(id: string, runId?: string) {
    navigation.onOpenChat();
    navigation.selectFromSidebar(id, true);
    if (runId) navigation.jumpToRound(id, runId);
    void navigation.refreshConversations();
  }

  return { scheduleRequest, scheduledPlan, openScheduledPage, closeScheduledPage, openScheduledConversation };
}
