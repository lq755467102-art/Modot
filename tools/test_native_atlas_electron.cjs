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
const symbols = { a: "calc.py#atlas_add_alpha", b: "other.py#atlas_beta_only" };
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
    if (/\/atlas(?:-source)?(?:\?|$)/.test(route)) report.atlasRequests.push(item);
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
      if (received.length === 0 && !tools.includes("record_atlas_observation"))
        return tool("use_tool_group", {group:"workspace"});
      if (!received.includes("inspect_code"))
        return tool("inspect_code", {resource_id:resource, relative_path:"calc.py"});
      if (!received.includes("write_project_file")) {
        assert.ok(last?.ok && last?.revision, "Inspect must return its exact file revision");
        return tool("write_project_file", {resource_id:resource, relative_path:"calc.py",
                                         text:corrected, expected_revision:last.revision});
      }
      if (!received.includes("record_atlas_observation")) {
        assert.notEqual(last?.ok, false, "The code write must succeed: " + JSON.stringify(last));
        return tool("record_atlas_observation", {resource_id:resource, step:{
          id:"atlas-native-ui-check", title:stepTitle, location:"calc.py", symbols:[symbols.a],
          riskTags:["read_only"], check:{framework:"unittest", selector},
        }});
      }
      if (!received.includes("run_project_check")) {
        assert.ok(last?.ok, "The plan tool must accept the staged symbol");
        return tool("run_project_check", {resource_id:resource, purpose:"acceptance", await_result:true,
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
  runGit("switch", "-c", "agent/atlas-native-ui");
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
  const viewer = node("[data-workroom-atlas-viewer]");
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
  async function measureInspectorTabs() {
    const tabs = atlas("#atlas-inspector-tabs");
    await expect(visible(tabs), "Inspect measurable tabs in the embedded Workroom");
    return js("(()=>{const bar=" + tabs + ";const box=r=>({left:r.left,top:r.top,right:r.right,bottom:r.bottom});" +
      "const buttons=Array.from(bar.querySelectorAll('[data-inspector-tab]'),button=>{" +
      "const walker=document.createTreeWalker(button,NodeFilter.SHOW_TEXT);const items=[];" +
      "let text;while((text=walker.nextNode())){if(!text.textContent.trim()||!text.parentElement.checkVisibility())continue;" +
      "const range=document.createRange();range.selectNodeContents(text);for(const rect of range.getClientRects())" +
      "if(rect.width>0&&rect.height>0)items.push({text:text.textContent.trim(),...box(rect)});}" +
      "return {kind:button.dataset.inspectorTab,bounds:box(button.getBoundingClientRect()),items};});" +
      "const boxes=buttons.flatMap(button=>button.items);const overlaps=[];" +
      "for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){" +
      "const a=boxes[i],b=boxes[j];if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>1&&" +
      "Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)overlaps.push([a.text,b.text]);}" +
      "return {width:bar.getBoundingClientRect().width,buttons,overlaps};})()");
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
  async function allSymbols() {
    const control = atlas('[data-graph-mode="all"]');
    await click(control, "Show all symbols in the measured graph");
  }
  async function hasSymbol(id) {
    return js(visible(atlas("[data-symbol-id=" + q(id) + "]")));
  }
  async function waitSymbol(id) {
    await expect(visible(atlas("[data-symbol-id=" + q(id) + "]")), "Render the real symbol " + id);
  }
  async function activeAtlasText() {
    return js("Array.from(" + viewer + "?.shadowRoot?.querySelectorAll('main,aside,[role=status],[role=alert]') ?? [])" +
              ".map(e=>e.innerText).join(' ') + ' ' + (" + host + "?.textContent ?? '')");
  }

  try {
    await driver.start();
    await driver.page.call("Emulation.setDeviceMetricsOverride", {width:1440,height:950,deviceScaleFactor:1,mobile:false});
    await js("window.workbench.displayLanguage('zh-CN')");
    const [a, b, c] = await Promise.all(["a", "b", "c"].map(seed));
    provider.setResource(a.resource.id);
    await driver.page.call("Page.reload");
    await showChat(a);

    await check("Actual L0 repairs fixture and runs one named acceptance check", async () => {
      await api(a.endpoint + "/send", {text:"修正 calc.py 的加法，用指定的 unittest 单项验证，并记录一条图谱业务步骤。"});
      await expect("(" + node("#feed") + "?.textContent.includes(" + q(marker) + ") || " +
        node("#feed") + "?.textContent.includes('1 处改动已写回项目'))", "Wait for the local fixture turn", 75000);
      await wait(async () => !(await api(threads)).threads.find(item => item.id === a.thread.id)?.runtime?.active, 90000);
      assert.deepEqual(provider.problems, []);
      assert.equal(fs.readFileSync(target, "utf8"), corrected);
      const viewScope = await api("/api/v2/workroom?conversationId=" + a.thread.id);
      assert.ok(viewScope.scopeRevision);
      const query = new URLSearchParams({resourceId:a.resource.id,scopeRevision:viewScope.scopeRevision,
                                         scope:"workspace"});
      const page = await api(a.endpoint + "/atlas?" + query);
      assert.equal(page.nextOffset, null, "Fixture should fit one page");
      const view = JSON.parse(page.chunk);
      const step = view.frames[0].document.behaviorPlane.steps.find(step => step.title === stepTitle);
      assert.equal(step?.status, "verified", JSON.stringify(view.frames[0].document.behaviorPlane));
      assert.equal(step.receipt.provenance, "run_receipt");
      return {stepId:step.id, receipt:step.receipt.evidenceRef, sourceWritten:true};
    });

    const draftA = "甲会话未发送草稿";
    const draftB = "乙会话独立草稿";
    await driver.type(draftA);
    await expect(input + "?.value===" + q(draftA), "Save unsent chat draft A");
    await check("A → B → A isolates graph symbols and restores both chat drafts", async () => {
      await showAtlas();
      await allSymbols();
      await waitSymbol(symbols.a);
      assert.ok(!(await hasSymbol(symbols.b)));
      await showChat(b);
      await expect(input + "?.value===''", "New conversation starts with no inherited draft");
      await driver.type(draftB);
      await showAtlas();
      await allSymbols();
      await waitSymbol(symbols.b);
      assert.ok(!(await hasSymbol(symbols.a)));
      await showChat(a);
      await expect(input + "?.value===" + q(draftA), "Restore draft A");
      await showAtlas();
      await allSymbols();
      await waitSymbol(symbols.a);
      assert.ok(!(await hasSymbol(symbols.b)));
      await showChat(b);
      await expect(input + "?.value===" + q(draftB), "Restore draft B");
      await showChat(a);
      await showAtlas();
      await allSymbols();
      await waitSymbol(symbols.a);
      return [a.thread.id,b.thread.id,a.thread.id];
    });

    await check("An actual graph symbol opens the exact file and line", async () => {
      report.inspectorTabs = await measureInspectorTabs();
      assert.deepEqual(report.inspectorTabs.buttons.map(button=>button.kind), ["detail","knowledge","alerts"]);
      assert.deepEqual(report.inspectorTabs.overlaps, [], "Inspector labels and counts must not overlap");
      await capture("verified-workroom-atlas");
      await click(atlas("[data-symbol-id=" + q(symbols.a) + "]"), "Select measured alpha symbol");
      if (!(await js(visible(node(".workroom-text-editor .cm-content"))))) {
        await click(atlas('[data-atlas-action="source"]'), "Open source from the inspector");
      }
      await expect("(" + cm + ")?.state.doc.toString().includes('def atlas_add_alpha') && " +
        node(".workroom-cursor") + "?.textContent.includes('行 3')", "Open calc.py and jump to line 3");
      return {file:"calc.py", line:3};
    });

    await check("A business step opens its original check evidence and task diff", async () => {
      await showAtlas();
      const step = atlas('[data-step-id="atlas-native-ui-check"]');
      await click(step, "Select the business step verified by the local check");
      await click(atlas('[data-atlas-action="receipt"]'), "Open its actual check receipt");
      await expect(visible(node(".evidence-inspector")), "Open the existing evidence inspector");
      const receipt = node(".evidence-inspector");
      await expect(receipt + "?.textContent.includes(" + q("test_add (" + selector + ") ... ok") + ") && " +
                   receipt + "?.textContent.includes('Ran 1 test')", "Read the original controlled unittest log");
      await capture("atlas-check-receipt");
      await click(node(".evidence-inspector header button"), "Close the receipt inspector");
      await showAtlas();
      const range = node("[data-atlas-scope]");
      await expect(visible(range), "Task scope selector");
      await js("(()=>{const e=" + range + ";e.value='task';e.dispatchEvent(new Event('change',{bubbles:true}));})()");
      await allSymbols();
      const coverage = node('[data-atlas-coverage="explicit-targets"]');
      await expect(visible(coverage) + " && " + coverage + "?.textContent.includes('完整工程基线不可用')",
                   "A staged write shows exact partial coverage");
      await click(step, "Select the corresponding task step");
      await click(atlas("[data-focus-symbol=" + q(symbols.a) + "]"), "Select a changed symbol in its step detail");
      await click(atlas('[data-atlas-action="diff"]'), "Open the retained task diff");
      await expect(visible(node(".code-review-drawer")), "Open the existing cumulative change review");
      const review = node(".code-review-drawer");
      await expect(review + "?.textContent.includes('calc.py') && " + review + "?.textContent.includes('return a - b')" +
                   " && " + review + "?.textContent.includes('return a + b')", "Open both retained versions of calc.py");
      await capture("atlas-task-diff");
      await click(node('.workroom-atlas-return,.code-review-drawer [aria-label="收起代码审查"]'), "Return to the graph");
      return {check:selector,diff:"calc.py"};
    });

    await check("The recent-run timeline selects that conversation's retained version", async () => {
      await showAtlas();
      const timeline = node("[data-atlas-history-run]");
      await click(timeline, "Open the completed run from the native history strip");
      await expect(node("[data-atlas-scope]") + "?.value==='run' && " + timeline + "?.getAttribute('aria-pressed')==='true'",
                   "Recent run owns the visible graph");
      await expect(atlas("#atlas-timeline") + "?.textContent.includes('本次运行')", "Show the versioned run frame");
      const selected = await js(timeline + ".getAttribute('data-atlas-history-run')");
      assert.match(selected, /^[a-f0-9]{32}$/);
      return {runId:selected};
    });

    await check("Saving a changed code version flips the real verification to stale", async () => {
      await showAtlas();
      const scope = node("[data-atlas-scope]");
      await js("(()=>{const e=" + scope + ";e.value='workspace';e.dispatchEvent(new Event('change',{bubbles:true}));})()");
      await allSymbols();
      await click(atlas("[data-symbol-id=" + q(symbols.a) + "]"), "Return to the live source for editing");
      await expect(visible(node(".workroom-text-editor .cm-content")), "Live workroom editor is visible");
      await js("(()=>{const editor=" + cm + ";const sourceText=editor.state.doc.toString();" +
        "const at=sourceText.indexOf('return a + b');editor.dispatch({changes:{from:at,to:at+'return a + b'.length," +
        "insert:'return a + b + 0'}})})()");
      await click(node(".workroom-save"), "Save edit via workroom toolbar");
      await wait(() => fs.readFileSync(target, "utf8").includes("return a + b + 0"), 20000);
      await showAtlas();
      const step = atlas('[data-step-id="atlas-native-ui-check"]');
      await expect(step + "?.getAttribute('data-alert-level')==='stale' || " +
                   step + "?.textContent.includes('待复验')", "Render the stale badge for the changed snapshot");
      await capture("stale-workroom-atlas");
      return {previous:"verified", current:"stale"};
    });

    await check("Folders without Git and projects without supported source show the right notices", async () => {
      await showChat(b); await showAtlas(); await allSymbols(); await waitSymbol(symbols.b);
      await wait(async () => (await activeAtlasText()).includes("首次打开图谱"), 10000);
      await showChat(c); await showAtlas();
      await wait(async () => (await activeAtlasText()).includes("没有可分析的 Python、TypeScript 或 JavaScript 源码"), 10000);
      assert.ok(!(await hasSymbol(symbols.a)));
      assert.ok(!(await hasSymbol(symbols.b)));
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
