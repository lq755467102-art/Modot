// 使已访问面板在隐藏时保留本地状态，并退出键盘焦点交互。
// 主要引用方包括 `AgentHome.tsx` 和 `ConversationHistoryRail.tsx`。
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { UiIcon } from "./UiIcon";
import { useUiLanguage } from "./UiLanguage";
import { captureDialogReturn } from "./useDialogFocus";

// Keep unsaved tool forms mounted outside the original conversation column.
// When `docked` is true, opens non-modally on the right side so users can read
// live conversation prose and thinking chains alongside task progress.
export function RetainedDialog({
  open,
  label,
  onClose,
  children,
  compact = false,
  docked = false,
}: {
  open: boolean;
  label: string;
  onClose: () => void;
  children: ReactNode;
  compact?: boolean;
  docked?: boolean;
}) {
  const { t } = useUiLanguage();
  const ref=useRef<HTMLDialogElement>(null);
  const composing=useRef(false);
  useLayoutEffect(()=>{
    const el=ref.current!;
    if(open&&!el.open){
      composing.current=false;
      const restore=captureDialogReturn();
      if(docked) el.show();
      else el.showModal();
      return()=>{composing.current=false;if(el.open)el.close();if(!docked)restore();};
    }else if(!open&&el.open)el.close();
  },[open,docked]);
  return <dialog
    ref={ref}
    className={'legacy-tool-dialog'+(compact?' compact-dialog':'')+(docked?' docked-side-dialog':'')}
    role={open?"dialog":undefined}
    aria-modal={!docked && open ? true : undefined}
    aria-label={label}
    onClick={e=>{if(!docked && e.target===e.currentTarget)onClose();}}
    onKeyDown={e=>{if(docked && e.key==="Escape" && !composing.current){e.preventDefault();e.stopPropagation();onClose();}}}
    onCompositionStartCapture={()=>{composing.current=true;}} onCompositionEndCapture={()=>{composing.current=false;}}
    onCancel={e=>{e.preventDefault();if(!composing.current)onClose();}}>
    <header className="tool-title">
      <h2>{label}</h2>
      <button type="button" className="tool-title-close" onClick={onClose}>
        <UiIcon name="close" size="sm" />
        <span>{t("返回对话")}</span>
      </button>
    </header>
    <div className="legacy-tool-dialog-body">{children}</div>
  </dialog>;
}
