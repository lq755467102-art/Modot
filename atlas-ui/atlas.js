"use strict";

const svgNamespace = "http://www.w3.org/2000/svg";
const compare = (left, right) => left < right ? -1 : left > right ? 1 : 0;
const STATUS = { planned: "拟定", verified: "已验证", failed: "失败", stale: "待复验" };
const CHANGE = { added: "新增", modified: "修改", removed: "移除", unchanged: "未改动" };
const PROVENANCE = { structure: "结构实测", ai_report: "AI 上报", run_receipt: "实测回执" };
const ALERT = {
  boundary_violation: "越过模块边界",
  sensitive_direct_dependency: "敏感依赖直连",
  readonly_side_effect: "只读步骤有副作用",
  orphan_export: "导出尚未接线",
  unwired_step: "步骤尚未接线",
  stale_verification: "验证已过期",
};
const ENTRY = { http: "HTTP", cli: "CLI", export: "导出", ui: "界面", mcp: "MCP", task_core: "任务核心" };
const NODE_KIND = {
  module: "模块", file: "文件", function: "函数", class: "类", method: "方法",
  component: "组件", constant: "常量", variable: "变量", interface: "接口", type: "类型", enum: "枚举",
};
// Standalone HTTP and the workroom share the renderer. The host supplies scoped
// data and navigation; the viewer never derives a host route from displayed text.
export function mountAtlasViewer({ root, html: markup, css, view, loadSource, onOpenSource, onOpenDiff,
  canOpenDiff, onOpenReceipt }) {
  const embedded = root.nodeType === Node.DOCUMENT_FRAGMENT_NODE;
  const owner = root.ownerDocument ?? root;
  const $ = id => root.getElementById(id);
  let style;
  if (embedded) {
    // The embedded caller imports the shipped HTML and CSS as build assets.
    const template = new DOMParser().parseFromString(markup, "text/html");
    const panel = owner.createElement("div");
    panel.className = "atlas-embedded";
    panel.append(...Array.from(template.body.children, node => owner.importNode(node, true)));
    style = new CSSStyleSheet();
    style.replaceSync(css);
    root.adoptedStyleSheets = [...root.adoptedStyleSheets, style];
    root.replaceChildren(panel);
  }

  let frames = [];
  let active;
  let selection;
  let selectedModule;
  let graphMode = "core";
  const expandedHelpers = new Set();
  let hover;
  let sourceRequest;
  let destroyed = false;
  let displayedRun;
  let pinnedFrame;
  let disconnectCanvas;
  let graphBounds = { width: 1, height: 1 };
  let camera = { x: 0, y: 0, scale: 1, mode: "default" };

  function html(tag, className, text) {
    const node = owner.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function svg(tag, attrs, text) {
    const node = owner.createElementNS(svgNamespace, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(className, action) {
    const node = html("button", className);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }

  function badge(provenance, status, label = PROVENANCE[provenance]) {
    const node = html("span", "provenance", label);
    node.dataset.provenance = provenance;
    if (status) node.dataset.status = status;
    return node;
  }

  function showNotice(message, error = false) {
    const notice = $("atlas-notice");
    notice.textContent = message;
    notice.hidden = false;
    notice.toggleAttribute("data-error", error);
  }

  function fullDocument(frame) {
    return frame?.document?.schema === "modot.atlas/1-draft";
  }

  function locationText(anchor) {
    const { path, startLine, endLine } = anchor;
    return path + ":" + (startLine === endLine ? startLine : startLine + "–" + endLine);
  }

  function short(value, limit) {
    const chars = Array.from(String(value));
    return chars.length > limit ? chars.slice(0, limit - 1).join("") + "…" : chars.join("");
  }

  function revisionShort(value) {
    return String(value ?? "").slice(0, 10);
  }

  function documentData() {
    return active.document;
  }

  function codeNodes() {
    return documentData().codeGraph.nodes;
  }

  function steps() {
    return documentData().behaviorPlane.steps;
  }

  function nodeFor(id) {
    return codeNodes().find(node => node.id === id);
  }

  function stepFor(id) {
    return steps().find(step => step.id === id);
  }

  function alerts() {
    return documentData().consistencyAlerts;
  }

  function alertFor(index) {
    return alerts()[index];
  }

  function setFrame(id, pin = false) {
    const frame = frames.find(item => item.id === id);
    if (!frame) return;
    if (pin) pinnedFrame = frame.id;
    active = frame;
    selectedModule = undefined;
    expandedHelpers.clear();
    hover = undefined;
    camera.mode = "default";
    if (selection?.type === "alert" || (selection?.type === "step" && !stepFor(selection.id)) ||
        (selection?.type === "symbol" && !nodeFor(selection.id))) selection = undefined;
    renderFrame();
  }

  function timelineDelta(frame, previous) {
    const report = frame.document, before = previous?.document;
    const parts = [];
    const files = report.codeGraph.files ?? [];
    const oldFiles = new Map((before?.codeGraph.files ?? []).filter(file => file.change !== "removed")
      .map(file => [file.path, file.fingerprint]));
    if (!before) {
      const count = new Set(files.length ? files.map(file => file.path) : report.codeGraph.nodes.map(node => node.path)).size;
      if (count) parts.push("扫描 " + count + " 文件");
    } else if (report.scope.headRevision !== before.scope.headRevision) {
      const live = new Set(files.filter(file => file.change !== "removed").map(file => file.path));
      const changed = files.filter(file => file.change !== "removed" && oldFiles.get(file.path) !== file.fingerprint).length +
        [...oldFiles.keys()].filter(path => !live.has(path)).length;
      if (changed) parts.push("改 " + changed + " 文件");
    }
    const oldPlane = before?.behaviorPlane;
    for (const [key, label] of [["bindings", "绑定"], ["steps", "步骤"]]) {
      const old = new Map((oldPlane?.[key] ?? []).map(row => [row.id, row]));
      const additions = report.behaviorPlane[key].filter(row => !old.has(row.id)).length;
      if (additions) parts.push("+" + additions + " " + label);
      if (key === "bindings") {
        const edits = report.behaviorPlane.bindings.filter(row => old.has(row.id) &&
          JSON.stringify(row) !== JSON.stringify(old.get(row.id))).length;
        if (edits) parts.push("更新 " + edits + " 绑定");
        continue;
      }
      const newReceipts = report.behaviorPlane.steps.filter(step => step.receipt &&
        JSON.stringify(step.receipt) !== JSON.stringify(old.get(step.id)?.receipt));
      const passed = newReceipts.filter(step => step.receipt.outcome === "passed").length;
      const failed = newReceipts.length - passed;
      if (passed) parts.push(passed === 1 ? "实测通过" : passed + " 项实测通过");
      if (failed) parts.push(failed === 1 ? "实测失败" : failed + " 项实测失败");
    }
    const stale = report.behaviorPlane.steps.filter(step => step.status === "stale").length;
    if (stale) parts.push(stale + " 过期");
    if (!parts.length && report.consistencyAlerts.length) parts.push(report.consistencyAlerts.length + " 条告警");
    return parts.join(" · ") || "无新增变化";
  }

  function renderTimeline() {
    const summary = $("atlas-timeline-summary");
    summary.textContent = frames.length + " 个环节";
    const timeline = $("atlas-timeline");
    timeline.replaceChildren(...frames.map((frame, index) => {
      const tab = button("frame-tab", () => setFrame(frame.id, true));
      tab.id = "atlas-stage-" + index;
      tab.dataset.frameId = frame.id;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", "atlas-frame");
      tab.setAttribute("aria-selected", String(frame.id === active.id));
      tab.tabIndex = frame.id === active.id ? 0 : -1;
      const meta = html("span", "frame-meta", timelineDelta(frame, frames[index - 1]));
      meta.toggleAttribute("data-timeline-delta", true);
      tab.append(html("span", "frame-number", "#" + (index + 1)), html("span", "frame-label", frame.label), meta);
      tab.addEventListener("keydown", event => {
        const offsets = { ArrowLeft: -1, ArrowRight: 1 };
        if (!(event.key in offsets) && event.key !== "Home" && event.key !== "End") return;
        event.preventDefault();
        const target = event.key === "Home" ? 0 : event.key === "End" ? frames.length - 1
          : (index + offsets[event.key] + frames.length) % frames.length;
        setFrame(frames[target].id, true);
        $("atlas-stage-" + target)?.focus();
      });
      if (frame.id === active.id) $("atlas-frame").setAttribute("aria-labelledby", tab.id);
      return tab;
    }));
    const selected = timeline.querySelector('[aria-selected="true"]')?.getBoundingClientRect();
    const viewport = timeline.getBoundingClientRect();
    // Keep the current card visible without changing the host's scroll position.
    if (selected && selected.left < viewport.left) timeline.scrollLeft += selected.left - viewport.left;
    else if (selected && selected.right > viewport.right) timeline.scrollLeft += selected.right - viewport.right;
  }

  function inspectorTab(id, focus = false) {
    for (const tab of $("atlas-inspector-tabs").querySelectorAll("[data-inspector-tab]")) {
      const selected = tab.dataset.inspectorTab === id;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      if (selected && focus) tab.focus();
    }
    for (const panel of root.querySelectorAll("[data-inspector-panel]")) {
      panel.hidden = panel.dataset.inspectorPanel !== id;
    }
  }

  function select(type, id) {
    if ((type === "symbol" && !nodeFor(id)) || (type === "step" && !stepFor(id)) ||
        (type === "alert" && !alertFor(id))) return;
    selection = { type, id };
    hover = undefined;
    if (type === "symbol" && !graphItem(type, id)) renderGraph();
    inspectorTab("detail");
    renderDetail();
    paintHighlights();
    focusGraphItem(type, id);
  }

  function codeButton(node, className = "inspector-button", title = node.qualifiedName) {
    const row = button(className, () => select("symbol", node.id));
    row.dataset.focusSymbol = node.id;
    row.append(html("span", "item-name", title), html("span", "item-meta monospace", locationText(node)));
    return row;
  }

  function stepButton(step) {
    const row = button("inspector-button", () => select("step", step.id));
    row.dataset.focusStep = step.id;
    row.append(html("span", "item-name", step.title), html("span", "item-meta", STATUS[step.status] ?? step.status));
    return row;
  }

  function moduleName(module) {
    if (module.name) return module.name;
    if (!module.id.startsWith("directory:")) return module.id;
    const directory = module.id.slice("directory:".length);
    return directory === "." ? "根目录" : directory;
  }

  function renderNavigation() {
    const report = documentData();
    const changedPaths = new Set((report.codeGraph.files ?? []).filter(file => file.change !== "unchanged").map(file => file.path));
    const nodeChanges = new Set(report.codeGraph.nodes.filter(node => node.change !== "unchanged").map(node => node.path));
    const cards = report.modules.map(module => ({
      module, count: module.paths.filter(path => changedPaths.has(path) || nodeChanges.has(path)).length,
    }));
    const greatest = Math.max(1, ...cards.map(item => item.count));
    $("atlas-modules").replaceChildren(...cards.map(({ module, count }) => {
      const row = button("module-item", () => {
        selectedModule = selectedModule === module.id ? undefined : module.id;
        renderNavigation();
        renderGraph();
        paintHighlights();
      });
      row.dataset.moduleId = module.id;
      row.setAttribute("aria-pressed", String(selectedModule === module.id));
      const meter = html("span", "heat-row");
      meter.setAttribute("aria-hidden", "true");
      const filled = Math.max(count ? 1 : 0, Math.round(5 * count / greatest));
      for (let index = 0; index < 5; index++) {
        const cell = html("i", "heat-cell");
        cell.dataset.filled = String(index < filled);
        meter.append(cell);
      }
      row.append(
        html("span", "module-name", moduleName(module)),
        html("span", "module-meta", count + " / " + module.paths.length + " 文件有变更"),
        meter,
      );
      return row;
    }));
    if (!cards.length) $("atlas-modules").append(html("p", "empty", "此环节没有功能域记录。"));
    $("atlas-clear-module").hidden = !selectedModule;

    const impact = report.codeGraph.blastRadius.slice().sort((a, b) =>
      a.distance - b.distance || compare(a.symbolId, b.symbolId));
    $("atlas-impact-count").textContent = impact.length ? String(impact.length) : "";
    $("atlas-impact").replaceChildren(...impact.map(item => {
      const node = nodeFor(item.symbolId);
      if (!node) return html("p", "empty monospace", item.symbolId);
      const row = codeButton(node, "impact-item");
      row.append(html("span", "item-meta", item.distance + " 跳上游"));
      return row;
    }));
    if (!impact.length) $("atlas-impact").append(html("p", "empty", "当前差分没有已解析的上游调用方。"));
  }

  function renderInspectorLists() {
    const report = documentData();
    const right = report.behaviorPlane;
    const counts = { detail: "", knowledge: right.bindings.length + right.entrypoints.length + right.deliverables.length,
      alerts: alerts().length };
    for (const tab of $("atlas-inspector-tabs").querySelectorAll("[data-inspector-tab]")) {
      const count = tab.querySelector(".tab-count");
      count.toggleAttribute("data-tab-count", true);
      count.textContent = counts[tab.dataset.inspectorTab];
    }
    $("atlas-alert-count").textContent = alerts().length ? String(alerts().length) : "";
    $("atlas-alert-list").replaceChildren(...alerts().map((item, index) => {
      const row = button("inspector-button", () => select("alert", index));
      row.dataset.alertCode = item.code;
      row.dataset.alertIndex = String(index);
      row.append(html("span", "item-name", ALERT[item.code] ?? item.code), html("span", "item-meta", item.message));
      return row;
    }));
    if (!alerts().length) $("atlas-alert-list").append(html("p", "empty", "当前没有一致性告警。"));

    $("atlas-bindings").replaceChildren(...right.bindings.map(item => {
      const row = html("article", "inspector-item");
      row.append(badge(item.provenance), html("p", "item-name", item.meaning),
        html("p", "item-meta monospace", item.target), html("p", "item-meta", item.plannedLink));
      if (item.evidenceRefs.length) row.append(html("p", "item-meta", "依据 " + item.evidenceRefs.join("、")));
      return row;
    }));
    if (!right.bindings.length) $("atlas-bindings").append(html("p", "empty", "此环节没有语义绑定。"));

    $("atlas-entrypoints").replaceChildren(...right.entrypoints.map(item => {
      const node = nodeFor(item.anchor.symbolId);
      const row = node ? codeButton(node, "inspector-button", item.name) : html("article", "inspector-item");
      if (!node) row.append(html("p", "item-name", item.name), html("p", "item-meta monospace", locationText(item.anchor)));
      row.prepend(badge(item.provenance, undefined, (ENTRY[item.kind] ?? item.kind) + " · " + PROVENANCE[item.provenance]));
      row.append(html("p", "item-meta monospace", item.signature));
      return row;
    }));
    if (!right.entrypoints.length) $("atlas-entrypoints").append(html("p", "empty", "此环节没有新增或修改的入口。"));

    $("atlas-deliverables").replaceChildren(...right.deliverables.map(item => {
      const row = html("article", "inspector-item");
      row.append(badge(item.provenance), html("p", "item-name monospace", item.path));
      row.append(html("p", "item-meta", item.evidenceRef ? item.kind + " · " + item.evidenceRef : item.kind));
      return row;
    }));
    if (!right.deliverables.length) $("atlas-deliverables").append(html("p", "empty", "此环节没有成果记录。"));
  }

  function graphScope() {
    const report = documentData();
    const nodes = codeNodes().slice().sort((a, b) =>
      compare(a.path, b.path) || a.startLine - b.startLine || compare(a.id, b.id));
    const indexed = new Map(nodes.map(node => [node.id, node]));
    const changes = new Set(nodes.filter(node => node.change && node.change !== "unchanged").map(node => node.id));
    const bound = new Set(steps().flatMap(step => step.codeAnchors.map(anchor => anchor.symbolId)));
    const alertLevels = new Map();
    for (const issue of alerts()) {
      const level = issue.code === "stale_verification" ? "stale" : "danger";
      for (const anchor of issue.anchors) {
        if (level === "danger" || !alertLevels.has(anchor.symbolId)) alertLevels.set(anchor.symbolId, level);
      }
    }
    const entries = new Set(report.behaviorPlane.entrypoints.map(entry => entry.anchor.symbolId));
    const seeds = new Set([...bound, ...changes, ...alertLevels.keys()].filter(id => indexed.has(id)));
    if (!seeds.size) for (const id of entries) if (indexed.has(id)) seeds.add(id);

    const outgoing = new Map(nodes.map(node => [node.id, new Set()]));
    const incoming = new Map(nodes.map(node => [node.id, new Set()]));
    const callOutgoing = new Map(nodes.map(node => [node.id, new Set()]));
    const callIncoming = new Map(nodes.map(node => [node.id, new Set()]));
    const calls = new Set(["call", "route", "tool", "jsx"]);
    const relation = report.codeGraph.edges.filter(edge =>
      indexed.has(edge.source) && indexed.has(edge.target) && edge.change !== "removed" && edge.kind !== "export");
    for (const edge of relation) {
      outgoing.get(edge.source).add(edge.target);
      incoming.get(edge.target).add(edge.source);
      if (calls.has(edge.kind)) {
        callOutgoing.get(edge.source).add(edge.target);
        callIncoming.get(edge.target).add(edge.source);
      }
    }

    const privateHelper = node => !node.exported && node.name.startsWith("_") &&
      ["function", "class", "method", "component"].includes(node.kind);
    const impact = new Set(report.codeGraph.blastRadius.map(item => item.symbolId));
    const links = new Set();
    for (const node of nodes) {
      if (seeds.has(node.id)) continue;
      const before = Array.from(incoming.get(node.id)).filter(id => seeds.has(id));
      const after = Array.from(outgoing.get(node.id)).filter(id => seeds.has(id));
      if (after.length && (entries.has(node.id) || impact.has(node.id) && !privateHelper(node) ||
        before.some(previous => after.some(next => previous !== next)))) links.add(node.id);
    }

    const show = new Set(seeds);
    for (const id of links) show.add(id);
    if (graphMode === "neighbors") {
      for (const id of seeds) {
        for (const neighbor of callIncoming.get(id)) show.add(neighbor);
        for (const neighbor of callOutgoing.get(id)) show.add(neighbor);
      }
    }
    if (selection?.type === "symbol" && indexed.has(selection.id)) show.add(selection.id);
    if (selectedModule && graphMode !== "all") {
      const paths = new Set(report.modules.find(module => module.id === selectedModule)?.paths);
      for (const node of nodes) if (paths.has(node.path)) show.add(node.id);
    }

    const activeFiles = new Set(nodes.filter(node => show.has(node.id)).map(node => node.path));
    const helpers = new Map();
    for (const node of nodes) {
      if (graphMode === "all" || seeds.has(node.id) || links.has(node.id) || !activeFiles.has(node.path) || !privateHelper(node)) continue;
      if (!helpers.has(node.path)) helpers.set(node.path, []);
      helpers.get(node.path).push(node);
      if (selection?.type === "symbol" && selection.id === node.id) continue;
      if (expandedHelpers.has(node.path)) show.add(node.id);
      else show.delete(node.id);
    }

    const anchors = bound.size ? bound : seeds;
    function distance(adjacent) {
      const queue = [...anchors].filter(id => indexed.has(id));
      const visited = new Map(queue.map(id => [id, 0]));
      for (let index = 0; index < queue.length; index++) {
        const preceding = queue[index];
        for (const id of adjacent.get(preceding)) {
          if (visited.has(id)) continue;
          visited.set(id, visited.get(preceding) + 1);
          queue.push(id);
        }
      }
      return visited;
    }
    const before = distance(callIncoming);
    const after = distance(callOutgoing);
    function layer(node) {
      if (anchors.has(node.id) || (!bound.size && seeds.has(node.id))) return "anchor";
      const stagesEffect = node.effects.some(effect => ["file_write", "network", "process", "credential_read", "database_write"].includes(effect));
      if (stagesEffect) return "effect";
      const from = before.get(node.id) ?? Infinity, to = after.get(node.id) ?? Infinity;
      if (from !== Infinity && from <= to) return "upstream";
      if (to !== Infinity || Array.from(incoming.get(node.id)).some(id => anchors.has(id))) return "downstream";
      if (Array.from(outgoing.get(node.id)).some(id => anchors.has(id))) return "upstream";
      return seeds.has(node.id) ? "anchor" : "other";
    }

    const files = new Map();
    for (const node of nodes) {
      if (graphMode !== "all" && !show.has(node.id)) continue;
      if (!files.has(node.path)) files.set(node.path, { path: node.path, nodes: [], change: "unchanged" });
      files.get(node.path).nodes.push(node);
    }
    const fileChanges = new Map((report.codeGraph.files ?? []).map(file => [file.path, file.change]));
    const statusPriority = ["modified", "added", "removed"];
    for (const file of files.values()) {
      file.nodes.sort((a, b) => Number(seeds.has(b.id)) - Number(seeds.has(a.id)) || a.startLine - b.startLine || compare(a.id, b.id));
      const layers = new Set(file.nodes.map(layer));
      file.layer = ["anchor", "upstream", "downstream", "effect", "other"].find(name => layers.has(name));
      file.change = fileChanges.get(file.path) ??
        statusPriority.find(status => file.nodes.some(node => node.change === status)) ?? "unchanged";
      file.alert = file.nodes.some(node => alertLevels.get(node.id) === "danger") ? "danger"
        : file.nodes.some(node => alertLevels.get(node.id) === "stale") ? "stale" : undefined;
      const selectedHere = selection?.type === "symbol" && indexed.get(selection.id)?.path === file.path;
      const folded = helpers.get(file.path) ?? [];
      file.helperCount = folded.length - Number(selectedHere && folded.some(node => node.id === selection.id) && !expandedHelpers.has(file.path));
    }
    return { report, files, alertLevels, layer, count: nodes.length };
  }

  const GRAPH_LAYERS = [
    ["upstream", "上游调用方"],
    ["anchor", "业务锚点与变更"],
    ["downstream", "下游实现"],
    ["effect", "有副作用的实现"],
    ["other", "其余结构"],
  ];

  const GRAPH_WIDTH = 838;
  const STEP_WIDTH = 224;
  const STEP_HEIGHT = 106;
  const STEP_GAP = 32;
  const FILE_HEIGHT = 47;
  const FILE_HELPER_HEIGHT = 30;
  const SYMBOL_HEIGHT = 40;
  const SYMBOL_GAP = 5;
  const FILE_GAP = 22;

  function graphLayout(items, scope) {
    const businessTop = 65;
    const upperEnd = businessTop + STEP_HEIGHT + 14;
    const codeStart = upperEnd + 30;
    const lanes = GRAPH_LAYERS.map(([name, label]) => ({
      name, label, files: Array.from(scope.files.values()).filter(file => file.layer === name)
        .sort((a, b) => compare(a.path, b.path)),
    })).filter(lane => lane.files.length);
    const laneGap = 39;
    const cardWidth = lanes.length < 3 ? 290 : 222;
    const columnsWidth = lanes.length * cardWidth + Math.max(0, lanes.length - 1) * laneGap;
    const codeWidth = Math.max(GRAPH_WIDTH, columnsWidth + 74);
    const width = Math.max(codeWidth, 72 + items.length * STEP_WIDTH + Math.max(0, items.length - 1) * STEP_GAP);
    const laneStart = (codeWidth - columnsWidth) / 2;
    const topChannel = codeStart + 44;
    const cardsStart = topChannel + 42;
    const stepsAt = new Map(items.map((item, index) => [item.id, {
      x: 33 + index * (STEP_WIDTH + STEP_GAP), y: businessTop, w: STEP_WIDTH, h: STEP_HEIGHT,
    }]));
    const filesAt = new Map();
    const symbolsAt = new Map();
    const columns = [];
    let bottom = cardsStart;

    for (const [column, lane] of lanes.entries()) {
      const x = laneStart + column * (cardWidth + laneGap);
      let y = cardsStart;
      for (const file of lane.files) {
        const height = FILE_HEIGHT + file.nodes.length * (SYMBOL_HEIGHT + SYMBOL_GAP) +
          (file.helperCount ? FILE_HELPER_HEIGHT : 0) + 7;
        const at = { x, y, w: cardWidth, h: height, column };
        filesAt.set(file.path, at);
        for (const [index, node] of file.nodes.entries()) {
          symbolsAt.set(node.id, {
            x: at.x + 10, y: at.y + FILE_HEIGHT + index * (SYMBOL_HEIGHT + SYMBOL_GAP),
            w: at.w - 26, h: SYMBOL_HEIGHT, file: at,
          });
        }
        y += height + FILE_GAP;
      }
      bottom = Math.max(bottom, y - FILE_GAP);
      columns.push({ ...lane, x, y: topChannel + 12, w: cardWidth, h: y - topChannel - 12 - FILE_GAP });
    }
    return { width, height: Math.max(codeStart + 120, bottom + 25), upperEnd, codeStart,
      topChannel, columns, stepsAt, filesAt, symbolsAt };
  }

  function orthogonal(points) {
    return points.map(([x, y], index) => (index ? " L" : "M") + x + "," + y).join("");
  }

  function sidePort(node, right) {
    const edge = right ? node.x + node.w : node.x;
    const port = right ? node.file.x + node.file.w + 8 : node.file.x - 8;
    return { edge, port, y: node.y + node.h / 2 };
  }

  function codeTrack(from, to, layout, edgeIndex) {
    const y1 = from.y + from.h / 2;
    const y2 = to.y + to.h / 2;
    const right = from.x + from.w;
    if (from === to) {
      return "M" + right + "," + (y1 - 6) + " C" + (right + 17) + "," + (y1 - 16) + " " +
        (right + 17) + "," + (y1 + 16) + " " + right + "," + (y1 + 6);
    }
    if (from.file === to.file) {
      const rail = from.file.x + from.file.w - 7 + edgeIndex % 4;
      return orthogonal([[right, y1], [rail, y1], [rail, y2], [to.x + to.w, y2]]);
    }
    const delta = to.file.column - from.file.column;
    if (delta === 0) {
      const start = sidePort(from, true), finish = sidePort(to, true);
      const rail = start.port + edgeIndex % 4 * 2;
      return orthogonal([[start.edge, start.y], [rail, start.y], [rail, finish.y], [finish.edge, finish.y]]);
    }

    const forward = delta > 0;
    const start = sidePort(from, forward), finish = sidePort(to, !forward);
    if (Math.abs(delta) === 1) {
      const center = (start.port + finish.port) / 2 + (edgeIndex % 5 - 2) * 2;
      return orthogonal([[start.edge, start.y], [center, start.y], [center, finish.y], [finish.edge, finish.y]]);
    }

    const roof = layout.topChannel + edgeIndex % 4 * 2;
    return orthogonal([[start.edge, start.y], [start.port, start.y], [start.port, roof],
      [finish.port, roof], [finish.port, finish.y], [finish.edge, finish.y]]);
  }

  function bindingTrack(from, to, layout, index) {
    const x1 = from.x + from.w / 2, y1 = from.y + from.h;
    const topRail = layout.upperEnd + 9 + index % 4 * 3;
    const finish = sidePort(to, x1 >= to.file.x + to.file.w / 2);
    return orthogonal([[x1, y1], [x1, topRail], [finish.port, topRail],
      [finish.port, finish.y], [finish.edge, finish.y]]);
  }

  function graphEdge(track, kind, endpoint, change, alert) {
    const line = svg("path", { class: "graph-edge", d: track });
    line.dataset.edgeKind = kind;
    if (alert) line.dataset.alertLevel = alert;
    const marker = alert ?? (["sequence", "anchor", "import"].includes(kind) ? kind : "call");
    if (kind !== "export") line.setAttribute("marker-end", "url(#atlas-arrow-" + marker + ")");
    for (const [key, value] of Object.entries(endpoint)) line.dataset[key] = value;
    if (change) line.dataset.edgeChange = change;
    return line;
  }

  function graphControl(item, loc, type, description) {
    const group = svg("g", {
      class: "graph-node graph-" + type, transform: "translate(" + loc.x + " " + loc.y + ")",
      role: "button", tabindex: 0, "aria-label": description,
    });
    group.append(svg("title", {}, description));
    group.append(svg("rect", { class: "graph-node-shape", width: loc.w, height: loc.h, rx: 7 }));
    const activate = () => {
      select(type, item.id);
      if (type === "symbol" && onOpenSource) {
        const target = navigationLocation(item);
        if (target.sha256) void onOpenSource(target);
      }
    };
    group.addEventListener("click", activate);
    group.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      activate();
    });
    return group;
  }

  function graphLabel(value, available, fontSize = 13) {
    let width = 0;
    let text = "";
    for (const char of String(value)) {
      const next = char.codePointAt(0) < 0x100 ? fontSize * .62 : fontSize;
      if (width + next + fontSize * .6 > available) return text + "…";
      width += next;
      text += char;
    }
    return text;
  }

  function graphStep(step, loc, index, bindings) {
    const status = STATUS[step.status] ?? step.status;
    const association = bindings.find(binding =>
      binding.target === step.location || binding.target === step.id ||
      step.codeAnchors.some(anchor => binding.plannedLink === anchor.symbolId));
    const labels = [status, step.receipt ? "实测回执" : "AI 上报"];
    const binding = association ? "AI 绑定 " + association.meaning :
      step.codeAnchors.length ? "AI 绑定 " + step.codeAnchors.length + " 处代码" : "";
    const riskLabels = { read_only: "只读", readonly: "只读" };
    const risk = step.riskTags.map(tag => riskLabels[tag] ?? tag).join(" · ");
    const title = [String(index + 1), step.title, step.location, ...labels, binding, risk].filter(Boolean).join("，");
    const group = graphControl(step, loc, "step", title);
    group.dataset.stepId = step.id;
    group.dataset.status = step.status;
    if (step.status === "stale") group.dataset.alertLevel = "stale";
    if (step.status === "failed") group.dataset.alertLevel = "danger";
    group.append(
      svg("circle", { class: "graph-step-number-shape", cx: 21, cy: 21, r: 10 }),
      svg("text", { class: "graph-step-number", x: 21, y: 25, "text-anchor": "middle" }, index + 1),
      svg("text", { class: "graph-node-name", x: 38, y: 25 }, graphLabel(step.title, loc.w - 47)),
      svg("text", { class: "graph-node-detail", x: 11, y: 44 }, graphLabel(step.location, loc.w - 20, 11)),
      svg("text", { class: "graph-node-state", x: 11, y: 63 }, labels.join(" · ")),
    );
    if (binding) group.append(svg("text", { class: "graph-step-binding", x: 11, y: 80 }, graphLabel(binding, loc.w - 20, 10)));
    if (risk) group.append(svg("text", { class: "graph-step-risk", x: 11, y: binding ? 96 : 80 }, graphLabel(risk, loc.w - 20, 10)));
    return group;
  }

  function graphSymbol(node, loc, scope) {
    const change = node.change ?? "unchanged";
    const alert = scope.alertLevels.get(node.id);
    const kind = NODE_KIND[node.kind] ?? node.kind;
    const name = node.kind === "module" && node.qualifiedName === "<module>"
      ? node.path.split("/").at(-1)
      : node.qualifiedName;
    const title = [name, locationText(node), CHANGE[change], kind, node.effects.join("、")].filter(Boolean).join("，");
    const group = graphControl(node, loc, "symbol", title);
    group.dataset.symbolId = node.id;
    group.dataset.change = change;
    group.dataset.layer = scope.layer(node);
    if (alert) group.dataset.alertLevel = alert;
    const abbreviated = alert || change !== "unchanged";
    group.append(
      svg("text", { class: "graph-node-name", x: 8, y: 17 }, graphLabel(name, loc.w - (abbreviated ? 55 : 16))),
      svg("text", { class: "graph-node-detail", x: 8, y: 32 }, kind + " · 第 " + node.startLine + " 行"),
    );
    if (abbreviated) {
      const text = alert === "stale" ? "待复验" : alert === "danger" ? "告警" : CHANGE[change];
      group.append(svg("text", { class: "graph-badge graph-node-state", x: loc.w - 8, y: 17, "text-anchor": "end" }, text));
    }
    return group;
  }

  function graphFile(file, layout, scope) {
    const loc = layout.filesAt.get(file.path);
    const segments = file.path.split("/");
    const name = segments.pop();
    const folder = segments.join("/") || "项目根目录";
    const group = svg("g", { class: "graph-file" });
    group.dataset.filePath = file.path;
    group.dataset.change = file.change;
    group.dataset.layer = file.layer;
    if (file.alert) group.dataset.alertLevel = file.alert;
    group.append(
      svg("title", {}, file.path + " · " + CHANGE[file.change]),
      svg("rect", { class: "graph-file-shape", x: loc.x, y: loc.y, width: loc.w, height: loc.h, rx: 9 }),
      svg("rect", { class: "graph-change-bar", x: loc.x, y: loc.y + 9, width: 4, height: loc.h - 18, rx: 2 }),
      svg("text", { class: "graph-file-name", x: loc.x + 11, y: loc.y + 21 }, graphLabel(name, loc.w - (file.change !== "unchanged" ? 52 : 24))),
      svg("text", { class: "graph-file-meta", x: loc.x + 11, y: loc.y + 36 }, graphLabel(folder, loc.w - 24, 11)),
      ...file.nodes.map(node => graphSymbol(node, layout.symbolsAt.get(node.id), scope)),
    );
    if (file.change !== "unchanged") group.append(svg("text", {
      class: "graph-badge", x: loc.x + loc.w - 12, y: loc.y + 21, "text-anchor": "end",
    }, CHANGE[file.change]));
    if (file.helperCount) group.append(graphHelper(file, loc));
    return group;
  }

  function graphHelper(file, loc) {
    const expanded = expandedHelpers.has(file.path);
    const y = loc.y + loc.h - 32;
    const label = expanded ? "收起内部辅助函数" : "+" + file.helperCount + " 个内部辅助函数";
    const row = svg("g", {
      class: "graph-helper", role: "button", tabindex: 0, "aria-label": file.path + " · " + label,
      "aria-expanded": String(expanded),
    });
    row.dataset.helperPath = file.path;
    row.append(
      svg("rect", { class: "graph-helper-shape", x: loc.x + 10, y, width: loc.w - 26, height: 24, rx: 5 }),
      svg("text", { class: "graph-helper-label", x: loc.x + 19, y: y + 16 }, label),
    );
    const toggle = () => {
      if (expanded) expandedHelpers.delete(file.path);
      else expandedHelpers.add(file.path);
      const repeatFocus = row === root.activeElement;
      renderGraph();
      paintHighlights();
      if (repeatFocus) Array.from($("atlas-graph").querySelectorAll("[data-helper-path]"))
        .find(item => item.dataset.helperPath === file.path)?.focus();
    };
    row.addEventListener("click", toggle);
    row.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      toggle();
    });
    return row;
  }

  function renderGraph() {
    const map = $("atlas-graph");
    const items = steps();
    const scope = graphScope();
    const layout = graphLayout(items, scope);
    const defs = svg("defs", {});
    for (const kind of ["call", "sequence", "anchor", "import", "stale", "danger"]) {
      const marker = svg("marker", {
        id: "atlas-arrow-" + kind, markerWidth: 7, markerHeight: 7, refX: 6.2, refY: 3.5, orient: "auto",
      });
      marker.append(svg("path", { class: "graph-arrow", "data-edge-kind": kind, d: "M0,0 L7,3.5 L0,7 Z" }));
      defs.append(marker);
    }

    const background = svg("g", { class: "graph-background", "aria-hidden": "true" });
    background.append(
      svg("rect", { class: "graph-band graph-upper", x: 17, y: 12, width: layout.width - 34, height: layout.upperEnd - 12, rx: 11 }),
      svg("text", { class: "graph-lane-title", x: 33, y: 39 }, "业务步骤"),
      svg("text", { class: "graph-lane-note", x: 114, y: 39 }, "AI 上报 · 实测状态单独标注"),
      svg("rect", { class: "graph-band", x: 17, y: layout.codeStart, width: layout.width - 34,
        height: layout.height - layout.codeStart - 8, rx: 11 }),
      svg("text", { class: "graph-lane-title", x: 33, y: layout.codeStart + 29 }, "代码调用链"),
      svg("text", { class: "graph-lane-note", x: 130, y: layout.codeStart + 29 }, "结构实测"),
    );
    for (const column of layout.columns) {
      background.append(
        svg("rect", { class: "graph-layer-background", x: column.x - 5, y: column.y, width: column.w + 10,
          height: column.h + 5, rx: 8, "data-layer": column.name }),
        svg("text", { class: "graph-layer-name", x: column.x + 8, y: column.y + 19 }, column.label),
        svg("text", { class: "graph-layer-meta", x: column.x + column.w - 8, y: column.y + 19,
          "text-anchor": "end" }, column.files.length + " 个文件"),
      );
    }

    const nodeGroup = svg("g", { class: "graph-nodes" });
    const tracks = svg("g", { class: "graph-tracks", "pointer-events": "none", "aria-hidden": "true" });
    let trackIndex = 0;
    for (const [index, step] of items.entries()) {
      const loc = layout.stepsAt.get(step.id);
      const previous = items[index - 1];
      if (previous) {
        const from = layout.stepsAt.get(previous.id);
        const frontier = from.y + from.h / 2;
        tracks.append(graphEdge(orthogonal([[from.x + from.w, frontier], [loc.x, frontier]]), "sequence",
          { fromStep: previous.id, toStep: step.id }));
      }
      for (const anchor of step.codeAnchors) {
        const target = layout.symbolsAt.get(anchor.symbolId);
        const alert = scope.alertLevels.get(anchor.symbolId) ?? (step.status === "stale" ? "stale" : undefined);
        if (target) tracks.append(graphEdge(bindingTrack(loc, target, layout, trackIndex++), "anchor",
          { fromStep: step.id, toSymbol: anchor.symbolId }, undefined, alert));
      }
      nodeGroup.append(graphStep(step, loc, index, scope.report.behaviorPlane.bindings));
    }
    for (const path of layout.filesAt.keys()) nodeGroup.append(graphFile(scope.files.get(path), layout, scope));
    const renderedEdges = new Set();
    const edges = scope.report.codeGraph.edges.slice().sort((a, b) =>
      compare(a.source, b.source) || compare(a.target, b.target) || compare(a.kind, b.kind) ||
      Number(a.change === "removed") - Number(b.change === "removed") || compare(a.path, b.path) || a.line - b.line);
    for (const edge of edges) {
      const from = layout.symbolsAt.get(edge.source), to = layout.symbolsAt.get(edge.target);
      const key = JSON.stringify([edge.source, edge.target, edge.kind]);
      if (!from || !to || renderedEdges.has(key) || edge.kind === "export" && graphMode !== "all") continue;
      renderedEdges.add(key);
      const left = scope.alertLevels.get(edge.source), right = scope.alertLevels.get(edge.target);
      const alert = left === "danger" || right === "danger" ? "danger" : left ?? right;
      tracks.append(graphEdge(codeTrack(from, to, layout, trackIndex++), edge.kind,
        { fromSymbol: edge.source, toSymbol: edge.target }, edge.change, alert));
    }

    map.replaceChildren(defs, background, nodeGroup, tracks);
    if (!items.length) map.append(svg("text", { class: "graph-empty", x: 33, y: 88 }, "此环节没有业务步骤。"));
    if (!scope.files.size) map.append(svg("text", { class: "graph-empty", x: 33, y: layout.codeStart + 60 },
      "此视图没有关联的代码节点。"));
    setGraphBounds(layout.width, layout.height);
    const visible = layout.symbolsAt.size;
    $("atlas-map-summary").textContent = items.length + " 个业务步骤 · " + visible + " / " + scope.count + " 个代码节点";
  }

  function paintHighlights() {
    const codeId = selection?.type === "symbol" ? selection.id : undefined;
    const stepId = selection?.type === "step" ? selection.id : undefined;
    const issue = selection?.type === "alert" ? alertFor(selection.id) : undefined;
    const anchors = new Set(issue?.anchors.map(item => item.symbolId));
    const linkedSteps = new Set(codeId ? steps().filter(step => step.codeAnchors.some(anchor => anchor.symbolId === codeId)).map(step => step.id) : []);
    const linkedSymbols = new Set(stepId ? stepFor(stepId).codeAnchors.map(anchor => anchor.symbolId) : []);
    const modulePaths = new Set(selectedModule ? documentData().modules.find(module => module.id === selectedModule)?.paths : []);
    const paths = new Map(codeNodes().map(node => [node.id, node.path]));
    const map = $("atlas-graph");
    const tracks = [...map.querySelectorAll(".graph-edge")];
    const focus = hover ?? selection;
    const focusStep = focus?.type === "step" ? focus.id : undefined;
    const focusAlert = focus?.type === "alert" ? alertFor(focus.id) : undefined;
    const seeds = new Set(focus?.type === "symbol" ? [focus.id]
      : (focusAlert?.anchors ?? (focusStep ? stepFor(focusStep)?.codeAnchors : []) ?? []).map(anchor => anchor.symbolId));
    const visibleSymbols = new Set(seeds);
    const visibleSteps = new Set(focusStep ? [focusStep] : []);
    const activeTracks = new Set();

    for (const edge of tracks) {
      const { fromStep, toStep, fromSymbol, toSymbol, edgeChange } = edge.dataset;
      if (edgeChange === "removed") continue;
      if (fromSymbol && toSymbol && (seeds.has(fromSymbol) || seeds.has(toSymbol))) {
        visibleSymbols.add(fromSymbol);
        visibleSymbols.add(toSymbol);
        activeTracks.add(edge);
      } else if (fromStep && toSymbol && (fromStep === focusStep || seeds.has(toSymbol))) {
        visibleSteps.add(fromStep);
        activeTracks.add(edge);
      } else if (fromStep && toStep && (fromStep === focusStep || toStep === focusStep)) {
        visibleSteps.add(fromStep);
        visibleSteps.add(toStep);
        activeTracks.add(edge);
      }
    }

    const visiblePaths = new Set([...visibleSymbols].map(id => paths.get(id)));
    for (const file of map.querySelectorAll("[data-file-path]")) {
      file.dataset.dimmed = String(Boolean(focus && !visiblePaths.has(file.dataset.filePath)));
    }
    for (const node of map.querySelectorAll(".graph-node, [data-helper-path]")) {
      const { symbolId, stepId: businessId, helperPath } = node.dataset;
      node.dataset.selected = String((!!codeId && symbolId === codeId) || (!!stepId && businessId === stepId));
      node.dataset.linked = String(linkedSymbols.has(symbolId) || linkedSteps.has(businessId));
      node.dataset.highlight = anchors.has(symbolId) ? "alert" : "";
      const focused = visibleSymbols.has(symbolId) || visibleSteps.has(businessId) ||
        Boolean(helperPath && visiblePaths.has(helperPath));
      node.dataset.dimmed = String(Boolean(focus && !focused));
      node.dataset.active = String(Boolean(focus && focused));
      node.dataset.filtered = String(Boolean(selectedModule && symbolId && !modulePaths.has(paths.get(symbolId)) &&
        !anchors.has(symbolId) && !linkedSymbols.has(symbolId) && symbolId !== codeId));
      if (!helperPath) node.setAttribute("aria-pressed", node.dataset.selected);
    }
    for (const edge of tracks) {
      const { fromSymbol, toSymbol } = edge.dataset;
      edge.dataset.active = String(activeTracks.has(edge));
      edge.dataset.dimmed = String(Boolean(focus && !activeTracks.has(edge)));
      edge.dataset.highlight = anchors.has(fromSymbol) || anchors.has(toSymbol) ? "alert" : "";
    }
    for (const control of root.querySelectorAll("[data-focus-symbol], [data-focus-step], [data-alert-index]")) {
      const { focusSymbol, focusStep, alertIndex } = control.dataset;
      control.setAttribute("aria-pressed", String(Boolean(
        (codeId && focusSymbol === codeId) || (stepId && focusStep === stepId) ||
        (issue && Number(alertIndex) === selection.id),
      )));
      if (alertIndex !== undefined) {
        control.dataset.dimmed = String(Boolean(focusAlert && Number(alertIndex) !== focus.id));
      }
    }
  }

  function focusTarget(target) {
    const row = target?.closest?.("[data-symbol-id], [data-step-id], [data-alert-index]");
    if (!row) return undefined;
    if (row.dataset.symbolId !== undefined) return { type: "symbol", id: row.dataset.symbolId };
    if (row.dataset.stepId !== undefined) return { type: "step", id: row.dataset.stepId };
    return { type: "alert", id: Number(row.dataset.alertIndex) };
  }

  function setHover(target) {
    const next = focusTarget(target);
    if (next?.type === hover?.type && next?.id === hover?.id) return;
    hover = next;
    if (active) paintHighlights();
  }

  function anchorButton(anchor) {
    const node = nodeFor(anchor.symbolId);
    if (!node) return html("p", "item-meta monospace", locationText(anchor) + " · 当前环节未索引");
    const row = codeButton(node, "inspector-button", locationText(anchor));
    row.title = anchor.symbolId;
    return row;
  }

  function renderDetail() {
    const detail = $("atlas-detail");
    detail.replaceChildren();
    sourceRequest?.abort();
    sourceRequest = undefined;
    const count = $("atlas-inspector-tabs").querySelector('[data-inspector-tab="detail"] .tab-count');
    count.textContent = selection?.type === "symbol" ? "1" : String(selection?.type === "step"
      ? stepFor(selection.id).codeAnchors.length : selection?.type === "alert" ? alertFor(selection.id).anchors.length : 0);
    if (!selection) {
      detail.append(html("h2", "", "节点详情"), html("p", "empty", "选择步骤、代码节点或告警，查看对应位置和依据。"));
      return;
    }
    if (selection.type === "step") {
      const step = stepFor(selection.id);
      detail.append(
        badge(step.provenance), html("h3", "", step.title),
        html("p", "monospace", step.location),
        badge(step.receipt?.provenance ?? step.provenance, step.status, STATUS[step.status] ?? step.status),
      );
      if (step.status === "stale") {
        detail.append(html("p", "stale-note", "代码已变更，旧回执保留，等待复验。"));
      }
      if (step.receipt) {
        detail.append(html("p", "item-meta", "实测回执 " + step.receipt.evidenceRef));
        if (onOpenReceipt) {
          const target = { frameId: active.id, stepId: step.id, receipt: step.receipt };
          detail.append(navigationButton("查看实测回执", "receipt", () => void onOpenReceipt(target)));
        }
      }
      const links = html("div", "detail-related");
      if (step.codeAnchors.length) links.append(...step.codeAnchors.map(anchorButton));
      else links.append(html("p", "empty", "这个步骤尚未绑定代码。"));
      detail.append(links);
      paintHighlights();
      return;
    }
    if (selection.type === "alert") {
      const issue = alertFor(selection.id);
      detail.append(html("h2", "", "告警定位"), html("h3", "", ALERT[issue.code] ?? issue.code),
        html("p", "", issue.message));
      const links = html("div", "detail-related");
      links.append(...issue.anchors.map(anchorButton));
      detail.append(links);
      paintHighlights();
      return;
    }

    const selected = nodeFor(selection.id);
    const title = selected.kind === "module" ? selected.path.split("/").at(-1) : selected.qualifiedName;
    const link = html("p", "monospace source-path", locationText(selected));
    link.dataset.sourcePath = selected.path;
    link.title = link.textContent;
    detail.append(badge("structure"), html("h3", "", title), link);
    const target = navigationLocation(selected);
    if (onOpenSource || onOpenDiff) {
      const actions = html("div", "detail-actions");
      if (onOpenSource && target.sha256) {
        actions.append(navigationButton("在工作间打开源码", "source", () => void onOpenSource(target)));
      }
      if (onOpenDiff && (!canOpenDiff || canOpenDiff(target))) {
        actions.append(navigationButton("查看累计差异", "diff", () => void onOpenDiff(target)));
      }
      if (actions.childNodes.length) detail.append(actions);
    }
    if (selected.signature) detail.append(html("p", "item-meta monospace", selected.signature));
    const related = steps().filter(step => step.codeAnchors.some(anchor => anchor.symbolId === selected.id));
    if (related.length) {
      const links = html("div", "detail-related");
      links.append(html("p", "item-meta", "关联业务步骤"), ...related.map(stepButton));
      detail.append(links);
    }
    paintHighlights();
    if (!loadSource) return;
    const status = html("p", "item-meta", "正在读取对应的源码片段…");
    detail.append(status);
    const controller = new AbortController();
    sourceRequest = controller;
    const { signal } = controller;
    void Promise.resolve().then(() => {
      signal.throwIfAborted();
      return loadSource({ frameId: target.frameId, symbolId: target.symbolId, signal });
    }).then(source => {
      if (signal.aborted) return;
      if (typeof source.text !== "string") throw new Error("unavailable");
      link.textContent = locationText(source);
      link.title = link.textContent;
      const snippet = html("pre", "source-code", source.text);
      snippet.dataset.sourcePath = selected.path;
      status.replaceWith(snippet);
    }).catch(() => {
      if (signal.aborted) return;
      status.textContent = "源码片段不可用，仍可按上方路径和行号定位。";
    });
  }

  function navigationLocation(node) {
    const file = documentData().codeGraph.files?.find(row => row.path === node.path);
    return {
      frameId: active.id, symbolId: node.id, path: node.path, line: node.startLine, endLine: node.endLine,
      sha256: node.change === "removed" || file?.change === "removed" ? undefined : file?.fingerprint,
      change: node.change ?? file?.change,
    };
  }

  function navigationButton(label, type, action) {
    const control = button("ghost-button atlas-host-action", action);
    control.dataset.atlasAction = type;
    control.textContent = label;
    return control;
  }

  function graphItem(type, id) {
    const key = type === "step" ? "stepId" : "symbolId";
    const selector = type === "step" ? "[data-step-id]" : "[data-symbol-id]";
    return [...$("atlas-graph").querySelectorAll(selector)].find(node => node.dataset[key] === id);
  }

  function viewportSize() {
    const graph = $("atlas-graph");
    return { width: Math.max(1, graph.clientWidth), height: Math.max(1, graph.clientHeight) };
  }

  function drawCamera() {
    const { width, height } = viewportSize();
    $("atlas-graph").setAttribute("viewBox",
      [camera.x, camera.y, width / camera.scale, height / camera.scale].map(value => value.toFixed(3)).join(" "));
    $("atlas-zoom").textContent = Math.round(camera.scale * 100) + "%";
  }

  function placeCamera(mode) {
    const size = viewportSize();
    const fit = Math.min(1, size.width / (graphBounds.width + 32), size.height / (graphBounds.height + 32));
    const scale = mode === "fit" ? fit : Math.max(fit, 0.75);
    // Reset starts at the business lane. Fit centers the entire drawing when it fits.
    camera = { x: Math.min(-12, (graphBounds.width - size.width / scale) / 2),
      y: mode === "fit" ? Math.min(-12, (graphBounds.height - size.height / scale) / 2) : -12,
      scale, mode };
    drawCamera();
  }

  function setGraphBounds(width, height) {
    graphBounds = { width, height };
    if (camera.mode === "manual") drawCamera();
    else placeCamera(camera.mode);
  }

  function focusGraphItem(type, id) {
    const symbol = type === "alert" ? alertFor(id)?.anchors[0]?.symbolId : id;
    const item = graphItem(type, symbol);
    if (!item) return;
    const graph = $("atlas-graph");
    const matrix = graph.getScreenCTM();
    if (!matrix) return;
    const bounds = item.getBoundingClientRect(), viewport = graph.getBoundingClientRect();
    if (bounds.left >= viewport.left + 6 && bounds.right <= viewport.right - 6 &&
        bounds.top >= viewport.top + 6 && bounds.bottom <= viewport.bottom - 6) return;
    const center = new DOMPoint((bounds.left + bounds.right) / 2, (bounds.top + bounds.bottom) / 2)
      .matrixTransform(matrix.inverse());
    const size = viewportSize();
    camera = { ...camera, mode: "manual", x: center.x - size.width / camera.scale / 2,
      y: center.y - size.height / camera.scale / 2 };
    drawCamera();
  }

  function setupCanvas() {
    const surface = $("atlas-graph-scroll");
    let drag;
    let suppressClick = false;
    surface.addEventListener("pointerdown", event => {
      if (!event.isPrimary || (event.button !== 0 && event.button !== 1)) return;
      if (event.button === 1) event.preventDefault();
      suppressClick = false;
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY, originX: camera.x, originY: camera.y, moved: false };
    });
    surface.addEventListener("pointermove", event => {
      if (!drag || drag.id !== event.pointerId) return;
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
      if (!drag.moved) {
        if (Math.hypot(dx, dy) < 5) return;
        drag.moved = true;
        suppressClick = true;
        setHover(undefined);
        surface.dataset.panning = "true";
        surface.setPointerCapture(event.pointerId);
      }
      camera = { ...camera, mode: "manual", x: drag.originX - dx / camera.scale, y: drag.originY - dy / camera.scale };
      drawCamera();
    });
    const endDrag = event => {
      if (!drag || drag.id !== event.pointerId) return;
      drag = undefined;
      delete surface.dataset.panning;
      if (surface.hasPointerCapture(event.pointerId)) surface.releasePointerCapture(event.pointerId);
    };
    surface.addEventListener("pointerup", endDrag);
    surface.addEventListener("pointercancel", endDrag);
    surface.addEventListener("lostpointercapture", endDrag);
    surface.addEventListener("pointerleave", event => { if (!drag?.moved) endDrag(event); });
    surface.addEventListener("click", event => {
      if (!suppressClick || !event.detail) return;
      suppressClick = false;
      event.stopPropagation();
    }, true);
    surface.addEventListener("wheel", event => {
      if (!active || !event.deltaY) return;
      event.preventDefault();
      const rect = $("atlas-graph").getBoundingClientRect();
      const multiplier = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rect.height : 1;
      const before = camera.scale;
      const minimum = Math.min(0.2, before);
      const scale = Math.max(minimum, Math.min(2.5, before * Math.exp(-event.deltaY * multiplier * 0.0018)));
      const offsetX = event.clientX - rect.left, offsetY = event.clientY - rect.top;
      camera = { scale, mode: "manual", x: camera.x + offsetX / before - offsetX / scale,
        y: camera.y + offsetY / before - offsetY / scale };
      drawCamera();
    }, { passive: false });
    $("atlas-fit").addEventListener("click", () => placeCamera("fit"));
    $("atlas-reset").addEventListener("click", () => placeCamera("default"));
    const resize = new ResizeObserver(() => {
      if (!active) return;
      if (camera.mode === "manual") drawCamera();
      else placeCamera(camera.mode);
    });
    resize.observe(surface);
    return () => resize.disconnect();
  }

  function renderFrame() {
    const report = documentData();
    $("atlas-frame-title").textContent = active.label;
    $("atlas-revision").textContent = revisionShort(report.scope.baseRevision) + " → " + revisionShort(report.scope.headRevision);
    renderTimeline();
    renderNavigation();
    renderInspectorLists();
    renderGraph();
    paintHighlights();
    renderDetail();
  }

  $("atlas-clear-module").addEventListener("click", () => {
    selectedModule = undefined;
    renderNavigation();
    renderGraph();
    paintHighlights();
  });
  $("atlas-mode").addEventListener("click", event => {
    const mode = event.target.closest("[data-graph-mode]")?.dataset.graphMode;
    if (!active || !mode || mode === graphMode) return;
    graphMode = mode;
    expandedHelpers.clear();
    hover = undefined;
    camera.mode = "default";
    for (const control of $("atlas-mode").querySelectorAll("[data-graph-mode]")) {
      control.setAttribute("aria-pressed", String(control.dataset.graphMode === graphMode));
    }
    renderGraph();
    paintHighlights();
  });

  const inspectorTabs = $("atlas-inspector-tabs");
  inspectorTabs.addEventListener("click", event => {
    const tab = event.target.closest("[data-inspector-tab]");
    if (tab) inspectorTab(tab.dataset.inspectorTab);
  });
  inspectorTabs.addEventListener("keydown", event => {
    const tabs = [...inspectorTabs.querySelectorAll("[data-inspector-tab]")];
    const index = tabs.indexOf(event.target);
    if (index < 0) return;
    const offsets = { ArrowLeft: -1, ArrowRight: 1 };
    if (!(event.key in offsets) && event.key !== "Home" && event.key !== "End") return;
    event.preventDefault();
    const target = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
      : (index + offsets[event.key] + tabs.length) % tabs.length;
    inspectorTab(tabs[target].dataset.inspectorTab, true);
  });
  for (const surface of [$("atlas-graph"), $("atlas-alert-list")]) {
    surface.addEventListener("pointerover", event => {
      if (!$("atlas-graph-scroll").dataset.panning) setHover(event.target);
    });
    surface.addEventListener("pointerout", event => setHover(event.relatedTarget));
    surface.addEventListener("focusin", event => setHover(event.target));
    surface.addEventListener("focusout", event => setHover(event.relatedTarget));
  }
  disconnectCanvas = setupCanvas();

  root.querySelector(".skip-link").addEventListener("click", event => {
    event.preventDefault();
    $("atlas-workspace").tabIndex = -1;
    $("atlas-workspace").focus();
  });

  function resetSelection() {
    selection = undefined;
    selectedModule = undefined;
    pinnedFrame = undefined;
    expandedHelpers.clear();
    hover = undefined;
    graphMode = "core";
    camera = { x: 0, y: 0, scale: 1, mode: "default" };
    for (const control of $("atlas-mode").querySelectorAll("[data-graph-mode]")) {
      control.setAttribute("aria-pressed", String(control.dataset.graphMode === graphMode));
    }
    inspectorTab("detail");
  }

  function setNotice(message, error = false) {
    if (destroyed) return;
    sourceRequest?.abort();
    sourceRequest = undefined;
    active = undefined;
    frames = [];
    resetSelection();
    $("atlas-project").textContent = "项目图谱";
    $("atlas-revision").textContent = "";
    for (const id of ["atlas-timeline", "atlas-graph", "atlas-modules", "atlas-impact", "atlas-detail",
      "atlas-alert-list", "atlas-bindings", "atlas-entrypoints", "atlas-deliverables"]) {
      $(id).replaceChildren();
    }
    $("atlas-workspace").hidden = true;
    showNotice(message, error);
  }

  function setView(next) {
    if (destroyed) return;
    if (!Array.isArray(next.timeline) || !next.timeline.every(fullDocument)) throw new Error("invalid document");
    if (displayedRun !== next.runId) {
      resetSelection();
      displayedRun = next.runId;
      active = undefined;
    }
    if (!next.timeline.length) {
      setNotice(next.notice || "此运行暂时没有可回放的图谱环节。");
      return;
    }
    frames = next.timeline;
    $("atlas-project").textContent = next.projectName || "项目图谱";
    $("atlas-workspace").hidden = false;
    $("atlas-notice").hidden = true;
    const pinned = frames.find(frame => frame.id === pinnedFrame);
    const first = !active || active.document.scope.projectRoot !== frames[0].document.scope.projectRoot;
    setFrame(pinned?.id ?? frames.find(frame => frame.id === next.activeId)?.id ?? frames.at(-1).id);
    if (first && alerts().length) inspectorTab("alerts");
  }

  function destroy() {
    if (destroyed) return;
    setNotice("");
    destroyed = true;
    disconnectCanvas();
    if (embedded) {
      root.replaceChildren();
      root.adoptedStyleSheets = root.adoptedStyleSheets.filter(sheet => sheet !== style);
    }
  }

  if (view) setView(view);
  return { setView, setNotice, destroy };
}

if (document.documentElement.hasAttribute("data-atlas-standalone")) {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const credential = fragment.get("token"), runId = fragment.get("run");
  async function get(path, params, signal) {
    const url = new URL(path, location.origin);
    url.search = new URLSearchParams(params).toString();
    const response = await fetch(url, {
      method: "GET", headers: { Authorization: "Bearer " + credential },
      cache: "no-store", redirect: "error", credentials: "omit", signal,
    });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  }
  const viewer = mountAtlasViewer({
    root: document,
    loadSource: ({ frameId, symbolId, signal }) =>
      get("/api/source", { runId, frame: frameId, symbol: symbolId }, signal),
  });
  if (!credential || !runId) viewer.setNotice("请通过 Atlas 生成的授权链接打开此视图。", true);
  else void get("/api/view", { runId }).then(viewer.setView).catch(error =>
    viewer.setNotice(error.message === "401" || error.message === "403"
      ? "此链接无权查看该运行。请从 Atlas 重新打开。"
      : "无法加载项目图谱。请检查本地 Atlas 服务后重试。", true));
}
