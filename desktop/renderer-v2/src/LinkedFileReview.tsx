/**
 * 右侧栏「文件阅读 / 只读审查」标签页组件（由 `AgentHome.tsx` 懒加载挂载）。
 *
 * 支持项目检出目录与跨目录授权打开的本机文件：
 * - Markdown 文件（`.md` / `.markdown`）默认以排版渲染视图打开，一键可切「查看源码」；
 * - 超过 2 MiB 的大文本/Markdown 文件自动进入 UTF-8 分页只读预览，支持按需「继续加载更多」；
 * - 其他源码/文本文件使用只读 CodeMirror 编辑器展示并支持跳行。
 */
import {useEffect,useRef,useState} from "react";
import {useQuery} from "@tanstack/react-query";
import type {ReactCodeMirrorRef} from "@uiw/react-codemirror";
import {useApplicationSettings} from "./ApplicationSettings";
import {api,APIError} from "./client";
import {EditorView} from "./EditorView";
import {Message} from "./Panels";
import {readLinkedFile,useResourceLinks,type LinkedFileTarget} from "./ResourceLinks";
import {useUiLanguage} from "./UiLanguage";
import "./linked-file-review.css";

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

export default function LinkedFileReview({target,visible}:{target:LinkedFileTarget;visible:boolean}) {
  const {t}=useUiLanguage();
  const {theme,preferences}=useApplicationSettings();
  const actions=useResourceLinks();
  const editor=useRef<ReactCodeMirrorRef>(null);
  const responded=useRef(false);
  const [line,setLine]=useState(target.line??1);
  const file=target.file;
  const isMarkdown=/\.(md|markdown)$/i.test(file.path);
  const [sourceView,setSourceView]=useState(!isMarkdown || !!target.line);
  const displayName=file.path.split(/[\\/]/).at(-1) || file.path;
  const content=useQuery({
    queryKey:["linked-file-content",file.conversationId,file.scopeRevision,file.resourceId,file.path,file.absolutePath],
    queryFn:()=>readLinkedFile(file),enabled:visible,retry:false,refetchOnWindowFocus:true,
  });
  const [pagedExtra,setPagedExtra]=useState<{revision:string;text:string;nextOffset:number;hasMore:boolean}>();
  const [loadingMore,setLoadingMore]=useState(false);
  const [pageError,setPageError]=useState<{revision:string;message:string;reload:boolean}>();

  useEffect(() => {
    setPagedExtra(undefined);
    setPageError(undefined);
  }, [content.data?.revision, file.absolutePath, file.scopeRevision]);

  useEffect(() => {
    if (!visible || !target.agentRequestId || responded.current || content.isPending) return;
    responded.current = true;
    void api("/api/v2/workroom/file-open-response", {
      conversationId: file.conversationId,
      id: target.agentRequestId,
      state: content.isSuccess ? "opened" : "failed",
    }).catch(() => {});
  }, [content.isPending, content.isSuccess, file.conversationId, target.agentRequestId, visible]);

  const activeExtra = pagedExtra && pagedExtra.revision === content.data?.revision ? pagedExtra : undefined;
  const displayText = content.data ? (activeExtra ? content.data.text + activeExtra.text : content.data.text) : "";
  const pageData = content.data && "hasMore" in content.data ? content.data : undefined;
  const isPaged = !!pageData;
  const nextOffset = activeExtra ? activeExtra.nextOffset : (pageData?.nextOffset ?? 0);
  const hasMore = activeExtra ? activeExtra.hasMore : !!pageData?.hasMore;
  const totalBytes = pageData?.sizeBytes ?? 0;
  const activeError = pageError?.revision === pageData?.revision ? pageError : undefined;

  async function loadMorePage() {
    if (!pageData || !hasMore || loadingMore) return;
    setLoadingMore(true);
    setPageError(undefined);
    try {
      const next = await readLinkedFile(file, { after: nextOffset, revision: pageData.revision });
      if (!("hasMore" in next)) return;
      setPagedExtra(old => {
        const prefix = old && old.revision === pageData.revision ? old.text : "";
        return {
          revision: next.revision,
          text: prefix + next.text,
          nextOffset: next.nextOffset,
          hasMore: next.hasMore,
        };
      });
    } catch (error) {
      setPageError({
        revision: pageData.revision,
        message: error instanceof Error ? error.message : String(error),
        reload: error instanceof APIError && error.code === "revision_conflict",
      });
    } finally {
      setLoadingMore(false);
    }
  }

  async function reloadFirstPage() {
    const result = await content.refetch();
    if (result.isSuccess) {
      setPagedExtra(undefined);
      setPageError(undefined);
    }
  }

  return <section className="side-content linked-file-review" aria-label={t("文件审查")}>
    <header onContextMenu={event=>actions?.showFileMenu(event,target)}>
      <div>
        <h2 title={file.absolutePath}>{displayName}</h2>
        <small title={file.absolutePath}>
          {isMarkdown && !sourceView ? file.absolutePath : `${t("只读审查")} · ${t("第 {line} 行", {line})}`}
        </small>
      </div>
      <div className="linked-file-header-actions">
        {isMarkdown && <button type="button" onClick={()=>setSourceView(v=>!v)}>
          {t(sourceView ? "渲染阅读" : "查看源码")}
        </button>}
        <button type="button" aria-label={t("文件操作")} onClick={event=>actions?.showFileMenu(event,target)}>{t("文件操作")}</button>
      </div>
    </header>
    {content.isPending&&<p role="status">{t("正在读取文件…")}</p>}
    {content.error&&<p role="alert">{content.error.message} <button onClick={()=>void content.refetch()}>{t("重新读取")}</button></p>}
    {content.data&&!content.error&&(
      isMarkdown && !sourceView
        ? <div className="linked-file-markdown md"><Message text={displayText}/></div>
        : <EditorView key={content.data.revision} editorRef={editor} path={file.path}
            value={displayText} theme={theme==="light"?"light":"dark"} codeSize={preferences.codeSize??12}
            lineJump={visible&&target.line?{line:target.line,serial:1}:undefined} onLine={setLine} readOnly/>
    )}
    {content.data&&!content.error&&isPaged&&(
      <footer className="linked-file-paging" role="status">
        <span>
          {hasMore
            ? t("大文件分页预览 · 已加载 {loaded} / {total}", { loaded: formatBytes(nextOffset), total: formatBytes(totalBytes) })
            : t("已加载全部内容")}
        </span>
        {activeError && <span className="linked-file-paging-error" role="alert">{activeError.message}</span>}
        {activeError?.reload ? (
          <button type="button" disabled={content.isFetching} onClick={() => void reloadFirstPage()}>
            {t(content.isFetching ? "正在读取文件…" : "重新读取")}
          </button>
        ) : hasMore && (
          <button type="button" disabled={loadingMore || content.isFetching} onClick={() => void loadMorePage()}>
            {t(loadingMore ? "正在加载更多…" : "继续加载更多")}
          </button>
        )}
      </footer>
    )}
  </section>;
}
