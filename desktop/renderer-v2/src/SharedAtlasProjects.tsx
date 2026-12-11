import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  mountAtlasViewer, type AtlasGraphPayload, type AtlasSymbolsPayload, type AtlasViewerController,
} from "../../../atlas-ui/viewer.js";
import viewerCSS from "../../../atlas-ui/viewer.css?raw";
import { api } from "./client";
import type { AtlasSharedOpened, AtlasSharedProject, AtlasSharedProjects, AtlasSharedPruned } from "./generated";
import { useUiLanguage } from "./UiLanguage";
import { readSharedAtlasPage, sharedAtlasPath as library } from "./workroomAtlasData";

function parentFolder(fullPath: string): string {
  const parts = fullPath.replace(/\\/g, "/").replace(/\/+$/, "").split("/").filter(Boolean);
  return parts.length >= 2 ? parts[parts.length - 2] : "";
}

function SharedCanvas({ project, onRefresh }: { project: AtlasSharedProject; onRefresh: () => void }) {
  const { t, locale } = useUiLanguage();
  const language = useRef({ locale, t });
  language.current = { locale, t };
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<AtlasViewerController>(undefined);
  const current = useRef(project);
  const refresh = useRef(onRefresh);
  refresh.current = onRefresh;

  useLayoutEffect(() => {
    const node = host.current!;
    const abort = new AbortController();
    const theme = () => document.documentElement.dataset.theme === "light" ? "light" : "dark";
    const mounted = mountAtlasViewer({
      root: node.shadowRoot ?? node.attachShadow({ mode: "open" }),
      css: viewerCSS,
      theme: theme(),
      locale: language.current.locale,
      onRefresh: () => refresh.current(),
      loadSymbols: signal => readSharedAtlasPage<AtlasSymbolsPayload>(current.current, "symbols",
        signal ? AbortSignal.any([abort.signal, signal]) : abort.signal),
    });
    viewer.current = mounted;
    const themeObserver = new MutationObserver(() => mounted.setTheme?.(theme(), { fromHost: true }));
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => {
      abort.abort();
      themeObserver.disconnect();
      viewer.current = undefined;
      mounted.destroy();
    };
  }, []);

  useLayoutEffect(() => {
    viewer.current?.setLocale?.(locale, { fromHost: true });
  }, [locale]);

  useEffect(() => {
    const mounted = viewer.current!;
    const abort = new AbortController();
    mounted.setBusy(true);
    mounted.setStatus(language.current.t("正在读取图谱…"));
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
  }, [project.id, project.revision]);

  return <div ref={host} className="workroom-atlas-viewer" data-atlas-shared-preview />;
}

export function SharedAtlasProjects({ visible, onOpen }: {
  visible: boolean; onOpen: (target: AtlasSharedOpened) => void;
}) {
  const { t, locale } = useUiLanguage();
  const client = useQueryClient();
  const [selected, setSelected] = useState("");
  const [opening, setOpening] = useState(false);
  const [pruning, setPruning] = useState(false);
  const [showUnavailable, setShowUnavailable] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const query = useQuery<AtlasSharedProjects>({
    queryKey: ["atlas-shared-projects"],
    queryFn: () => api(library),
    enabled: visible,
    refetchInterval: visible ? 2500 : false,
  });
  const allProjects = query.data?.projects ?? [];
  const availableProjects = allProjects.filter(item => item.available);
  const unavailableProjects = allProjects.filter(item => !item.available);
  const nameCounts = new Map<string, number>();
  for (const item of allProjects) {
    nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
  }
  const project = allProjects.find(item => item.id === selected);
  const time = project && new Date(project.updatedAt);
  const unavailableExpanded = showUnavailable || availableProjects.length === 0;

  async function openProject(item: AtlasSharedProject) {
    setOpening(true);
    setError("");
    setNotice("");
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

  async function pruneUnavailable() {
    if (pruning || !unavailableProjects.length) return;
    setPruning(true);
    setError("");
    setNotice("");
    try {
      const result = await api<AtlasSharedPruned>(library + "/prune", { confirm: true }, true);
      if (project && !project.available) setSelected("");
      setShowUnavailable(false);
      setNotice(t("已清理 {count} 条失效共享记录。", { count: result.removed }));
      await query.refetch();
    } catch (error) {
      setError(error instanceof Error ? error.message : String(error));
    } finally {
      setPruning(false);
    }
  }

  const renderChip = (item: AtlasSharedProject) => {
    const duplicate = (nameCounts.get(item.name) ?? 0) > 1;
    const parent = duplicate ? parentFolder(item.path) : "";
    return (
      <button
        type="button"
        key={item.id}
        className={"atlas-shared-chip" + (item.available ? "" : " is-unavailable")}
        data-atlas-shared-project={item.id}
        aria-pressed={item.id === selected}
        disabled={opening || pruning}
        title={item.path}
        onClick={() => { setSelected(item.id); setError(""); setNotice(""); }}
      >
        <span className="atlas-shared-chip-name">{item.name}</span>
        {parent && <small className="atlas-shared-chip-parent">{parent}</small>}
        {item.branch && <small className="atlas-shared-chip-branch">{item.branch}</small>}
      </button>
    );
  };

  return <section className="atlas-shared-library" aria-label={t("共享项目")}>
    <nav className="workroom-atlas-controls atlas-shared-nav" aria-label={t("共享项目")}>
      {availableProjects.map(renderChip)}
      {unavailableProjects.length > 0 && (
        <div className="atlas-shared-unavailable-actions">
          {availableProjects.length > 0 && (
            <button
              type="button"
              className="atlas-shared-toggle"
              data-atlas-shared-unavailable-toggle
              aria-expanded={unavailableExpanded}
              disabled={opening || pruning}
              onClick={() => setShowUnavailable(open => !open)}
            >
              {t("已移动或失效目录 ({count})", { count: unavailableProjects.length })}
            </button>
          )}
          <button
            type="button"
            className="atlas-shared-prune"
            data-atlas-shared-prune
            disabled={opening || pruning}
            onClick={() => void pruneUnavailable()}
          >
            {pruning ? t("清理中…") : t("清理失效记录")}
          </button>
        </div>
      )}
    </nav>
    {unavailableProjects.length > 0 && unavailableExpanded && (
      <div className="workroom-atlas-controls atlas-shared-unavailable-list" aria-label={t("已移动或失效目录")}>
        {unavailableProjects.map(renderChip)}
      </div>
    )}
    {query.isPending && <p role="status">{t("正在读取共享项目…")}</p>}
    {notice && <p role="status" className="atlas-shared-notice">{notice}</p>}
    {(error || query.error) && <p role="alert">{error || query.error?.message}</p>}
    {query.isSuccess && !allProjects.length && <p>{t("共享目录里还没有图谱。")}</p>}
    {!project && query.isSuccess && allProjects.length > 0 && <p>{t("选择一个共享项目预览图谱。")}</p>}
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
