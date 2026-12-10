// 渲染输入区的附件条和已发送消息的附件图片。
// 主要引用方包括 `AgentHome.tsx` 和 `ConversationTimeline.tsx`。
import {useEffect,useRef,useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {api} from "./client";
import type {Attachment, MessageAttachment} from "./generated";
import {ImageViewport} from "./ImageViewport";
import {RetainedDialog} from "./RetainedDialog";
import {UiIcon} from "./UiIcon";
import {useUiLanguage} from "./UiLanguage";

export const attachmentImageKey=(conversationId:string)=>["attachment-image",conversationId] as const;
export function attachmentNeedsReselection(item:MessageAttachment) {
  return item.storage==="local_reference" && (item.availability==="moved" || item.availability==="changed");
}

export function isAttachmentImage(mime: string) {
  return ["image/png", "image/jpeg", "image/webp", "image/gif"].includes(mime);
}
function useAttachmentImage(conversationId:string,id:string,thumbnail:boolean,enabled:boolean) {
  return useQuery({
    queryKey:[...attachmentImageKey(conversationId),id,thumbnail],
    queryFn:()=>api<{dataUrl:string}>("/api/v2/conversations/threads/"+encodeURIComponent(conversationId)+"/attachments",{
      preview:id, ...(thumbnail?{thumbnail:true}:{})
    }),
    enabled,retry:false,gcTime:0,
  });
}

function AttachmentTile({conversationId,item,busy,onRemove,onPreview}:{
  conversationId:string;item:MessageAttachment;busy?:boolean;onRemove?:(id:string)=>void;
  onPreview:(item:MessageAttachment)=>void;
}) {
  const {t}=useUiLanguage();
  const tile=useRef<HTMLDivElement>(null);
  const [seen,setSeen]=useState(!!onRemove);
  const needsReselection=attachmentNeedsReselection(item);
  const isImage=isAttachmentImage(item.mime) && !needsReselection;
  const thumbnail=useAttachmentImage(conversationId,item.id,true,seen&&isImage);
  useEffect(()=>{
    if(!isImage||seen||!tile.current)return;
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(entry=>entry.isIntersecting)){setSeen(true);observer.disconnect();}
    });
    observer.observe(tile.current);
    return()=>observer.disconnect();
  },[isImage,seen]);
  const mimeTone = item.mime.startsWith("video/") ? "accent" : item.mime.startsWith("audio/") ? "warning" : isImage ? "info" : "success";
  const mimeIcon = item.mime.startsWith("video/") ? "video" : item.mime.startsWith("audio/") ? "audio" : "document";
  const extension = item.name.includes(".") ? item.name.split(".").pop()?.toUpperCase().slice(0, 6) : "";
  return <div ref={tile} className="message-attachment" data-attachment-id={item.id} data-kind={isImage ? "image" : "file"}>
    {isImage
      ? <button type="button" className="attachment-thumbnail" title={item.name}
          aria-label={t("预览图片 {name}",{name:item.name})} onClick={()=>onPreview(item)}>
          {thumbnail.data&&!thumbnail.error?<img src={thumbnail.data.dataUrl} alt=""/>:<UiIcon name="image" size="md"/>}
        </button>
      : <span className="attachment-type-badge" data-tone={mimeTone} aria-hidden="true"><UiIcon name={mimeIcon} size="md"/></span>}
    <div className="attachment-meta">
      <span className="attachment-name" title={item.name}>{item.name}</span>
      <div className="attachment-tags">
        {extension && <small className="attachment-ext">{extension}</small>}
        {item.storage==="local_reference"&&<small className="attachment-reference-state" data-warn={needsReselection || undefined}
          title={needsReselection?t("原文件已移动或发生变化，请重新选择原文件。"):undefined}>
          {t(needsReselection?"请重新选择原文件":"本地引用")}
        </small>}
        {item.copiedFrom&&<small className="attachment-reference-state">{t("会话副本")}</small>}
      </div>
    </div>
    {onRemove&&<button type="button" className="attachment-remove" disabled={busy}
      aria-label={t("移除附件 {name}",{name:item.name})} onClick={()=>onRemove(item.id)}><UiIcon name="close" size="sm"/></button>}
  </div>;
}

export function MessageAttachments({conversationId,items,busy,onRemove}:{
  conversationId:string;items:readonly MessageAttachment[];busy?:boolean;onRemove?:(id:string)=>void;
}) {
  const {t}=useUiLanguage();
  const [preview,setPreview]=useState<MessageAttachment>();
  // The historical card keeps its original identity while availability is checked live.
  const sources=useQuery<{attachments:Attachment[]}>({
    queryKey:["attachments",conversationId],
    queryFn:()=>api("/api/v2/conversations/threads/"+encodeURIComponent(conversationId)+"/attachments"),
    enabled:!onRemove && items.some(item=>item.storage==="local_reference"),
  });
  const viewItems=items.map(item=>item.storage==="local_reference"
    ? {...item,availability:sources.data?.attachments.find(source=>source.id===item.id)?.availability ?? item.availability}
    : item);
  const selected=preview&&viewItems.find(item=>item.id===preview.id&&!attachmentNeedsReselection(item));
  const original=useAttachmentImage(conversationId,selected?.id??"",false,!!selected);
  if(!items.length)return null;
  return <div className="message-attachments" aria-label={t("消息附件")}>
    {viewItems.map(item=><AttachmentTile key={item.id} conversationId={conversationId} item={item}
      busy={busy} onRemove={onRemove} onPreview={setPreview}/>)}
    {selected&&<RetainedDialog label={selected.name} open={true} onClose={()=>setPreview(undefined)}>
      {original.error?<p role="alert">{t("图片原件不可用。")}</p>:original.data
        ? <ImageViewport key={selected.id} name={selected.name} src={original.data.dataUrl}/>
        : <p role="status">{t("正在读取图片…")}</p>}
    </RetainedDialog>}
  </div>;
}
