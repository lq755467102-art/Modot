/* Exercise the native Workroom Atlas through the hidden source desktop and a
 * real local backend. The loopback Provider supplies deterministic tool calls. */
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { Driver, wait, sleep } = require("./electron_cdp.cjs");

const source = path.resolve(__dirname, "..");
const threads = "/api/v2/conversations/threads";
const names = { a: "Atlas 甲 · 实测", b: "Atlas 乙 · 无 Git", c: "Atlas 丙 · 纯 Rust" };
const selector = "test_atlas_math.AtlasTests.test_add";
const marker = "ATLAS_NATIVE_CHECK_COMPLETE";
const stepTitle = "核对加法实际通过";
const original = "# Atlas source fixture\n\ndef atlas_add_alpha(a, b):\n    return a - b\n";
const corrected = original.replace("a - b", "a + b");
const q = JSON.stringify;

if (process.type === "browser") {
  installGuard(process.env.MODOT_ATLAS_GUARD);
  require("../desktop/main.js");
} else {
  run().catch(error => { console.error(error.stack); process.exitCode = 1; });
}

function installGuard(file) {
  const Module = require("node:module");
  const {app, BrowserWindow, dialog, ipcMain} = require("electron");
  const report = { electron: process.versions.electron, windows: [], shown: [], dialogs: [], atlasRequests: [], evidenceRequests: [] };
  const save = () => fs.writeFileSync(file, JSON.stringify(report, null, 2));
  for (const method of ["show", "showInactive"]) {
    BrowserWindow.prototype[method] = function () {
      report.shown.push(method);
      throw Error("Offscreen test attempted to show a window");
    };
  }
  for (const method of ["showOpenDialog", "showOpenDialogSync", "showSaveDialog", "showSaveDialogSync",
                        "showMessageBox", "showMessageBoxSync", "showErrorBox"]) {
    dialog[method] = function () {
      report.dialogs.push(method);
      throw Error("Offscreen test attempted to open a native dialog");
    };
  }
  app.on("browser-window-created", (_, win) => {
    report.windows.push({visible: win.isVisible(), offscreen: win.webContents.isOffscreen()});
    win.on("show", () => { report.shown.push("show event"); win.hide(); });
    save();
  });
  const main = path.join(source, "desktop", "main.js");
  const compile = Module.prototype._compile;
  Module.prototype._compile = function (code, filename) {
    if (filename === main) {
      const marker = "webPreferences: {";
      assert.ok(code.includes(marker));
      code = code.replace(marker, marker + "\n      offscreen: true,");
    }
    return compile.call(this, code, filename);
  };
  const handle = ipcMain.handle.bind(ipcMain);
  ipcMain.handle = (method, callback) => handle(method, method !== "workbench:request" ? callback : async (event, args) => {
    const route = String(args?.path ?? "");
    const result = await callback(event, args);
    const item = { path: route, status: result?.status };
    if (/\/atlas-preview(?:\?|$)/.test(route)) report.atlasRequests.push(item);
    if (/\/evidence\//.test(route)) report.evidenceRequests.push(item);
    if (report.atlasRequests.length || report.evidenceRequests.length) save();
    return result;
  });
  app.on("will-quit", save);
  process.on("exit", save);
}

function localProvider(python) {
  const model = "atlas-local-fixture";
  const received = [];
  const problems = [];
  let resource;
  function choice(res, delta, finish) {
    res.writeHead(200, {"Content-Type":"text/event-stream"});
    res.end("data: " + JSON.stringify({
      id: "atlas-fixture-" + received.length, model,
      choices: [{index: 0, delta, finish_reason: finish}],
    }) + "\n\ndata: [DONE]\n\n");
  }
  const server = http.createServer(async (req, res) => {
    try {
      if (req.method === "GET") {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ data: [{ id: model, context_window: 262144, max_output_tokens: 1024 }] }));
        return;
      }
      const buffers = [];
      for await (const chunk of req) buffers.push(chunk);
      const request = JSON.parse(Buffer.concat(buffers).toString("utf8"));
      if (!request.stream) {
        received.push("writeback-summary");
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({id:"atlas-writeback",model,
          choices:[{index:0,message:{role:"assistant",
            content:"项目改动已写回，指定的 unittest 已通过。\n\n" + marker},finish_reason:"stop"}]}));
        return;
      }
      const tools = (request.tools || []).map(tool => tool.function?.name);
      const receipts = (request.messages || []).filter(message => message.role === "tool")
        .map(message => {
          try { return JSON.parse(message.content); } catch { return {}; }
        });
      const last = receipts.at(-1);
      const tool = (name, args) => {
        assert.ok(tools.includes(name), "Model packet did not publish " + name);
        received.push(name);
        choice(res, {tool_calls: [{index:0, id:"atlas-fixture-" + received.length, type:"function",
                                  function:{name, arguments:JSON.stringify(args)}}]}, "tool_calls");
      };
      assert.ok(resource, "No fixture conversation owns the Provider call");
      if (received.length === 0 && !tools.includes("atlas_annotation_plan"))
        return tool("use_tool_group", {group:"workspace"});
      assert.ok(!tools.includes("record_atlas_observation"), "The retired Atlas writer must not be in the model packet");
      if (!received.includes("inspect_code"))
        return tool("inspect_code", {resource_id:resource, relative_path:"calc.py"});
      if (!received.includes("write_project_file")) {
        assert.ok(last?.ok && last?.revision, "Inspect must return its exact file revision");
        return tool("write_project_file", {resource_id:resource, relative_path:"calc.py",
                                         text:corrected, expected_revision:last.revision});
      }
      if (!received.includes("run_project_check")) {
        assert.notEqual(last?.ok, false, "The code write must succeed: " + JSON.stringify(last));
        return tool("run_project_check", {resource_id:resource, purpose:"acceptance", await_result:true,
                                         scope_reason:stepTitle,
                                         argv:[python, "-B", "-m", "unittest", "-v", selector]});
      }
      assert.ok(received.length < 20, "Fixture received unexpected repeated final-answer requests");
      received.push("reply");
      choice(res, {content: marker}, "stop");
    } catch (error) {
      problems.push(error.message);
      if (!res.headersSent) res.writeHead(400, {"Content-Type":"application/json"});
      res.end(JSON.stringify({error: {message: error.message}}));
    }
  });
  return {server, model, received, problems, setResource: id => { resource = id; }};
}

function setupFiles(out, git) {
  const roots = Object.fromEntries(["a", "b", "c"].map(key => [key, path.join(out, "checkout-" + key)]));
  for (const root of Object.values(roots)) fs.mkdirSync(root);
  const target = path.join(roots.a, "calc.py");
  fs.writeFileSync(target, original);
  fs.writeFileSync(path.join(roots.a, "test_atlas_math.py"), [
    "import unittest", "from calc import atlas_add_alpha", "",
    "class AtlasTests(unittest.TestCase):",
    "    def test_add(self):",
    "        self.assertEqual(atlas_add_alpha(1, 2), 3)", "",
  ].join("\n"));
  const runGit = (...args) => execFileSync(git, ["-C", roots.a, ...args], {
    windowsHide:true, encoding:"utf8",
    env:Object.fromEntries(Object.entries(process.env).filter(([name]) => !name.startsWith("GIT_CONFIG_"))),
  });
  runGit("init", "-b", "master");
  runGit("-c", "user.name=Atlas Fixture", "-c", "user.email=atlas@fixture.invalid", "add", ".");
  runGit("-c", "user.name=Atlas Fixture", "-c", "user.email=atlas@fixture.invalid", "commit", "-m", "baseline");
  fs.writeFileSync(path.join(roots.b, "other.py"), "def atlas_beta_only():\n    return 2\n");
  fs.writeFileSync(path.join(roots.c, "main.rs"), "fn main() { println!(\"Only Rust here\"); }\n");
  return {roots, target};
}

async function run() {
  const python = process.env.HARNESS_PYTHON;
  const git = process.env.HARNESS_GIT;
  assert.ok(python && git, "Set HARNESS_PYTHON and HARNESS_GIT to the existing bundled runtimes");
  const out = fs.mkdtempSync(path.join(process.env.MODOT_ATLAS_TEST_OUTPUT || os.tmpdir(), "native-atlas-ui-"));
  const guard = path.join(out, "offscreen.json");
  const output = path.join(out, "result.json");
  const report = {passed:false, cases:[], fixtureProvider:null};
  const fixture = fs.mkdtempSync(path.join(os.tmpdir(), "modot-atlas-projects-"));
  report.fixture = fixture;
  const {roots, target} = setupFiles(fixture, git);
  const provider = localProvider(python);
  await new Promise(resolve => provider.server.listen(0, "127.0.0.1", resolve));
  const driver = new Driver({
    exe: process.env.MODOT_ATLAS_ELECTRON || require(path.join(source, "desktop", "node_modules", "electron")),
    out, entry:__filename,
    env:{
      MODOT_ATLAS_GUARD:guard,
      HARNESS_DATA:path.join(out, "data"),
      HARNESS_INDEX_DIR:path.join(out, "index"),
      MODOT_ATLAS_SHARED_CACHE:path.join(out, "shared-cache"),
      HARNESS_TEST_ROOT:out,
      HARNESS_PYTHON:python,
      HARNESS_GIT:git,
      HARNESS_SANDBOX_PYTHON_ROOT:process.env.HARNESS_SANDBOX_PYTHON_ROOT || path.dirname(python),
      HARNESS_BASE_URL:"http://127.0.0.1:" + provider.server.address().port + "/v1",
      HARNESS_MODEL:provider.model, HARNESS_API_KEY:"fixture", HARNESS_MAXTOK:"1024",
      PYTHONUTF8:"1", PYTHONDONTWRITEBYTECODE:"1",
    },
  });
  const js = expression => driver.evaluate(expression);
  const node = selector => "document.querySelector(" + q(selector) + ")";
  const host = node("[data-workroom-atlas]");
  const viewer = node("[data-modot-atlas-preview]");
  const atlas = selector => viewer + "?.shadowRoot?.querySelector(" + q(selector) + ")";
  const button = "[data-workroom-atlas-open]";
  const input = node("#agent-composer");
  const cm = node(".workroom-text-editor .cm-content") + "?.cmTile?.root?.view";
  const visible = expression => "(" + expression + ")?.checkVisibility()";
  async function expect(expression, message, timeout = 15000) {
    try {
      return await wait(() => js(expression), timeout);
    } catch (error) {
      const diagnostic = await js("(()=>{const root=" + host + ";return {title:document.title," +
        "workroom:document.querySelector('.project-workroom')?.innerText.slice(0,1000)," +
        "atlas:(" + viewer + ")?.shadowRoot?.textContent.slice(-1300) ?? root?.textContent.slice(0,1300)}})()").catch(() => ({}));
      throw Error(message + "\n" + JSON.stringify(diagnostic), {cause:error});
    }
  }
  async function click(expression, message = "Click control") {
    await expect(visible(expression) + " && !(" + expression + ")?.disabled", message);
    await js("(()=>{const element=" + expression + ";if(typeof element.click==='function')element.click();" +
      "else element.dispatchEvent(new MouseEvent('click',{bubbles:true,composed:true}));})()");
  }
  async function api(route, body) {
    const response = await driver.request(route, body);
    assert.equal(response.status, 200, route + " " + JSON.stringify(response.body).slice(0, 1000));
    return response.body;
  }
  async function check(name, operation) {
    try { report.cases.push({name, passed:true, detail:await operation()}); }
    catch (error) { report.cases.push({name, passed:false, error:error.message}); throw error; }
  }
  async function capture(name) {
    const image = await driver.page.call("Page.captureScreenshot", {format:"png",captureBeyondViewport:false});
    fs.writeFileSync(path.join(out, name + ".png"), Buffer.from(image.data, "base64"));
  }
  async function seed(key) {
    const title = names[key];
    const project = await api("/api/v2/projects", {name:title});
    const endpoint = "/api/v2/projects/" + project.id + "/resources";
    const resource = await api(endpoint, {kind:"code", path:roots[key]});
    await api(endpoint + "/" + resource.id + "/permission", {permission:"read",write:key === "a",execute:key === "a",confirm:true});
    const thread = await api(threads, {title, projectId:project.id, permissionMode:"ask"});
    await api(threads + "/" + thread.id + "/scope", {projectId:project.id, resourceIds:[resource.id]});
    return {thread, resource, endpoint:threads + "/" + thread.id};
  }
  let expectedProject;
  async function showChat(item) {
    if (await js("!document.querySelector('[data-surface=\"agent\"]:not([hidden])')"))
      await click(node('.surface-navigation [aria-label="对话"]'), "Return to the real conversation surface");
    const row = node("[data-conversation-id=" + q(item.thread.id) + "] > button");
    if (!(await js(visible(row)))) {
      await click(node(".sidebar-project-toggle[aria-label=" + q(item.thread.title) + "][aria-expanded=false]"),
                  "Expand the project containing " + item.thread.title);
    }
    await click(row, "Select " + item.thread.title);
    await expect(node(".conversation-header") + "?.textContent.includes(" + q(item.thread.title) + ")", "Open correct conversation");
    expectedProject = item.thread.title;
  }
  async function showAtlas() {
    if (!(await js(visible(node('[data-surface="workbench"]')))))
      await click(node('.surface-navigation [aria-label="工作间"]'), "Open the real workroom surface");
    const toggle = node(button);
    const bound = node(".workroom-project-picker summary strong");
    await expect(visible(toggle) + " && " + bound + "?.textContent===" + q(expectedProject),
                 "Wait for the native workroom control in " + expectedProject);
    await js("(()=>{const control=" + toggle + ";if(control.getAttribute('aria-pressed')!=='true')control.click()})()");
    await expect(visible(host), "Wait for the Workroom Atlas to mount");
  }
  async function graphOverview(item) {
    const scope = await api("/api/v2/workroom?conversationId=" + item.thread.id);
    const query = new URLSearchParams({resourceId:item.resource.id,scopeRevision:scope.scopeRevision,section:"overview"});
    const page = await api(item.endpoint + "/atlas-preview?" + query);
    assert.equal(page.nextOffset, null, "Small fixture must fit one page");
    return JSON.parse(page.chunk);
  }

  async function searchSymbol(name) {
    const search = atlas("[data-atlas-search]");
    await expect(visible(search), "Show graph search");
    await js("(()=>{const input=" + search + ";input.blur();input.focus();input.value=" + q(name) +
      ";input.dispatchEvent(new Event('input',{bubbles:true}));})()");
    const row = "Array.from((" + viewer + ")?.shadowRoot?.querySelectorAll('[data-atlas-search-result]') ?? [])" +
      ".find(element=>element.querySelector('.av-search-name')?.textContent===" + q(name) + ")";
    await expect(visible(row), "Find symbol " + name);
    return row;
  }

  try {
    await driver.start();
    await driver.page.call("Emulation.setFocusEmulationEnabled", {enabled:true});
    await driver.page.call("Emulation.setDeviceMetricsOverride", {width:1440,height:950,deviceScaleFactor:1,mobile:false});
    await js("window.workbench.displayLanguage('zh-CN')");
    const [a, b, c] = await Promise.all(["a", "b", "c"].map(seed));
    provider.setResource(a.resource.id);
    await driver.page.call("Page.reload");
    await showChat(a);
    await check("Actual L0 repairs fixture and runs one named acceptance check", async () => {
      await api(a.endpoint + "/send", {text:"修正 calc.py 的加法，并用指定的 unittest 单项验证。"});
      await expect("(" + node("#feed") + "?.textContent.includes(" + q(marker) + ") || " +
        node("#feed") + "?.textContent.includes('1 处改动已写回项目'))", "Wait for the local fixture turn", 75000);
      await wait(async () => !(await api(threads)).threads.find(item => item.id === a.thread.id)?.runtime?.active, 90000);
      assert.deepEqual(provider.problems, []);
      assert.equal(fs.readFileSync(target, "utf8"), corrected);
      assert.ok(provider.received.includes("run_project_check"));
      return {sourceWritten:true, providerCheckCalled:true};
    });

    const draftA = "甲会话未发送草稿";
    const draftB = "乙会话独立草稿";
    await driver.type(draftA);
    await expect(input + "?.value===" + q(draftA), "Save unsent chat draft A");
    await check("A → B → A opens each worktree symbol and keeps both drafts", async () => {
      await showAtlas();
      const alpha = await searchSymbol("atlas_add_alpha");
      assert.match(await js("(" + alpha + ").textContent"), /calc\.py:3/);
      await showChat(b);
      await expect(input + "?.value===''", "New conversation starts with no inherited draft");
      await driver.type(draftB);
      await showAtlas();
      const beta = await searchSymbol("atlas_beta_only");
      assert.match(await js("(" + beta + ").textContent"), /other\.py:1/);
      await showChat(a);
      await expect(input + "?.value===" + q(draftA), "Restore draft A");
      await showAtlas();
      await searchSymbol("atlas_add_alpha");
      await showChat(b);
      await expect(input + "?.value===" + q(draftB), "Restore draft B");
      await showChat(a);
      return [a.thread.id,b.thread.id,a.thread.id];
    });

    await check("An actual graph symbol opens the exact file and line", async () => {
      await showAtlas();
      await click(await searchSymbol("atlas_add_alpha"), "Open the measured symbol");
      await click(atlas('[data-atlas-code-tab="source"]'), "Show the measured symbol's source");
      await click(atlas("[data-atlas-preview-open-source]"), "Open the symbol in the workroom");
      await expect("(" + cm + ")?.state.doc.toString().includes('def atlas_add_alpha') && (" + cm +
        ")?.state.doc.lineAt((" + cm + ").state.selection.main.head).number===3", "Open calc.py and jump to line 3");
      await capture("atlas-workroom-source");
      return {file:"calc.py", line:3};
    });

    await check("The new graph directly opens the check evidence preserved for this run", async () => {
      await showAtlas();
      await click(node("[data-atlas-preview-checks]"), "List check receipts in the canvas");
      const run = node("[data-atlas-preview-check-run]");
      await expect(visible(run), "The completed task is present");
      const evidenceButton = node("[data-atlas-preview-check-receipt]");
      await click(evidenceButton, "Open the original check receipt");
      const evidence = node(".evidence-inspector");
      await expect(visible(evidence) + " && " + evidence + "?.textContent.includes(" +
        q("test_add (" + selector + ") ... ok") + ") && " + evidence +
        "?.textContent.includes('Ran 1 test')", "Read the actual unittest receipt");
      await capture("atlas-check-receipt");
      return {check:selector, runId:await js(run + "?.getAttribute('data-atlas-preview-check-run')")};
    });

    await check("The canvas fits its host, supports both themes and opens the actual master diff", async () => {
      await showChat(a);
      await showAtlas();
      const shell = atlas(".av-shell");
      await expect(visible(shell) + " && Math.abs(" + shell + ".getBoundingClientRect().height - " +
        viewer + ".getBoundingClientRect().height) < 2", "Keep the canvas inside its host");
      const initialTheme = await js(shell + "?.dataset.theme");
      assert.ok(["light", "dark"].includes(initialTheme));
      const alternateTheme = initialTheme === "dark" ? "light" : "dark";
      await driver.page.call("Emulation.setEmulatedMedia", {features:[{name:"prefers-color-scheme",value:alternateTheme}]});
      await expect("document.documentElement.dataset.theme===" + q(alternateTheme) +
        " && " + shell + "?.dataset.theme===" + q(alternateTheme), "Follow the alternate application theme");
      await click(atlas("[data-atlas-theme-toggle]"), "Pin the Atlas theme");
      await expect("document.documentElement.dataset.theme===" + q(alternateTheme) +
        " && " + shell + "?.dataset.theme===" + q(initialTheme), "Keep the manually chosen theme inside Atlas");
      await driver.page.call("Emulation.setEmulatedMedia", {features:[{name:"prefers-color-scheme",value:initialTheme}]});
      await expect("document.documentElement.dataset.theme===" + q(initialTheme), "Apply the first theme to Modot");
      await driver.page.call("Emulation.setEmulatedMedia", {features:[{name:"prefers-color-scheme",value:alternateTheme}]});
      await expect("document.documentElement.dataset.theme===" + q(alternateTheme) +
        " && " + shell + "?.dataset.theme===" + q(initialTheme), "Keep the pin when the host theme changes");
      await driver.page.call("Emulation.setEmulatedMedia", {features:[]});

      await js("window.workbench.displayLanguage('en').then(() => window.dispatchEvent(new Event('languagechange')))");
      await expect("document.documentElement.lang==='en' && " + shell + "?.dataset.locale==='en'",
        "Follow the application language without remounting");
      await click(atlas("[data-atlas-locale-toggle]"), "Pin Chinese inside Atlas");
      await expect("document.documentElement.lang==='en' && " + shell + "?.dataset.locale==='zh'",
        "Keep the canvas language separate from the application");
      await js("window.workbench.displayLanguage('zh-CN').then(() => window.dispatchEvent(new Event('languagechange')))");
      await expect("document.documentElement.lang==='zh-CN'", "Restore the desktop language");

      await click(atlas("[data-atlas-scope-btn]"), "Open the Atlas scope menu");
      await click(atlas('[data-atlas-scope-option="master"]'), "Compare the actual checkout against master");
      await expect(atlas(".av-scope-label") + "?.textContent.toLowerCase().includes('master')", "Load the master view");
      await click(await searchSymbol("atlas_add_alpha"), "Inspect the changed function");
      await click(atlas('[data-atlas-code-tab="symbolDiff"]'), "Show its versioned diff");
      await expect(atlas(".av-inspector") + "?.textContent.includes('return a + b') && " +
        atlas(".av-inspector") + "?.textContent.includes('return a - b')", "Show both sides of the recorded change");
      await click(atlas("[data-atlas-scope-btn]"), "Return to the scope menu");
      await click(atlas('[data-atlas-scope-option="working"]'), "Return to the working tree");
      await expect(atlas(".av-scope-label") + "?.textContent.includes('工作区')", "Restore the working view");
      return {themes:["light","dark"], locales:["zh","en"], compared:"master"};
    });

    await check("Folders without Git and folders without supported sources return the right overview", async () => {
      await showChat(b);
      const bGraph = await graphOverview(b);
      assert.equal(bGraph.hasGit, false);
      assert.deepEqual(bGraph.overview.files.map(file => file.path), ["other.py"]);
      await showChat(c);
      const cGraph = await graphOverview(c);
      assert.deepEqual(cGraph.overview.files, []);
      return {noGit:true, unsupported:true};
    });

    await check("Inactive Atlas stays quiet and does not take the draft input", async () => {
      await showChat(a);
      await expect(input + "?.value===" + q(draftA), "Draft A still preserved after code and graph interactions");
      const reads = JSON.parse(fs.readFileSync(guard,"utf8")).atlasRequests.length;
      await sleep(2200);
      assert.equal(JSON.parse(fs.readFileSync(guard,"utf8")).atlasRequests.length, reads);
      return {observedMs:2200, atlasQueries:0};
    });

    report.passed = true;
  } catch (error) {
    report.error = error.stack;
    await capture("failure").catch(() => {});
  } finally {
    await driver.abort();
    provider.server.closeAllConnections();
    await new Promise(resolve => provider.server.close(resolve));
    report.fixtureProvider = {mode:"deterministic loopback", replies:provider.received, errors:provider.problems};
    report.offscreen = fs.existsSync(guard) ? JSON.parse(fs.readFileSync(guard,"utf8")) : null;
    report.passed &&= !!report.offscreen?.windows.length && report.offscreen.windows.every(win => !win.visible && win.offscreen)
      && !report.offscreen.shown.length && !report.offscreen.dialogs.length;
    fs.writeFileSync(output, JSON.stringify(report,null,2));
    console.log(output);
    if (!report.passed) process.exitCode = 1;
  }
}
