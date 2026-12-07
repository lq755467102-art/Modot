"use strict";

const { app, BrowserWindow } = require("electron");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const options = new Map(process.argv.slice(2).map(value => {
  const separator = value.indexOf("=");
  return [value.slice(0, separator), value.slice(separator + 1)];
}));
const url = options.get("--atlas-url");
const profile = options.get("--atlas-profile");
const captureFile = options.get("--atlas-capture");
const scale = options.get("--atlas-scale");
if (profile) app.setPath("userData", path.resolve(profile));
if (scale) app.commandLine.appendSwitch("force-device-scale-factor", scale);
app.disableHardwareAcceleration();

const sleep = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const requiredOrigin = new URL(url).origin;
const graph = "#atlas-graph ";
const ship = graph + '[data-symbol-id="workflow.py#ship"]';
const reserve = graph + '[data-symbol-id="quota.py#reserve"]';
const prepare = graph + '[data-symbol-id="workflow.py#_prepare_label"]';
const cache = graph + '[data-symbol-id="quota.py#_read_cache"]';
const moduleNode = graph + '[data-symbol-id="workflow.py#<module>"]';
const unrelated = graph + '[data-symbol-id="unrelated0.py#helper"]';
const stepNode = graph + "[data-step-id=ship]";
const mode = name => "#atlas-mode [data-graph-mode=" + name + "]";
const tab = name => "#atlas-inspector-tabs [data-inspector-tab=" + name + "]";

app.whenReady().then(async () => {
  const window = new BrowserWindow({
    show: false, useContentSize: true,
    width: Number(options.get("--atlas-width") ?? 1440),
    height: Number(options.get("--atlas-height") ?? 990),
    webPreferences: {
      nodeIntegration: false, contextIsolation: true, sandbox: true, offscreen: true,
      backgroundThrottling: false,
    },
  });
  const evaluate = script => window.webContents.executeJavaScript(script);
  const query = selector => "document.querySelector(" + JSON.stringify(selector) + ")";
  const click = selector => evaluate(query(selector) + ".dispatchEvent(new MouseEvent('click',{bubbles:true}))");
  const text = selector => evaluate(query(selector) + ".textContent.trim()");
  const attribute = (selector, name) => evaluate(query(selector) + ".getAttribute(" + JSON.stringify(name) + ")");
  const present = selector => evaluate("!!" + query(selector));
  const box = () => evaluate("document.querySelector('#atlas-graph').getAttribute('viewBox').split(/[ ,]+/).map(Number)");
  const count = selector => evaluate("document.querySelectorAll(" + JSON.stringify(selector) + ").length");
  const pointer = (selector, event) => evaluate(query(selector) + ".dispatchEvent(new PointerEvent(" +
    JSON.stringify(event) + ",{pointerType:'mouse',bubbles:true}))");
  const wait = async (script, message) => {
    for (let attempt = 0; attempt < 120; attempt++) {
      if (await evaluate(script)) return;
      await sleep(40);
    }
    throw new Error(message);
  };

  const requests = [];
  const cspViolations = [];
  window.webContents.session.webRequest.onBeforeRequest((details, callback) => {
    requests.push(details.url);
    callback({ cancel: new URL(details.url).origin !== requiredOrigin });
  });
  window.webContents.on("console-message", event => {
    if (/content security policy|violat.*directive/i.test(event.message)) cspViolations.push(event.message);
  });

  await window.loadURL(url);
  await wait("!document.getElementById('atlas-workspace').hidden", "Atlas did not render the authorized view");
  if (captureFile) {
    await sleep(180);
    const image = await new Promise((resolve, reject) => {
      const deadline = setTimeout(() => reject(new Error("The hidden viewer did not paint")), 4000);
      window.webContents.once("paint", (_event, _dirty, image) => {
        clearTimeout(deadline);
        resolve(image);
      });
      window.webContents.invalidate();
    });
    fs.writeFileSync(captureFile, image.toPNG());
    const snapshot = await evaluate("JSON.stringify({project:document.getElementById('atlas-project').textContent," +
      "stages:document.querySelectorAll('[data-frame-id]').length," +
      "visibleSymbols:document.querySelectorAll('#atlas-graph [data-symbol-id]').length," +
      "steps:Array.from(document.querySelectorAll('#atlas-graph [data-step-id]'), row=>row.dataset.status)})");
    console.log(snapshot);
    assert.equal(window.isVisible(), false);
    return;
  }

  assert.equal(await text("#atlas-project"), "发货图谱 <纯文本>");
  assert.equal(await attribute("[data-frame-id=check]", "aria-selected"), "true");
  assert.match(await text("[data-frame-id=check]"), /#0?1/);
  assert.match(await text("[data-frame-id=changed]"), /#0?2/);
  assert.match(await text("[data-frame-id=check] [data-timeline-delta]"), /扫描 53 文件.*实测通过/);
  assert.match(await text("[data-frame-id=changed] [data-timeline-delta]"), /改 1 文件.*1 过期/);

  assert.equal(await attribute(tab("detail"), "aria-selected"), "true");
  assert.equal(await text(tab("knowledge") + " [data-tab-count]"), "3");
  assert.equal(await text(tab("alerts") + " [data-tab-count]"), "0");
  await click(tab("knowledge"));
  assert.equal(await attribute(tab("knowledge"), "aria-selected"), "true");
  assert.equal(await present('[data-inspector-panel=knowledge]:not([hidden])'), true);
  assert.match(await text("[data-inspector-panel=knowledge]"), /发货按钮/);
  assert.match(await text("[data-inspector-panel=knowledge]"), /POST \/dispatch/);
  assert.match(await text("[data-inspector-panel=knowledge]"), /verification\.txt/);
  await click(tab("detail"));

  assert.equal(await attribute(mode("core"), "aria-pressed"), "true");
  assert.equal(await present(ship), true);
  assert.equal(await present(reserve), false);
  assert.equal(await present(prepare), false);
  assert.equal(await present(cache), false);
  assert.equal(await present(unrelated), false);

  await click(mode("neighbors"));
  assert.equal(await attribute(mode("neighbors"), "aria-pressed"), "true");
  assert.equal(await present(reserve), true);
  assert.equal(await present(moduleNode), true);
  assert.equal(await present(prepare), false);
  assert.equal(await present(cache), false);
  assert.equal(await present(unrelated), false);
  assert.equal(await present(graph + '[data-symbol-id="unrelated49.py#helper"]'), false);
  assert.equal(await text(moduleNode + " .graph-node-name"), "workflow.py");
  for (const [file, expectedLayer] of [["workflow.py", "anchor"], ["entry.py", "upstream"], ["quota.py", "downstream"]]) {
    const group = graph + '[data-file-path="' + file + '"]';
    assert.equal(await count(group), 1);
    assert.equal(await attribute(group, "data-layer"), expectedLayer);
  }
  assert.equal(await count(graph + '[data-file-path="workflow.py"] [data-symbol-id]'), 2);
  const folded = graph + '[data-helper-path="workflow.py"]';
  await click(folded);
  assert.equal(await present(prepare), true);
  await click(folded);
  assert.equal(await present(prepare), false);

  await click(mode("all"));
  assert.equal(await attribute(mode("all"), "aria-pressed"), "true");
  assert.equal(await count(graph + "[data-symbol-id]"), 56);
  assert.equal(await present(cache), true);
  assert.equal(await present(unrelated), true);
  await pointer(ship, "pointerover");
  assert.equal(await attribute(ship, "data-active"), "true");
  assert.equal(await attribute(reserve, "data-active"), "true");
  assert.equal(await attribute(reserve, "data-dimmed"), "false");
  assert.equal(await attribute(unrelated, "data-dimmed"), "true");
  assert.equal(await attribute(graph + '[data-from-symbol="workflow.py#ship"][data-to-symbol="quota.py#reserve"]',
    "data-active"), "true");
  assert.equal(await attribute(graph + '[data-from-symbol="quota.py#reserve"][data-to-symbol="quota.py#_read_cache"]',
    "data-dimmed"), "true");
  await pointer(ship, "pointerout");
  assert.notEqual(await attribute(unrelated, "data-dimmed"), "true");
  await click(ship);
  assert.equal(await attribute(reserve, "data-active"), "true");
  assert.equal(await attribute(unrelated, "data-dimmed"), "true");
  await click(mode("neighbors"));

  await click(stepNode);
  assert.equal(await attribute(ship, "data-linked"), "true");
  assert.match(await text("#atlas-detail"), /实测回执/);

  await click(ship);
  await wait("!!document.querySelector('pre[data-source-path=\"workflow.py\"]')", "source excerpt did not arrive");
  assert.equal(await attribute(stepNode, "data-linked"), "true");
  assert.equal(await text('pre[data-source-path="workflow.py"]'), "def ship():\n    return '<svg onload=fixture>'");
  assert.equal(await present('pre[data-source-path="workflow.py"] svg'), false);

  await click("[data-module-id=dispatch]");
  assert.equal(await attribute("[data-module-id=dispatch]", "aria-pressed"), "true");
  assert.equal(await attribute(reserve, "data-filtered"), "true");
  await click("#atlas-clear-module");
  assert.equal(await attribute("[data-module-id=dispatch]", "aria-pressed"), "false");

  await click("#atlas-fit");
  const fitted = await box();
  assert.equal(fitted.length, 4);
  assert.ok(fitted.every(Number.isFinite) && fitted[2] > 0 && fitted[3] > 0);
  const blankPoint = await evaluate("(() => {" +
    "const rect = document.querySelector('#atlas-graph-scroll').getBoundingClientRect();" +
    "for (let y = Math.ceil(rect.top) + 24; y < rect.bottom - 56; y += 24) {" +
    "for (let x = Math.ceil(rect.left) + 24; x < rect.right - 100; x += 24) {" +
    "const target = document.elementFromPoint(x, y);" +
    "if (target?.closest('#atlas-graph-scroll') && !target.closest('.graph-node,[role=button],button')) return {x,y};" +
    "}} return null; })()");
  assert.ok(blankPoint, "no open drag surface inside the graph viewport");
  const send = fields => window.webContents.sendInputEvent(fields);
  const movedPoint = { x: blankPoint.x + 64, y: blankPoint.y + 40 };
  send({ type: "mouseMove", ...blankPoint });
  send({ type: "mouseDown", ...blankPoint, button: "left", clickCount: 1 });
  await sleep(60);
  for (let i = 1; i <= 4; i++) {
    send({ type: "mouseMove", x: blankPoint.x + i * 16, y: blankPoint.y + i * 10, modifiers: ["leftButtonDown"] });
    await sleep(30);
  }
  send({ type: "mouseUp", ...movedPoint, button: "left", clickCount: 1 });
  await wait("document.querySelector('#atlas-graph').viewBox.baseVal.x !== " + fitted[0], "mouse drag did not pan");
  const panned = await box();
  assert.equal(panned[2], fitted[2]);
  assert.equal(panned[3], fitted[3]);
  assert.notEqual(panned[1], fitted[1]);

  const oldZoom = await text("#atlas-zoom");
  send({ type: "mouseWheel", ...blankPoint, deltaX: 0, deltaY: 120, canScroll: true });
  await wait("document.querySelector('#atlas-graph').viewBox.baseVal.width < " + panned[2], "mouse wheel did not zoom");
  assert.notEqual(await text("#atlas-zoom"), oldZoom);
  await click("#atlas-fit");
  assert.deepEqual(await box(), fitted);
  await click("#atlas-reset");
  const reset = await box();
  send({ type: "mouseWheel", ...blankPoint, deltaX: 0, deltaY: 120, canScroll: true });
  await wait("document.querySelector('#atlas-graph').viewBox.baseVal.width < " + reset[2], "reset viewport did not zoom");
  await click("#atlas-reset");
  assert.deepEqual(await box(), reset);

  await click(tab("knowledge"));
  await click('#atlas-entrypoints [data-focus-symbol="workflow.py#ship"]');
  assert.equal(await attribute(tab("detail"), "aria-selected"), "true");
  assert.equal(await attribute(ship, "data-selected"), "true");
  await click("[data-frame-id=changed]");
  assert.equal(await attribute("[data-frame-id=changed]", "aria-selected"), "true");
  await wait(query(stepNode) + ".dataset.status === 'stale'", "stale stage not shown");
  assert.equal(await attribute(ship, "data-change"), "modified");
  assert.equal(await attribute(graph + '[data-file-path="workflow.py"]', "data-change"), "modified");
  await wait("document.getElementById('atlas-detail').textContent.includes('源码片段不可用')",
    "blocked source excerpt did not fall back to its locator");
  assert.equal(await text("#atlas-detail [data-source-path]"), "workflow.py:4–5");

  assert.equal(await text(tab("alerts") + " [data-tab-count]"), "1");
  await click(tab("alerts"));
  assert.equal(await attribute(tab("alerts"), "aria-selected"), "true");
  assert.equal(await present("[data-inspector-panel=alerts]:not([hidden])"), true);
  await click("[data-alert-code=stale_verification]");
  assert.equal(await attribute(tab("detail"), "aria-selected"), "true");
  assert.equal(await attribute(ship, "data-highlight"), "alert");
  assert.match(await text("#atlas-detail"), /验证已过期/);
  await click(stepNode);
  assert.match(await text("#atlas-detail"), /旧回执保留，等待复验/);
  await click(mode("core"));
  assert.equal(await present(unrelated), false);
  assert.equal(await present(ship), true);
  assert.equal(await count("script:not([src]), style, [style]"), 0);

  const denied = new URL(url);
  denied.searchParams.set("reload", "denied");
  denied.hash = "token=fixture-invalid&run=fixture-1";
  await window.loadURL(denied.toString());
  await wait("document.getElementById('atlas-notice').hasAttribute('data-error')", "invalid token was not rejected");
  assert.match(await text("#atlas-notice"), /无权查看/);
  assert.ok(requests.some(entry => new URL(entry).pathname === "/api/view"), "network inspection did not capture API requests");
  assert.deepEqual(requests.filter(entry => new URL(entry).origin !== requiredOrigin), []);
  assert.deepEqual(cspViolations, []);
  assert.equal(window.isVisible(), false);
  console.log("ATLAS_ELECTRON_SMOKE=PASS");
}).then(() => app.exit(0), error => {
  console.error(error?.stack ?? error);
  app.exit(1);
});
