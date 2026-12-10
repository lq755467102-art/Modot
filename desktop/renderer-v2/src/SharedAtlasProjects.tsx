import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  mountAtlasViewer, type AtlasGraphPayload, type AtlasSymbolsPayload, type AtlasViewerController,
} from "../../../atlas-ui/viewer.js";
import viewerCSS from "../../../atlas-ui/viewer.css?raw";
import { api } from "./client";
import type { AtlasSharedOpened, AtlasSharedProject, AtlasSharedProjects } from "./generated";
import { useUiLanguage } from "./UiLanguage";
import { readSharedAtlasPage, sharedAtlasPath as library } from "./workroomAtlasData";

function SharedCanvas({ project, onRefresh }: { project: AtlasSharedProject; onRefresh: () => void }) {
  const { t } = useUiLanguage();
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<AtlasViewerController>(undefined);
  const current = useRef(project);
  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;

  useLayoutEffect(() => {
    const node = host.current!;
    const abort = new AbortController();
    const mounted = mountAtlasViewer({
      root: node.shadowRoot ?? node.attachShadow({ mode: "open" }),
      css: viewerCSS,
      hostTheme: document.documentElement.dataset.theme === "light" ? "light" : "dark",
      onRefresh: () => refresh.current(),
      loadSymbols: signal => readSharedAtlasPage<AtlasSymbolsPayload>(current.current, "symbols",
        signal ? AbortSignal.any([abort.signal, signal]) : abort.signal),
    });
    viewer.current = mounted;
    return () => {
      abort.abort();
      viewer.current = undefined;
      mounted.destroy();
    };
  }, []);

  useEffect(() => {
    const mounted = viewer.current!;
    const abort = new AbortController();
    mounted.setBusy(true);
    mounted.setStatus(t("正在读取图谱…"));
    void readSharedAtlasPage<AtlasGraphPayload>(project, "overview", abort.signal).then(graph => {
      if (abort.signal.aborted) return;
      current.current = project;
      mounted.setGraph(graph);
      mounted.setStatus("");
    }).catch((error: unknown) => {
      if (abort.signal.aborted) return;
      mounted.setStatus(error instanceof Error ? error.message : String(error), "error");
    }).finally(() => {
      if (!abort.signal.aborted) mounted.setBusy(false);
    });
    return () => abort.abort();
  }, [project.id, project.revision, t]);

  return <div ref={host} className="workroom-atlas-viewer" data-atlas-shared-preview />;
}

export function SharedAtlasProjects({ visible, onOpen }: {
  visible: boolean; onOpen: (target: AtlasSharedOpened) => void;
}) {
  const { t, locale } = useUiLanguage();
  const client = useQueryClient();
  const [selected, setSelected] = useState("");
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState("");
  const query = useQuery<AtlasSharedProjects>({
    queryKey: ["atlas-shared-projects"],
    queryFn: () => api(library),
    enabled: visible,
    refetchInterval: visible ? 2500 : false,
  });
  const project = query.data?.projects.find(item => item.id === selected);
  const time = project && new Date(project.updatedAt);

  async function openProject(item: AtlasSharedProject) {
    setOpening(true);
    setError("");
    try {
      const result = await api<AtlasSharedOpened>(library + "/" + item.id + "/open", { confirm: true });
      for (const key of ["workroom-projects", "conversation-projects", "atlas-project-threads", "threads"]) {
        void client.invalidateQueries({ queryKey: [key] });
      }
      onOpen(result);
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error));
    } finally {
      setOpening(false);
    }
  }

  return <section className="atlas-shared-library" aria-label={t("共享项目")}>
    <nav className="workroom-atlas-controls" aria-label={t("共享项目")}>
      {query.data?.projects.map(item => <button type="button" key={item.id}
        data-atlas-shared-project={item.id} aria-pressed={item.id === selected}
        disabled={opening} title={item.path} onClick={() => {setSelected(item.id); setError("");}}>
        {item.name}{item.branch && " · " + item.branch}
      </button>)}
    </nav>
    {query.isPending && <p role="status">{t("正在读取共享项目…")}</p>}
    {(error || query.error) && <p role="alert">{error || query.error?.message}</p>}
    {query.isSuccess && !query.data.projects.length && <p>{t("共享目录里还没有图谱。")}</p>}
    {!project && query.isSuccess && query.data.projects.length > 0 && <p>{t("选择一个共享项目预览图谱。")}</p>}
    {project && <>
      <div className="workroom-atlas-controls atlas-shared-location">
        <code data-atlas-shared-path title={project.path}>{project.path}</code>
        <span title={query.data?.cachePath}>{project.host}{time && " · " + time.toLocaleString(locale)}</span>
        {project.available
          ? <button type="button" data-atlas-open-shared-project disabled={opening}
              onClick={() => void openProject(project)}>{t("在 Modot 打开")}</button>
          : <span>{t("原目录已移动")}</span>}
      </div>
      <SharedCanvas key={project.id} project={project} onRefresh={() => void query.refetch()} />
    </>}
  </section>;
}
