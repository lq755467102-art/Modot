// Exercise confirmed archive deletion in the real desktop, using isolated fixture data.
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const {Driver, wait} = require("./electron_cdp.cjs");

const source = path.resolve(process.env.MODOT_ARCHIVE_SOURCE || path.join(__dirname, ".."));
const threads = "/api/v2/conversations/threads";
const archive = '[data-setting-item="archive"]';
const confirmation = '[role="dialog"][aria-label="永久删除会话"]';
const home = ".new-conversation-home";
const selected = 'JSON.parse(localStorage.getItem("workbench-v2-conversation-selected") || "null")';
const prompt = "独立归档验收的私有历史";
const reply = "归档验收的本地夹具答复";
const model = "archive-local-fixture";
const getJson = filename => JSON.parse(fs.readFileSync(filename, "utf8"));
const element = selector => "document.querySelector(" + JSON.stringify(selector) + ")";
const row = id => archive + ' [data-archived-id="' + id + '"]';

function mountOffscreen() {
  const {app, BrowserWindow, dialog} = require("electron");
  const observed = {electron: process.versions.electron, windows: [], shown: 0, dialogs: 0};
  for (const method of ["show", "showInactive"]) {
    BrowserWindow.prototype[method] = () => { observed.shown++; throw Error("Unexpected visible test window"); };
  }
  for (const method of ["showOpenDialog", "showOpenDialogSync", "showSaveDialog", "showSaveDialogSync",
                        "showMessageBox", "showMessageBoxSync", "showErrorBox"]) {
    dialog[method] = () => { observed.dialogs++; throw Error("Unexpected native test dialog"); };
  }
  app.on("browser-window-created", (_, win) => {
    observed.windows.push({visible: win.isVisible(), offscreen: win.webContents.isOffscreen()});
  });
  app.on("will-quit", () => fs.writeFileSync(
    path.join(process.env.MODOT_ARCHIVE_OUTPUT, "offscreen.json"), JSON.stringify(observed),
  ));
  const main = path.join(source, "desktop", "main.js");
  const compile = Module.prototype._compile;
  Module.prototype._compile = function(code, filename) {
    if (filename === main) {
      const marker = "webPreferences: {";
      assert.ok(code.includes(marker));
      code = code.replace(marker, marker + "\n      offscreen: true,");
    }
    return compile.call(this, code, filename);
  };
  require(main);
}

async function startProvider() {
  const requests = [];
  const server = http.createServer(async (req, res) => {
    res.setHeader("Content-Type", "application/json");
    if (req.url === "/v1/models") {
      res.end(JSON.stringify({data: [{id: model}]}));
      return;
    }
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const packet = JSON.parse(raw);
    requests.push({route: req.url, hasPrompt: JSON.stringify(packet.messages).includes(prompt)});
    const choices = [{index: 0, finish_reason: "stop"}];
    if (packet.stream) {
      res.setHeader("Content-Type", "text/event-stream");
      choices[0].delta = {content: reply};
      res.end("data: " + JSON.stringify({model, choices}) + "\n\ndata: [DONE]\n\n");
    } else {
      choices[0].message = {role: "assistant", content: reply};
      res.end(JSON.stringify({model, choices}));
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {server, requests, endpoint: "http://127.0.0.1:" + server.address().port + "/v1"};
}

async function exercise(driver, out, data, python, report) {
  async function api(route, body, status = 200) {
    const result = await driver.request(route, body);
    assert.equal(result.status, status, route + " returned " + JSON.stringify(result));
    return result.body;
  }
  async function ui(expression, reason) {
    try {
      return await wait(() => driver.evaluate(expression), 15000);
    } catch (error) {
      throw Error(reason, {cause: error});
    }
  }
  async function click(selector, label) {
    const target = label
      ? "Array.from(document.querySelectorAll(" + JSON.stringify(selector + " button") +
        ")).find(button => button.textContent.trim() === " + JSON.stringify(label) + ")"
      : element(selector);
    await ui(`(${target})?.checkVisibility() && !(${target}).disabled`, label || selector);
    await driver.evaluate(`(${target}).click()`);
  }
  const settingsTrigger = ".application-settings-trigger";
  const openStorage = async () => {
    await click(settingsTrigger);
    await click("#tab-storage");
  };
  const closeSettings = async () => {
    await click(".focused-settings > .tool-title", "返回");
    await ui("!" + element(".focused-settings"), "Close the application settings");
  };

  await driver.evaluate("window.workbench.displayLanguage('zh-CN')");
  await driver.page.call("Page.reload");
  await ui("document.documentElement.lang === 'zh-CN'", "Load Chinese UI");

  const original = path.join(out, "archive-project");
  const originalFile = path.join(original, "sample.txt");
  fs.mkdirSync(original);
  fs.writeFileSync(originalFile, "project source contents", "utf8");
  const project = await api("/api/v2/projects", {path: original, confirm: true});
  const target = await api(threads, {title: "待删除的归档会话", projectId: project.id});
  const retained = await api(threads, {title: "需要保留的归档会话", projectId: project.id});
  const unselected = await api(threads, {title: "待删除的另一条归档会话", projectId: project.id});
  const route = threads + "/" + target.id;
  const retainedRoute = threads + "/" + retained.id;
  const encoded = Buffer.from(fs.readFileSync(originalFile)).toString("base64");
  const imported = await api(route + "/attachments", {name: "sample.txt", data: encoded});
  const otherImport = await api(retainedRoute + "/attachments", {name: "sample.txt", data: encoded});
  const dataRegistry = path.join(data, "runs", "workbench", "registry.json");
  const registry = getJson(dataRegistry);
  const workspace = registry.threads[target.id].workspaceId;
  const privateDirectory = registry.workspaces[workspace].path;
  const targetRun = path.join(data, "runs", target.id);
  const retainedRun = path.join(data, "runs", retained.id);
  const importedFile = path.join(imported.path, imported.file);
  const otherFile = path.join(otherImport.path, otherImport.file);
  const events = path.join(targetRun, "events.jsonl");
  await api(route + "/send", {text: prompt});
  await wait(async () => fs.existsSync(events) && fs.readFileSync(events, "utf8").includes(reply) &&
    (await api(route + "/progress")).runtime.active === false, 30000);
  await api(route + "/archive", {archived: true});
  await api(retainedRoute + "/archive", {archived: true});
  await api(threads + "/" + unselected.id + "/archive", {archived: true});

  await click(".sidebar-list-menu > summary");
  await click(".sidebar-list-menu .archive-filter");
  const threadButton = '[data-conversation-id="' + target.id + '"] > button';
  const projectToggle = '[data-project-group="' + project.id + '"] .sidebar-project-toggle';
  await ui(element(projectToggle) + "?.checkVisibility()", "Show the project in the archive sidebar");
  if (!await driver.evaluate(element(threadButton) + "?.checkVisibility()")) await click(projectToggle);
  await click(threadButton);
  await ui(selected + " === " + JSON.stringify(target.id), "Open the target as the current archived conversation");
  await openStorage();
  await ui(element(row(unselected.id)) + "?.checkVisibility()", "Show the archive that is not currently selected");
  await click(row(unselected.id), "删除");
  await click(confirmation, "确认删除");
  await ui("!" + element(row(unselected.id)), "Remove the non-current archive");
  await closeSettings();
  await ui(element(threadButton) + '?.getAttribute("aria-current") === "page"',
    "Deleting another archive preserves the current selection");
  await ui(element(".conversation-reading") + "?.textContent.includes(" + JSON.stringify(reply) + ")",
    "The current archive still shows its original reply");
  assert.equal(await driver.evaluate(selected), target.id);
  report.cases.push("Deleting another archived chat preserves the selected conversation and its reply");

  await openStorage();
  await ui(element(row(target.id)) + "?.checkVisibility()", "Show target inside the archive settings");
  await ui(element(row(retained.id)) + "?.checkVisibility()", "Show sibling inside the archive settings");
  await click(row(target.id), "删除");
  await ui(element(confirmation) + "?.textContent.includes(" + JSON.stringify(target.title) + ")",
    "The confirmation identifies the exact target");
  await click(confirmation, "取消");
  await ui("!" + element(confirmation), "Close cancelled confirmation");
  assert.equal(await driver.evaluate(selected), target.id);
  assert.ok(fs.existsSync(events) && fs.existsSync(privateDirectory) && fs.existsSync(importedFile));
  assert.ok((await api(threads)).threads.some(item => item.id === target.id && item.archived));
  report.cases.push("Archive settings identify one target and cancellation leaves its history, files and row intact");

  const blocked = await api(route + "/delete", {confirm: false}, 400);
  assert.equal(blocked.code, "confirmation");
  report.cases.push("Backend requires explicit confirmation before removing any data");

  const runtime = path.join(targetRun, "runtime.json");
  const previousRuntime = fs.readFileSync(runtime);
  const identity = execFileSync(python, [
    "-B", "-c", "import sys; from loop.runtime import identity; print(identity(int(sys.argv[1])))", String(process.pid),
  ], {cwd: source, windowsHide: true, encoding: "utf8"}).trim();
  assert.ok(identity && identity !== "None" && identity !== "unknown");
  const live = {...JSON.parse(previousRuntime), pid: process.pid, identity, state: "running"};
  fs.writeFileSync(runtime, JSON.stringify(live));
  try {
    const active = await api(route + "/delete", {confirm: true}, 409);
    assert.equal(active.code, "active_run");
    assert.ok(fs.existsSync(events) && fs.existsSync(importedFile));
  } finally {
    fs.writeFileSync(runtime, previousRuntime);
  }
  report.cases.push("Backend rejects an archived chat with a verifiably live runtime identity");

  await click(row(target.id), "删除");
  await click(confirmation, "确认删除");
  await ui("!" + element(row(target.id)), "Remove the exact archived row after confirmation");
  await ui(element(archive) + "?.textContent.includes(" + JSON.stringify("已删除「" + target.title + "」。") + ")",
    "Report the completed deletion");
  assert.ok(!fs.existsSync(targetRun) && !fs.existsSync(privateDirectory) && !fs.existsSync(imported.path));
  assert.equal(getJson(dataRegistry).threads[target.id], undefined);
  assert.equal(getJson(dataRegistry).workspaces[workspace], undefined);
  assert.ok(fs.existsSync(retainedRun));
  assert.equal(fs.readFileSync(otherFile, "utf8"), "project source contents");
  assert.equal(fs.readFileSync(originalFile, "utf8"), "project source contents");
  assert.equal((await api("/api/v2/projects/" + project.id)).id, project.id);
  assert.deepEqual((await api(threads)).threads.map(item => item.id), [retained.id]);
  await api(route + "/delete", {confirm: true}, 404);
  report.cases.push("Confirmed deletion removes only the target registration, private session and imported copy");

  await closeSettings();
  await ui("!" + element(threadButton), "Remove the deleted conversation from the sidebar");
  await ui(element(home) + "?.checkVisibility()", "Return to the new-conversation home after deleting the open archive");
  await ui(`!${selected}`, "Clear the persisted selection of the deleted chat");
  report.cases.push("Deleting the selected archived chat clears the selection and returns to the new-conversation home");
  await driver.page.call("Page.reload");
  await ui(element(home) + "?.checkVisibility()", "Stay on the new-conversation home after reload");
  assert.ok(!await driver.evaluate(selected), "Reload must not restore a deleted chat");
  await openStorage();
  await ui(element(row(retained.id)) + "?.checkVisibility()", "Show retained archive after reload");
  assert.equal(await driver.evaluate("!!" + element(row(target.id))), false);
  report.cases.push("Reload keeps the home selection and the retained archive");
  return retained.id;
}

async function run() {
  const out = fs.mkdtempSync(path.join(os.tmpdir(), "modot-archive-delete-"));
  const data = path.join(out, "data");
  const report = {out, source, cases: [], passed: false};
  const python = require(path.join(source, "desktop", "find-python.cjs")).findPython()?.exe;
  assert.ok(python, "Set HARNESS_PYTHON to an installed runtime");
  const provider = await startProvider();
  const driver = new Driver({
    out, entry: __filename,
    exe: process.env.HARNESS_ELECTRON || path.join(source, "desktop/node_modules/electron/dist/electron.exe"),
    env: {
      HARNESS_DATA: data, HARNESS_UI: "v2", HARNESS_PYTHON: python, HARNESS_GIT: process.env.HARNESS_GIT,
      HARNESS_BASE_URL: provider.endpoint, HARNESS_MODEL: model, HARNESS_API_KEY: "fixture-local",
      HARNESS_CTX: "131072", HARNESS_MAXTOK: "1024", PYTHONUTF8: "1", PYTHONDONTWRITEBYTECODE: "1",
      MODOT_ARCHIVE_SOURCE: source, MODOT_ARCHIVE_OUTPUT: out,
    },
  });
  try {
    await driver.start();
    const retainedId = await exercise(driver, out, data, python, report);
    await driver.close();
    const offscreenReport = path.join(out, "offscreen.json");
    report.offscreen = getJson(offscreenReport);

    await driver.start();
    await wait(() => driver.evaluate(element(home) + "?.checkVisibility() && !" + selected), 15000);
    const reopened = await driver.request(threads);
    assert.equal(reopened.status, 200);
    assert.deepEqual(reopened.body.threads.map(item => item.id), [retainedId]);
    await driver.close();
    report.reopenedOffscreen = getJson(offscreenReport);
    report.cases.push("Reopening Electron with the same profile keeps the home selection and retained archive");

    for (const observed of [report.offscreen, report.reopenedOffscreen]) {
      assert.ok(observed.windows.length);
      assert.ok(observed.windows.every(win => win.offscreen && !win.visible));
      assert.equal(observed.dialogs + observed.shown, 0);
    }
    assert.deepEqual(provider.requests, [{route: "/v1/chat/completions", hasPrompt: true}]);
    report.cases.push("Electron remains offscreen with one local fixture completion and zero native dialogs");
    report.passed = true;
  } catch (error) {
    report.error = error.stack;
    console.error(error);
    process.exitCode = 1;
  } finally {
    await driver.abort();
    await new Promise(resolve => {
      provider.server.close(resolve);
      provider.server.closeAllConnections();
    });
    report.modelRequests = provider.requests;
    const result = path.join(out, "result.json");
    fs.writeFileSync(result, JSON.stringify(report, null, 2));
    for (const item of report.cases) console.log("PASS " + item);
    console.log(result);
  }
}

if (process.versions.electron && process.type === "browser") mountOffscreen();
else run().catch(error => { console.error(error); process.exitCode = 1; });
