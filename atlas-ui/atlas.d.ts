export interface AtlasViewerFrame {
  id: string;
  label: string;
  document: { schema: "modot.atlas/1-draft" };
}

export interface AtlasViewerView {
  runId: string;
  projectName: string;
  timeline: AtlasViewerFrame[];
  activeId: string;
  notice?: string;
}

export interface AtlasViewerLocation {
  frameId: string;
  symbolId: string;
  path: string;
  line: number;
  endLine: number;
  sha256?: string;
  change?: "added" | "modified" | "removed" | "unchanged";
}

export interface AtlasViewerSource {
  path: string;
  startLine: number;
  endLine: number;
  text: string;
}

export interface AtlasViewerReceipt {
  id: string;
  evidenceRef: string;
  outcome: "passed" | "failed";
  verifiedAnchors: { path: string; symbolId: string; startLine: number; endLine: number; sha256: string }[];
  provenance: "run_receipt";
}

export interface AtlasViewerOptions {
  root: ShadowRoot;
  html: string;
  css: string;
  view?: AtlasViewerView;
  loadSource?: (location: { frameId: string; symbolId: string; signal: AbortSignal }) => Promise<AtlasViewerSource>;
  onOpenSource?: (location: AtlasViewerLocation) => void | Promise<void>;
  onOpenDiff?: (location: AtlasViewerLocation) => void | Promise<void>;
  canOpenDiff?: (location: AtlasViewerLocation) => boolean;
  onOpenReceipt?: (location: { frameId: string; stepId: string; receipt: AtlasViewerReceipt }) => void | Promise<void>;
}

export interface AtlasViewer {
  setView(view: AtlasViewerView): void;
  setNotice(message: string, error?: boolean): void;
  destroy(): void;
}

export function mountAtlasViewer(options: AtlasViewerOptions): AtlasViewer;
