"use strict";

const { app, BrowserWindow } = require("electron");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const input = process.argv.find(value => value.startsWith("--atlas-config="))?.slice("--atlas-config=".length);
const { url, profile, view } = JSON.parse(fs.readFileSync(input, "utf8"));
const sourceRoot = path.join(__dirname, "..", "atlas-ui");
const html = fs.readFileSync(path.join(sourceRoot, "index.html"), "utf8");
const css = fs.readFileSync(path.join(sourceRoot, "styles.css"), "utf8");

app.setPath("userData", profile);
app.disableHardwareAcceleration();

app.whenReady().then(async () => {
  const window = new BrowserWindow({
    width: 1100, height: 800, show: false,
    webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true, offscreen: true },
  });
  await window.loadURL(url);
  const result = await window.webContents.executeJavaScript("(" + (async ({ html, css, view }) => {
    const { mountAtlasViewer } = await import("./atlas.js");
    const draft = document.querySelector("#draft");
    draft.focus();
    const host = document.querySelector("#host-a");
    host.style.width = "810px";
    host.style.height = "630px";
    const root = host.attachShadow({ mode: "open" });
    const sibling = document.querySelector("#host-b").attachShadow({ mode: "open" });
    const events = [];
    const pending = [];
    const deferred = query => new Promise(resolve => pending.push({ resolve, query }));
    const record = action => value => events.push([action, value]);
    const a = mountAtlasViewer({
      root, html, css, view, loadSource: deferred,
      onOpenSource: record("source"), onOpenDiff: record("diff"),
      onOpenReceipt: record("receipt"), canOpenDiff: value => value.path === "workflow.py",
    });
    const b = mountAtlasViewer({ root: sibling, html, css, view: { ...view, runId: "B", projectName: "B" } });
    const focused = document.activeElement === draft;
    await new Promise(resolve => setTimeout(resolve, 100));
    const idle = pending.length === 0 && document.activeElement === draft;
    const ship = '[data-symbol-id="workflow.py#ship"]';
    const click = (scope, selector) => scope.querySelector(selector).dispatchEvent(new MouseEvent("click", { bubbles: true }));
    const flush = async () => {
      await Promise.resolve();
      await Promise.resolve();
    };

    click(root, ship);
    await flush();
    click(root, '[data-atlas-action="diff"]');
    click(root, '[data-step-id="ship"]');
    click(root, '[data-atlas-action="receipt"]');
    const firstRequestCanceled = pending[0].query.signal.aborted;
    const siblingIndependent = !sibling.querySelector(ship).getAttribute("aria-pressed").includes("true")
      && sibling.querySelector("#atlas-project").textContent === "B";
    const hostIndependent = document.querySelector("#atlas-detail").textContent === "宿主自己的节点";
    const styled = getComputedStyle(root.querySelector(".atlas-embedded")).display === "grid";
    const noIframe = !root.querySelector("iframe");
    const inspectorWidth = root.querySelector(".inspector").getBoundingClientRect().width;
    const measuredNarrowInspector = inspectorWidth >= 210 && inspectorWidth <= 246;
    const narrowInspectorTabsFit = [...root.querySelectorAll("[data-inspector-tab]")].every(tab => {
      const label = document.createRange();
      label.selectNodeContents(tab.firstChild);
      const text = label.getBoundingClientRect(), badge = tab.querySelector(".tab-count").getBoundingClientRect();
      const bounds = tab.getBoundingClientRect();
      const inside = rect => rect.left >= bounds.left - .5 && rect.right <= bounds.right + .5 &&
        rect.top >= bounds.top - .5 && rect.bottom <= bounds.bottom + .5;
      return text.width > 0 && badge.width > 0 && inside(text) && inside(badge) &&
        (text.right <= badge.left || text.bottom <= badge.top);
    });

    const later = { ...view, activeId: "changed" };
    a.setView(later);
    const followNewFrame = root.querySelector('[data-frame-id="changed"]').getAttribute("aria-selected") === "true"
      && root.querySelector('[data-step-id="ship"]').dataset.status === "stale";
    click(root, '[data-frame-id="check"]');
    a.setView({ ...later });
    const pinned = root.querySelector('[data-frame-id="check"]').getAttribute("aria-selected") === "true";
    const key = name => root.activeElement.dispatchEvent(new KeyboardEvent("keydown", {
      key: name, bubbles: true, cancelable: true, composed: true,
    }));
    root.querySelector('[data-frame-id="check"]').focus();
    key("ArrowRight");
    const keyboardStage = root.activeElement.dataset.frameId === "changed" &&
      root.activeElement.getAttribute("aria-selected") === "true";
    key("Home");
    const keyboardHome = root.activeElement.dataset.frameId === "check" &&
      root.activeElement.getAttribute("aria-selected") === "true";
    root.querySelector(ship).focus();
    key("Enter");
    await flush();
    const beforeDestroy = pending.at(-1);
    a.destroy();
    const destroyed = beforeDestroy.query.signal.aborted && root.childNodes.length === 0 && root.adoptedStyleSheets.length === 0;
    const c = mountAtlasViewer({
      root, html, css, view: { ...view, runId: "A-return", projectName: "返回图谱" },
    });
    for (const pendingSource of pending) {
      pendingSource.resolve({ path: "workflow.py", startLine: 1, endLine: 2, text: "OLD SESSION" });
    }
    await flush();
    const cleanRemount = !root.textContent.includes("OLD SESSION") &&
      root.querySelector("#atlas-project").textContent === "返回图谱" &&
      root.querySelector(ship).getAttribute("aria-pressed") === "false";
    c.setView({ runId: "absent", projectName: "", timeline: [], activeId: "", notice: "没有 Git 基线" });
    const emptyNotice = root.querySelector("#atlas-notice").textContent === "没有 Git 基线" &&
      root.querySelector("#atlas-workspace").hidden && !root.querySelector(ship);
    c.destroy();
    b.destroy();
    return {
      focused, idle, hostIndependent, siblingIndependent, styled, noIframe, firstRequestCanceled, followNewFrame, pinned,
      keyboardStage, keyboardHome, measuredNarrowInspector, narrowInspectorTabsFit,
      destroyed, cleanRemount, emptyNotice, draft: draft.value, events,
    };
  }).toString() + ")(" + JSON.stringify({ html, css, view }) + ")");
  const { events, draft, ...passed } = result;
  for (const [name, pass] of Object.entries(passed)) assert.equal(pass, true, name);
  assert.equal(draft, "需要保留的草稿");
  assert.deepEqual(events.map(([action]) => action), ["source", "diff", "receipt", "source"]);
  assert.deepEqual(events[0][1], {
    frameId: "check", symbolId: "workflow.py#ship", path: "workflow.py", line: 1, endLine: 2,
    sha256: "8".repeat(64), change: "unchanged",
  });
  assert.equal(events[1][1].frameId, "check");
  assert.equal(events[2][1].stepId, "ship");
  assert.equal(events[2][1].receipt.evidenceRef, "check-1");
  assert.equal(window.isVisible(), false);
  window.destroy();
  console.log("ATLAS_EMBEDDED_SMOKE=PASS");
  app.exit(0);
}).catch(error => {
  console.error(error.stack);
  app.exit(1);
});
