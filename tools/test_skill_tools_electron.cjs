// Run the real skills and external-tools routes from an isolated, offscreen desktop.
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const {once} = require("node:events");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const {Driver, wait} = require("./electron_cdp.cjs");
const {findPython} = require("../desktop/find-python.cjs");

const root = path.resolve(__dirname, "..");
const skill = "local-console-fixture";
const body = "WORKROOM_SKILL_READBACK_8415";
const local = "fixture-http";
const broken = "fixture-broken";
const pane = ".skill-tools-pane";
const fileInput = pane + ' input[type=file][aria-label="导入技能包"]';
const skillButton = pane + ' button[data-local-skill="' + skill + '"]';
const routes = "/api/v2/external-tools";

async function fixtureMcp() {
  const calls = [];
  const server = http.createServer(async (req, res) => {
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const message = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      calls.push({path:req.url, method:message.method});
      if (message.method === "notifications/initialized") {
        res.writeHead(202).end();
        return;
      }
      if (req.url === "/broken" && message.method === "tools/list") {
        res.writeHead(503).end("MCP_FIXTURE_UNAVAILABLE");
        return;
      }
      const result = message.method === "initialize" ?
        {protocolVersion:message.params.protocolVersion, capabilities:{tools:{}}, serverInfo:{name:"fixture",version:"1"}} :
        {tools:[
          {name:"echo",description:"把话原样返回",inputSchema:{type:"object"}},
          {name:"boom",description:"受规则禁用",inputSchema:{type:"object"}},
        ]};
      res.writeHead(200, {"content-type":"application/json"});
      res.end(JSON.stringify({jsonrpc:"2.0", id:message.id, result}));
    } catch {
      res.writeHead(400).end("invalid MCP fixture request");
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {server, calls, endpoint:"http://127.0.0.1:" + server.address().port};
}

function fixture(out, python, endpoint) {
  const archive = path.join(out, "console.skill");
  const invalid = path.join(out, "invalid.zip");
  const config = path.join(out, "fixture-mcp.json");
  const skills = path.join(out, "personal-skills");
  const statement = [
    "from zipfile import ZipFile",
    "import sys",
    "with ZipFile(sys.argv[1], 'w') as archive:",
    " archive.writestr('SKILL.md', sys.argv[2])",
    " archive.writestr('notes.txt', 'read the local fixture')",
    " archive.writestr('fixture-padding.bin', b'0' * (3 * 1024 * 1024))",
  ].join("\n");
  const markdown = "---\nname: " + skill + "\ndescription: Local test skill\n---\n" + body + "\n";
  execFileSync(python, ["-B", "-c", statement, archive, markdown], {windowsHide:true});
  assert.ok(fs.statSync(archive).size > 3 * 1024 * 1024, "exercise the skills import past the ordinary bridge cap");
  fs.writeFileSync(invalid, "this is not a ZIP archive");
  fs.writeFileSync(config, JSON.stringify({mcpServers:{
    [local]: {url:endpoint + "/ok",deny:["boom"],startup_timeout_sec:5},
    [broken]: {url:endpoint + "/broken",startup_timeout_sec:5},
  }}));
  return {out, archive, invalid, config, skills};
}

function startDesktop() {
  const {app, BrowserWindow, dialog, ipcMain} = require("electron");
  const out = process.env.MODOT_SKILL_TOOLS_TEST;
  const desktop = path.join(root, "desktop", "main.js");
  const offscreen = {electron:process.versions.electron, windows:[], loads:[], shows:0, dialogs:0};
  for (const method of ["show","showInactive"]) {
    BrowserWindow.prototype[method] = () => {offscreen.shows++;throw Error("Visible test window blocked");};
  }
  for (const method of ["showOpenDialog","showOpenDialogSync","showSaveDialog","showSaveDialogSync",
                        "showMessageBox","showMessageBoxSync","showErrorBox"]) {
    dialog[method] = () => {offscreen.dialogs++;throw Error("Native test dialogue blocked");};
  }
  app.on("browser-window-created", (_,win) => {
    offscreen.windows.push({visible:win.isVisible(), offscreen:win.webContents.isOffscreen()});
  });
  app.on("web-contents-created", (_,contents) => {
    contents.on("did-finish-load", () => {
      const url = contents.getURL();
      if (url.startsWith("file:")) offscreen.loads.push(new URL(url).pathname);
    });
  });
  app.on("will-quit", () => fs.writeFileSync(path.join(out, "offscreen.json"), JSON.stringify(offscreen, null, 2)));

  const compiled = Module.prototype._compile;
  Module.prototype._compile = function(source, filename) {
    if (filename === desktop) {
      const marker = "webPreferences: {";
      assert.ok(source.includes(marker), "expected main BrowserWindow preferences");
      source = source.replace(marker, marker + "\n      offscreen: true,");
    }
    return compiled.call(this, source, filename);
  };
  const handle = ipcMain.handle.bind(ipcMain);
  ipcMain.handle = (channel, handler) => handle(channel, channel === "workbench:request" ? async (event, input) => {
    const response = await handler(event, input);
    if (/^\/api\/v2\/(?:skills|external-tools)(?:\/|$)/.test(input?.path || "")) {
      fs.appendFileSync(path.join(out, "requests.jsonl"), JSON.stringify({
        route:input.path, method:input.method || "GET", status:response.status,
      }) + "\n");
    }
    return response;
  } : handler);
  require(desktop);
}

async function exercise(driver, files, mcpCalls, cases, packaged) {
  const q = selector => "document.querySelector(" + JSON.stringify(selector) + ")";
  const visible = selector => q(selector) + "?.checkVisibility()";
  const includes = (selector, text) => q(selector) + "?.innerText.includes(" + JSON.stringify(text) + ")";
  const routeLog = path.join(files.out, "requests.jsonl");
  const sent = route => {
    if (!fs.existsSync(routeLog)) return [];
    return fs.readFileSync(routeLog, "utf8").trim().split("\n").filter(Boolean).map(JSON.parse)
      .filter(record => record.route === route);
  };
  function assertStatuses(route, statuses) {
    if (!packaged) assert.deepEqual(sent(route).map(record => record.status), statuses, route);
  }
  async function check(expression, label) {
    try {
      return await wait(() => driver.evaluate(expression), 12000);
    } catch (error) {
      const active = await driver.evaluate(
        'document.querySelector(".application-surface:not([hidden])")?.innerText.slice(0,1200)',
      ).catch(() => null);
      throw Error(label + (active ? "\n" + active : ""), {cause:error});
    }
  }
  async function click(selector) {
    await check(visible(selector) + " && !" + q(selector) + ".disabled", selector);
    await driver.evaluate(q(selector) + ".click()");
  }
  async function button(label) {
    const name = JSON.stringify(label);
    const find = "Array.from(document.querySelectorAll('button')).find(b=>b.checkVisibility()" +
      " && (b.textContent.trim()===" + name + "||b.getAttribute('aria-label')===" + name + "))";
    await check("!!(" + find + ") && !(" + find + ").disabled", label);
    await driver.evaluate(find + ".click()");
  }
  async function chooseFiles(...files) {
    await check("!!" + q(fileInput) + " && !" + q(fileInput) + ".disabled", "skill file input");
    const {root: document} = await driver.page.call("DOM.getDocument");
    const {nodeId} = await driver.page.call("DOM.querySelector", {nodeId:document.nodeId, selector:fileInput});
    assert.notEqual(nodeId, 0);
    await driver.page.call("DOM.setFileInputFiles", {nodeId, files});
  }

  if (await driver.evaluate("document.documentElement.lang") !== "zh-CN") {
    await driver.evaluate("window.workbench.displayLanguage('zh-CN')");
    await driver.page.call("Page.reload");
    await check("document.documentElement.lang==='zh-CN'", "Chinese renderer");
  }
  await button("插件管理");
  await click('[data-catalog-key="nav-applications"]');
  await click('[data-catalog-key="open-tools"]');
  await check(visible(pane), "Open tools in the current renderer");
  assert.equal(await driver.evaluate(visible(".legacy-management-region")), undefined);
  cases.push("Tools open in the existing React renderer");

  await click(pane + ' button[data-tools-section="skills"]');
  await chooseFiles(files.archive);
  await check(visible(skillButton), "List the newly imported skill");
  assert.equal(fs.readFileSync(path.join(files.skills,skill,"notes.txt"), "utf8"), "read the local fixture");
  assertStatuses("/api/v2/skills/install", [200]);
  await click(skillButton);
  await check(includes(pane, body) + " && " + includes(pane, "notes.txt"), "Show the skill body and attached files");
  const detailLoadedAt = performance.now();
  cases.push("The file chooser installs a real personal skill over 3 MiB, reads its text, and lists its files");

  await button("卸载技能");
  await button("取消");
  assert.ok(fs.existsSync(path.join(files.skills, skill, "SKILL.md")), "cancel preserves the skill");
  assertStatuses("/api/v2/skills/remove", []);
  if (!await driver.evaluate(includes(pane, body))) {
    await click(skillButton);
    await check(includes(pane, body), "Open skill details again after cancel");
  }
  await button("卸载技能");
  const installed = path.join(files.skills, skill, "SKILL.md");
  const updated = "WORKROOM_SKILL_READBACK_UPDATED_8601";
  const updatedDescription = "Updated local test skill";
  fs.writeFileSync(installed, fs.readFileSync(installed, "utf8")
    .replace(body, updated).replace("Local test skill", updatedDescription));
  await button("确认卸载");
  await check(includes(pane, "技能来源或正文已变化"), "Stale removal returns the backend conflict");
  assert.ok(fs.readFileSync(installed, "utf8").includes(updated), "stale confirmation preserves the changed skill");
  assertStatuses("/api/v2/skills/remove", [409]);
  await button("关闭");
  // Allow the normal one-second query freshness window to expire before reopening.
  await wait(() => performance.now() - detailLoadedAt > 1100, 3000);
  await click(skillButton);
  await button("刷新技能列表");
  await check(includes(skillButton, updatedDescription), "Show the new skill source after refresh");
  await click(skillButton);
  await check(includes(pane, updated), "Open the refreshed skill body");
  cases.push("A stale removal preserves the changed skill, and refreshing shows its new body");

  await button("卸载技能");
  await button("确认卸载");
  await check("!" + q(skillButton), "Remove current row after confirmation");
  assert.ok(!fs.existsSync(path.join(files.skills, skill)), "confirmed removal deletes only the installed fixture");
  assertStatuses("/api/v2/skills/remove", [409,200]);
  cases.push("Inline cancellation preserves the skill and confirmation removes the installed fixture once");

  await chooseFiles(files.invalid);
  await check(visible(pane + " [role=alert]") + " && " + includes(pane, "压缩包"),
    "Invalid archive explains the failure");
  assertStatuses("/api/v2/skills/install", [200,400]);
  assert.ok(!fs.existsSync(path.join(files.skills, skill)));
  cases.push("Invalid archives display the real import error and do not publish a skill");

  await chooseFiles(files.invalid, files.archive);
  await check(includes(pane, "未导入") + " && " + includes(pane, "已导入") + " && " + visible(skillButton),
    "A corrupt archive does not prevent the next selected archive from installing");
  assertStatuses("/api/v2/skills/install", [200,400,400,200]);
  cases.push("Multiple selected archives are installed in order, with an independent result for each file");

  await click(pane + ' button[data-tools-section="external"]');
  await click(pane + ' button[data-external-server="' + local + '"]');
  assert.deepEqual(mcpCalls, [], "listing or opening a server does not connect");
  assertStatuses(routes + "/" + local + "/probe", []);
  await click(pane + " button[data-probe-mcp]");
  await check(includes(pane, "把话原样返回") + " && " + includes(pane, "boom"), "Show the fixture's real returned tools");
  const protocol = ["initialize","notifications/initialized","tools/list"];
  assert.deepEqual(mcpCalls, protocol.map(method => ({path:"/ok", method})));
  assertStatuses(routes + "/" + local + "/probe", [200]);
  cases.push("MCP discovery stays lazy and one explicit probe returns the local server's real tool list");

  await click(pane + ' button[data-external-server="' + broken + '"]');
  await click(pane + " button[data-probe-mcp]");
  const error = pane + " .catalog-external-details [role=alert]";
  await check(visible(error) + " && " + includes(error, "MCP_FIXTURE_UNAVAILABLE"),
    "A failed MCP tools/list request must display the upstream error");
  assert.deepEqual(mcpCalls.slice(3), protocol.map(method => ({path:"/broken", method})));
  assertStatuses(routes + "/" + broken + "/probe", [502]);
  assert.equal(await driver.evaluate(includes(pane, "把话原样返回")), false);
  cases.push("A failed MCP probe shows its error and never reuses the other server's result");

  await button("返回应用与工具");
  await check(visible('[data-catalog-key="open-tools"]') + " && !" + visible(pane), "Return to the applications page");
  cases.push("Returning from tools keeps the active application navigation");
}

async function main() {
  const out = fs.mkdtempSync(path.join(process.env.MODOT_SKILL_TOOLS_OUTPUT || os.tmpdir(), "modot-skill-tools-"));
  const packaged = process.env.HARNESS_PACKAGED_EXE;
  const result = {out, packaged:!!packaged, cases:[], passed:false};
  const python = packaged
    ? path.join(path.dirname(packaged),"resources/app.asar.unpacked/python/python.exe")
    : findPython()?.exe;
  assert.ok(python && fs.existsSync(python), "A real Python is required; set HARNESS_PYTHON for the source desktop");
  const mcp = await fixtureMcp();
  let driver;
  try {
    const files = fixture(out, python, mcp.endpoint);
    driver = new Driver({
      exe:packaged || process.env.MODOT_SKILL_TOOLS_ELECTRON || path.join(root,"desktop/node_modules/electron/dist/electron.exe"),
      out, entry:packaged ? undefined : __filename,
      env:{
        HARNESS_DATA:path.join(out,"data"),
        HARNESS_SKILLS:files.skills,
        HARNESS_MCP:files.config,
        HARNESS_UI:"v2",
        HARNESS_PYTHON:python,
        HARNESS_GIT:process.env.HARNESS_GIT,
        PYTHONDONTWRITEBYTECODE:"1",
        PYTHONUTF8:"1",
        MODOT_SKILL_TOOLS_TEST:out,
      },
    });
    await driver.start();
    await exercise(driver, files, mcp.calls, result.cases, packaged);
    const targets = (await driver.browser.call("Target.getTargets")).targetInfos;
    assert.ok(!targets.some(target => target.url.includes("/renderer/")));
    await driver.close();
    if (packaged) {
      const resources = path.join(path.dirname(packaged), "resources");
      const asar = require("../desktop/node_modules/@electron/asar");
      const entries = asar.listPackage(path.join(resources, "app.asar"))
        .map(name => name.replaceAll("\\", "/"));
      assert.ok(!entries.some(name => /^\/?(?:legacy-management\.cjs$|renderer(?:\/|$))/.test(name)));
      for (const file of ["legacy-management.cjs", "renderer"]) {
        assert.ok(!fs.existsSync(path.join(resources, "app.asar.unpacked", file)));
      }
      result.cases.push("No legacy renderer target appears, and the artifact has no legacy renderer files");
    } else {
      result.offscreen = JSON.parse(fs.readFileSync(path.join(out, "offscreen.json"), "utf8"));
      assert.ok(result.offscreen.windows.length);
      assert.ok(result.offscreen.windows.every(window => window.offscreen && !window.visible));
      assert.ok(!result.offscreen.loads.some(url => url.includes("/renderer/")));
      assert.equal(result.offscreen.dialogs + result.offscreen.shows, 0);
      const descriptor = JSON.parse(fs.readFileSync(path.join(root, "desktop", "release-files.json"), "utf8"));
      assert.ok(!descriptor.desktop.some(file => file === "legacy-management.cjs" || file.startsWith("renderer/")));
      result.cases.push("No legacy renderer loads or ships in the desktop manifest, and no window or dialogue is shown");
    }
    result.mcpCalls = mcp.calls;
    result.passed = true;
  } catch (error) {
    result.error = error.stack;
    console.error(error);
    process.exitCode = 1;
  } finally {
    await driver?.abort();
    await new Promise(resolve => mcp.server.close(resolve));
    const evidence = path.join(out, "result.json");
    fs.writeFileSync(evidence, JSON.stringify(result, null, 2));
    for (const item of result.cases) console.log("PASS " + item);
    console.log(evidence);
  }
}

if (process.versions.electron && process.type === "browser") startDesktop();
else main().catch(error => {console.error(error);process.exitCode=1;});
