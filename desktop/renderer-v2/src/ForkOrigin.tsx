import {useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {api,queryString} from "./client";
import type {Conversation} from "./generated";
import {Button, UiIcon} from "./ui";
import {useUiLanguage} from "./UiLanguage";

export function ForkOrigin({chat,onOpen}:{chat:Conversation;onOpen:(id:string)=>void}) {
  const {t}=useUiLanguage();
  const [open,setOpen]=useState(false);
  const source=chat.forkOf!;
  const page=useQuery<{turns:{role:string;text:string;seq:number;nextOffset:number|null}[]}>({
    queryKey:["fork-origin",chat.id,source.generation,source.before],
    queryFn:()=>api("/api/v2/conversations/threads/"+queryString(chat.id)+"/fork"),enabled:open,gcTime:0,
  });
  return <details className="fork-origin" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>
      <UiIcon name="branch" size="sm"/>
      <span>{t("分支来源")} · {source.title}</span>
    </summary>
    <div className="fork-origin-body">
      <div className="fork-origin-head">
        <small>{t("分支起点前的最近问答")}</small>
        <Button variant="secondary" size="sm" onClick={()=>onOpen(source.conversationId)}>{t("打开来源会话")}</Button>
      </div>
      {open&&page.error&&<p role="alert">{page.error.message}</p>}
      {open&&!page.error&&page.data?.turns.map(turn=><p className="fork-origin-turn" key={turn.seq}><b>{turn.role==="user"?t("你"):"Modot"}</b> {turn.text}{turn.nextOffset!==null?"…":""}</p>)}
    </div>
  </details>;
}
