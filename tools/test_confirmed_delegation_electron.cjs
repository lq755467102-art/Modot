// Verify the confirmed delegation flow in the real renderer and host with a local model fixture.
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {once} = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const {Driver, wait} = require("./electron_cdp.cjs");

const source = path.resolve(process.env.MODOT_CONFIRMED_SOURCE || path.join(__dirname, ".."));
const seedLegacy = process.env.MODOT_CONFIRMED_SEED_LEGACY === "1";
const model = "confirmed-delegation-fixture";
const threads = "/api/v2/conversations/threads";
const question = "这份扫描记录应当列出空目录吗？";
const userAnswer = "需要列出空目录并保留目录范围。";
const progressNote = "目录范围和空目录清单已整理，完整报告延至下一轮。";
const stoppedReply = "本轮已整理目录清单。";
const resumedReply = "已沿用前轮目录清单，并按约定保存扫描记录。";
const artifactText = "扫描记录包含目录范围和空目录清单。";
const firstQuestion = "请记录这次检查使用的编号，先只回复编号。";
const firstReply = "本次检查编号为 HTTP-L0-618。";
const followupQuestion = "接着刚才的答复，那个检查编号是什么？";
const followupReply = "之前记录的编号是 HTTP-L0-618，已续接。";
const spec = {
  goal: "核对已授权目录的扫描记录",
  boundaries: "本会话只读核对，不在项目目录写入文件",
  criteria: [{id: "scan-report", kind: "artifact_contains", text: "核对扫描记录覆盖范围", contains: artifactText}],
  maxRounds: 3,
  modelCalls: 10,
};
const readJson = filename => JSON.parse(fs.readFileSync(filename, "utf8"));
const hashFile = filename => createHash("sha256").update(fs.readFileSync(filename)).digest("hex");

function mountDesktop() {
  const {app, BrowserWindow, dialog} = require("electron");
  const proof = {electron: process.versions.electron, windows: [], shown: 0, dialogs: 0};
  for (const method of ["show", "showInactive"]) {
    BrowserWindow.prototype[method] = () => { proof.shown++; throw Error("Unexpected visible test window"); };
  }
  for (const method of ["showOpenDialog", "showOpenDialogSync", "showSaveDialog", "showSaveDialogSync",
                        "showMessageBox", "showMessageBoxSync", "showErrorBox"]) {
    dialog[method] = () => { proof.dialogs++; throw Error("Unexpected native test dialog"); };
  }
  app.on("browser-window-created", (_, win) => {
    proof.windows.push({visible: win.isVisible(), offscreen: win.webContents.isOffscreen()});
  });
  app.on("will-quit", () => fs.writeFileSync(
    path.join(process.env.MODOT_CONFIRMED_OUTPUT, "offscreen.json"), JSON.stringify(proof, null, 2),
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

function reply(res, body, text, call) {
  const finish = call ? "tool_calls" : "stop";
  if (!body.stream) {
    const message = call ? {role: "assistant", content: null, tool_calls: [call]} : {role: "assistant", content: text};
    res.writeHead(200, {"content-type": "application/json"});
    res.end(JSON.stringify({model, choices: [{index: 0, message, finish_reason: finish}]}));
    return;
  }
  const delta = call ? {tool_calls: [{index: 0, ...call}]} : {content: text};
  const frame = (delta, finish_reason) =>
    "data: " + JSON.stringify({model, choices: [{index: 0, delta, finish_reason}]}) + "\n\n";
  res.writeHead(200, {"content-type": "text/event-stream"});
  res.end(frame(delta, null) + frame({}, finish) + "data: [DONE]\n\n");
}

function toolCall(name, args) {
  return {id: "fixture-" + name, type: "function", function: {name, arguments: JSON.stringify(args)}};
}

async function startProvider() {
  const state = {requests: [], failures: [], mode: "locked", held: null};
  const server = http.createServer(async (req, res) => {
    try {
      if (req.method === "GET") {
        res.writeHead(200, {"content-type": "application/json"});
        res.end(JSON.stringify({data: [{id: model}]}));
        return;
      }
      assert.equal(req.url, "/v1/chat/completions");
      let raw = "";
      for await (const chunk of req) raw += chunk;
      const body = JSON.parse(raw);
      const messages = body.messages;
      const context = JSON.stringify(messages);
      const tools = (body.tools || []).map(item => item.function.name);
      const row = {mode: state.mode, tools, lockedAgreement: context.includes(state.version)};
      state.requests.push(row);
      if (state.mode === "ordinary-first" || state.mode === "ordinary-followup") {
        const followup = state.mode === "ordinary-followup";
        assert.ok(messages.some(message => message.role === "user" &&
          JSON.stringify(message.content).includes(followup ? followupQuestion : firstQuestion)));
        if (followup) assert.ok(context.includes(firstReply), "The follow-up must receive the previous public reply");
        assert.ok(!context.includes("LEGACY_HTTP_REJECTED_MARKER"), "Rejected legacy input reached the model");
        reply(res, body, followup ? followupReply : firstReply);
        return;
      }
      assert.ok(context.includes(spec.goal), "Locked goal absent from model input");
      assert.ok(context.includes(spec.boundaries), "Locked boundaries absent from model input");
      assert.ok(context.includes(spec.criteria[0].text), "Locked criterion absent from model input");
      assert.ok(row.lockedAgreement, "Locked version absent from model input");

      if (seedLegacy && state.mode === "locked" && context.includes("你是「规划者」")) {
        row.role = "planner";
        reply(res, body, "先确认用户是否要求列出空目录，再整理目录范围。");
        return;
      }
      if (state.mode === "locked") {
        assert.ok(tools.includes("ask_human"));
        reply(res, body, "", toolCall("ask_human", {question, options: []}));
      } else if (state.mode === "answer") {
        assert.ok(context.includes(userAnswer), "User's answer absent from the resumed input");
        assert.ok(context.includes(question), "Original question absent from the resumed input");
        assert.ok(tools.includes("record_delegation_progress"), "Confirmed delegate must be able to report progress");
        state.mode = "holding";
        reply(res, body, "", toolCall("record_delegation_progress", {
          job_id: state.jobId, criterion_id: spec.criteria[0].id, disposition: "deferred", note: progressNote,
        }));
      } else if (state.mode === "holding") {
        const receipt = messages.findLast(row => row.role === "tool");
        assert.ok(receipt, "The progress tool did not return a receipt");
        const value = JSON.parse(receipt.content);
        assert.equal(value.ok, true);
        assert.equal(value.record.note, progressNote);
        assert.equal(value.record.version, state.version);
        assert.equal(value.record.disposition, "deferred");
        state.held = () => reply(res, body, stoppedReply);
      } else if (state.mode === "restart") {
        assert.ok(context.includes(progressNote), "Restart must retain the earlier progress");
        assert.ok(tools.includes("use_tool_group"));
        state.mode = "publish";
        reply(res, body, "", toolCall("use_tool_group", {group: "artifacts"}));
      } else if (state.mode === "publish") {
        assert.ok(tools.includes("publish_artifact"));
        state.mode = "claim";
        reply(res, body, "", toolCall("publish_artifact", {title: "扫描记录", text: artifactText}));
      } else if (state.mode === "claim") {
        const published = JSON.parse(messages.findLast(row => row.role === "tool").content);
        assert.equal(published.ok, true);
        assert.ok(published.id && published.version.id);
        assert.ok(tools.includes("record_delegation_progress"));
        state.mode = "final";
        reply(res, body, "", {...toolCall("record_delegation_progress", {
          job_id: state.jobId, criterion_id: spec.criteria[0].id, disposition: "claimed_done",
          note: "已保存通过文字检查的扫描记录",
          proof: {artifactId: published.id, versionId: published.version.id},
        }), id: "fixture-claim-artifact"});
      } else {
        assert.equal(state.mode, "final", "Unexpected additional model call");
        const receipt = JSON.parse(messages.findLast(row => row.role === "tool").content);
        assert.equal(receipt.ok, true);
        assert.equal(receipt.record.disposition, "claimed_done");
        state.mode = "finished";
        reply(res, body, resumedReply);
      }
    } catch (error) {
      state.failures.push(error.message);
      res.writeHead(500, {"content-type": "application/json"});
      res.end(JSON.stringify({error: {message: "Unexpected fixture request"}}));
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return {state, server, endpoint: "http://127.0.0.1:" + server.address().port + "/v1"};
}

async function exercise(driver, fixture, data, report) {
  const q = JSON.stringify;
  const control = ".delegation-control";
  const agreed = '[aria-label="持续委托约定"]';
  const element = selector => "document.querySelector(" + q(selector) + ")";
  const text = (selector, value) => element(selector) + "?.textContent.includes(" + q(value) + ")";
  async function check(expression, description) {
    try {
      return await wait(() => driver.evaluate(expression), 15000);
    } catch (error) {
      const reason = await driver.evaluate('(document.querySelector(".settings-dialog") || document.querySelector(".agent-dialogue"))?.innerText.slice(-1800)')
        .catch(() => null);
      throw Error(description + (reason ? "\n" + reason : ""), {cause: error});
    }
  }
  async function click(selector) {
    const node = element(selector);
    await check(node + "?.checkVisibility() && !" + node + ".disabled", selector);
    await driver.evaluate(node + ".click()");
  }
  async function button(label, area = control) {
    const target = "Array.from(document.querySelectorAll(" + q(area + " button") + ")).find(button=>"
      + "(button.textContent.trim()===" + q(label) + " || button.getAttribute('aria-label')===" + q(label)
      + ") && button.checkVisibility() && !button.disabled)";
    await check("!!(" + target + ")", label);
    await driver.evaluate(target + ".click()");
  }
  async function api(route, body, status = 200) {
    const response = await driver.request(route, body);
    assert.equal(response.status, status, route + " returned " + JSON.stringify(response));
    return response.body;
  }
  async function openTask() {
    if (!await driver.evaluate(element(".settings-dialog") + "?.checkVisibility()")) await click(".application-settings-trigger");
    await click("#tab-resources");
    await click('#settings-resources [data-workflow-target="task"]');
    if (!await driver.evaluate(element(control) + "?.open")) await click(control + " summary");
  }

  await driver.evaluate("window.workbench.displayLanguage('zh-CN')");
  await driver.page.call("Page.reload");
  await check("document.documentElement.lang==='zh-CN'", "Load the Chinese test UI");
  if (report.legacySeed) {
    const seed = report.legacySeed;
    const previous = threads + "/" + seed.threadId + "/delegations/" + seed.jobId;
    const before = await api(previous);
    assert.equal(before.executionMode, "legacy_readonly");
    assert.equal(before.activeVersion, seed.version);
    assert.equal(before.rounds.at(-1)?.runId, seed.runId);
    await click('[data-conversation-id="' + seed.threadId + '"] > button');
    await openTask();
    await check(text(control, "旧约定仅供查看"), "Legacy agreement is marked as view-only");
    assert.equal(await driver.evaluate(text(agreed, "按已锁约定开始或继续")), false);
    const rejected = await driver.request(previous + "/start", {confirm: true});
    assert.ok([409, 410].includes(rejected.status), JSON.stringify(rejected));
    assert.equal(rejected.body.code, "delegation_retired");
    assert.equal(fixture.requests.length, 0, "Retired agreement never starts work");
    for (const [file, hash] of Object.entries(seed.hashes)) assert.equal(hashFile(file), hash);
    await click(".settings-dialog header button");
    report.cases.push("The actual old managed L4 agreement stays readable, cannot launch, and retains its recorded bytes");
  }

  const thread = await api(threads, {title: "已确认的持续委托离屏验收"});
  const conversation = threads + "/" + thread.id;
  const collection = conversation + "/delegations";
  const job = async () => (await api(collection)).current;
  const runtime = async () => (await api(conversation + "/progress")).runtime;
  const preference = (await api(conversation + "/execution")).next;
  await api(conversation + "/execution", {
    expectedRevision: preference.revision, crew: "l0", maxTurns: 0, modelCalls: 4, charter: "off",
  });
  // Seed through the product API so the test starts at this feature's pending-confirmation seam.
  const draft = await api(collection, {spec});
  fixture.version = draft.pendingVersion;
  fixture.jobId = draft.id;
  const runDirectory = path.join(data, "runs", thread.id);
  const jobDirectory = path.join(data, "runs", "jobs", draft.id);
  const contractName = path.join(jobDirectory, "contract", "done.json");
  const checkpoint = () => readJson(path.join(runDirectory, "session.json"));

  async function finished(rounds) {
    return wait(async () => {
      if (fixture.failures.length) throw Error(fixture.failures.join("\n"));
      const item = await job();
      if (item.rounds.length >= rounds && !(await runtime()).active
          && !["running", "stopping"].includes(item.state)) return item;
      return null;
    }, 25000);
  }
  function native(run, usedCalls) {
    assert.equal(run.version, draft.pendingVersion, "Every run belongs to the locked version");
    assert.equal(run.allocatedCalls, 4, "The locked per-run budget is retained");
    assert.equal(run.chargedCalls, usedCalls, "The charged budget reflects the actual model requests");
    const execution = readJson(path.join(runDirectory, "execution-runs", run.runId + ".json"));
    assert.equal(execution.entry, "native_l0", "The actual confirmed execution branch must be recorded");
    assert.equal(execution.config.crew, "l0");
    assert.equal(execution.config.delegationId, draft.id);
    assert.equal(execution.delegationVersion, draft.pendingVersion);
    assert.deepEqual(execution.byRole, {executor: usedCalls});
    report.runs.push({runId: run.runId, roleCalls: execution.byRole, chargedCalls: usedCalls, state: run.state});
  }

  await click('[data-conversation-id="' + thread.id + '"] > button');
  await openTask();
  await check(text(agreed, spec.goal), "Render the pending agreement");
  assert.equal(fixture.requests.length, 0, "A pending version does not call the model");
  const confirmationBoxes = "Array.from(document.querySelectorAll(" + q(agreed + " input[type=checkbox]") + "))";
  await check(confirmationBoxes + ".length>=1", "Locking requires the user's confirmation");
  const lockButton = "Array.from(document.querySelectorAll(" + q(agreed + " button")
    + ")).find(button=>button.textContent.trim()==='锁定这份约定')";
  assert.equal(await driver.evaluate(lockButton + "?.disabled"), true);
  await wait(async () => {
    if (await driver.evaluate(lockButton + "?.disabled===false")) return true;
    await driver.evaluate(confirmationBoxes + ".find(box=>!box.checked)?.click()");
    return false;
  }, 12000);
  await button("锁定这份约定");
  await check(text(agreed, "按已锁约定开始或继续"), "The locked version is ready");
  const locked = await job();
  assert.equal(locked.activeVersion, draft.pendingVersion);
  assert.equal(locked.pendingVersion, null);
  assert.deepEqual(locked.versions, draft.versions);
  assert.equal(fixture.requests.length, 0, "Locking the agreement alone must not launch work");
  const lockedContract = fs.readFileSync(contractName);
  report.cases.push("The real lock button confirms one exact version, and executing still requires explicit start");
  if (seedLegacy) {
    assert.equal(JSON.parse(lockedContract).execution.crew, "l4");
    await button("按已锁约定开始或继续");
    const historical = await finished(1);
    assert.equal(historical.state, "paused", JSON.stringify(historical));
    assert.equal(checkpoint().status, "needs_human");
    assert.ok(fixture.requests.some(request => request.role === "planner"), "Old entry should call the legacy planner");
    const runId = historical.rounds[0].runId;
    const originalFiles = [
      contractName, path.join(jobDirectory, "delegation.json"), path.join(jobDirectory, "job.json"),
      path.join(runDirectory, "session.json"), path.join(runDirectory, "events.jsonl"),
      path.join(runDirectory, "execution-runs", runId + ".json"),
    ];
    report.legacySeed = {
      data, threadId: thread.id, jobId: draft.id, version: locked.activeVersion, runId,
      hashes: Object.fromEntries(originalFiles.map(filename => [filename, hashFile(filename)])),
    };
    report.cases.push("The preceding product generated an authentic locked L4 agreement and a paused historical round");
    return;
  }
  assert.equal(JSON.parse(lockedContract).execution.crew, "l0");

  await button("按已锁约定开始或继续");
  const waiting = await finished(1);
  assert.equal(waiting.state, "paused");
  assert.equal(checkpoint().status, "needs_human");
  assert.equal(waiting.rounds[0].state, "paused");
  native(waiting.rounds[0], 1);
  assert.equal(fixture.requests.length, 1);
  assert.equal(waiting.budget.remainingCalls, 9);
  const legacySend = await api("/api/sessions/" + thread.id + "/say", {text: userAnswer}, 410);
  assert.equal(legacySend.code, "legacy_session_write_retired");
  assert.equal(fixture.requests.length, 1, "Only the confirmed delegation can resume the pending run");
  report.cases.push("The first confirmed run uses native L0, receives the locked agreement, and stops for a real question");

  await click(".settings-dialog header button");
  await check(text(".agent-messages", question), "The pending question appears in the original conversation");
  fixture.mode = "answer";
  await driver.type(userAnswer);
  await button("发送", ".agent-dialogue");
  await wait(() => fixture.held, 22000);
  assert.deepEqual(fixture.failures, []);
  await openTask();
  await button("停止持续委托");
  await wait(async () => (await job()).stopRequested, 12000);
  const releaseHeld = fixture.held;
  fixture.held = null;
  releaseHeld();
  const stopped = await finished(2);
  assert.equal(stopped.state, "paused");
  assert.ok(["completed", "paused"].includes(stopped.rounds[1].state));
  assert.equal(stopped.progress.length, 1);
  assert.equal(stopped.progress[0].note, progressNote);
  assert.equal(stopped.progress[0].source.runId, stopped.rounds[1].runId);
  assert.equal(stopped.progress[0].version, stopped.activeVersion);
  assert.equal(stopped.budget.remainingCalls, 7);
  assert.equal(fixture.requests.length, 3, "Stop halts the controller without launching a replacement round");
  native(stopped.rounds[1], 2);
  report.cases.push("A composer answer resumes the locked delegation; Stop preserves the exact progress receipt and spends only the used calls");

  fixture.mode = "restart";
  await button("按已锁约定开始或继续");
  const restarted = await finished(3);
  assert.equal(restarted.state, "completed");
  assert.equal(restarted.rounds[2].state, "completed");
  assert.equal(restarted.budget.remainingRounds, 0);
  assert.equal(restarted.budget.remainingCalls, 3);
  assert.deepEqual(restarted.progress.slice(0, 1), stopped.progress);
  assert.equal(restarted.progress.length, 2);
  assert.equal(restarted.progress[1].source.runId, restarted.rounds[2].runId);
  assert.equal(restarted.evaluation.criteria[0].result, "passed");
  assert.equal(restarted.evaluation.allChecksMet, true);
  assert.equal(restarted.decision ?? null, null, "Automatic completion doesn't fabricate human acceptance");
  assert.equal(restarted.versions.length, 1);
  assert.equal(restarted.activeVersion, locked.activeVersion);
  assert.ok(lockedContract.equals(fs.readFileSync(contractName)), "The locked agreement content was modified");
  assert.equal(fixture.requests.length, 7);
  assert.deepEqual(fixture.failures, []);
  native(restarted.rounds[2], 4);
  await check(text(agreed, "按约定完成"), "The completed state is shown");
  assert.equal(await driver.evaluate(text(control, "核对当前交付以裁定")), false);
  assert.equal((await api(collection + "/" + draft.id + "/decide", {decision: "accept", confirm: true}, 410)).code,
    "decision_retired");
  await click(".settings-dialog header button");
  await check(text(".agent-messages", resumedReply), "Restart outcome appears in the original conversation");
  report.cases.push("Restart reuses the locked version and earlier progress; real artifact proof automatically completes the agreement");

  const legacyId = "confirmed-legacy-fixture-" + path.basename(report.out).split("-").at(-1).toLowerCase();
  const legacyDirectory = path.join(data, "runs", "jobs", legacyId);
  fs.mkdirSync(legacyDirectory);
  const oldFile = path.join(legacyDirectory, "job.json");
  const oldRecord = JSON.stringify({crew: "l4", cwd: report.out});
  fs.writeFileSync(oldFile, oldRecord);
  fs.writeFileSync(path.join(legacyDirectory, "task.md"), "历史持续委托任务\n");
  assert.equal((await api("/api/jobs/" + legacyId)).job.crew, "l4");
  assert.equal((await api("/api/jobs/" + legacyId + "/run", {}, 410)).code, "execution_retired");
  assert.equal(fs.readFileSync(oldFile, "utf8"), oldRecord);
  report.cases.push("A retained old task record still reads through the historical endpoint");

  const oldSessionId = "app-confirmed-legacy-http";
  const oldSession = path.join(data, "runs", oldSessionId);
  const oldEvents = path.join(oldSession, "events.jsonl");
  const oldEventLine = JSON.stringify({seq: 1, act: "say", role: "executor", text: "旧聊天原答复"}) + "\n";
  fs.mkdirSync(oldSession);
  fs.writeFileSync(oldEvents, oldEventLine);
  const legacy = "/api/sessions/" + oldSessionId;
  assert.equal((await api(legacy + "/events")).events[0].text, "旧聊天原答复");
  const oldFiles = fs.readdirSync(oldSession).sort();
  const callsBeforeOldWrite = fixture.requests.length;
  const directories = fs.readdirSync(path.join(data, "runs")).sort();
  for (const [route, body] of [["/api/sessions?limit=1", {task: "LEGACY_HTTP_REJECTED_MARKER"}],
                              [legacy + "/say", {text: "LEGACY_HTTP_REJECTED_MARKER"}]]) {
    assert.equal((await api(route, body, 410)).code, "legacy_session_write_retired");
  }
  assert.equal((await api(legacy + "/events")).events[0].text, "旧聊天原答复");
  assert.equal(fs.readFileSync(oldEvents, "utf8"), oldEventLine);
  assert.deepEqual(fs.readdirSync(oldSession).sort(), oldFiles);
  assert.deepEqual(fs.readdirSync(path.join(data, "runs")).sort(), directories);
  assert.equal(fixture.requests.length, callsBeforeOldWrite);
  report.cases.push("Old session writes return retired without dispatch, and the same historical events remain readable");

  const current = await api(threads, {title: "现行普通 L0 会话"});
  const currentRoute = threads + "/" + current.id;
  await click('[data-conversation-id="' + current.id + '"] > button');
  for (const [mode, question, answer] of [["ordinary-first", firstQuestion, firstReply],
                                          ["ordinary-followup", followupQuestion, followupReply]]) {
    fixture.mode = mode;
    await driver.type(question);
    await click("#go[aria-label=发送]");
    await check(text(".agent-messages", answer), "The original conversation shows the fixed " + mode + " reply");
    await wait(async () => !(await api(currentRoute + "/progress")).runtime.active, 15000);
    const execution = (await api(currentRoute + "/execution")).current;
    assert.equal(execution.config.crew, "l0");
    const events = (await api(currentRoute + "/events")).events;
    assert.ok(events.some(event => event.run_id === execution.runId && event.act === "say" && event.text === answer));
  }
  assert.deepEqual(fixture.requests.slice(callsBeforeOldWrite).map(request => request.mode),
    ["ordinary-first", "ordinary-followup"]);
  assert.deepEqual(fixture.failures, []);
  report.cases.push("Ordinary L0 first question and follow-up render and persist both real receipts in the original chat");
}

async function run() {
  const out = fs.mkdtempSync(path.join(os.tmpdir(), "modot-confirmed-delegation-"));
  const data = path.join(out, "data");
  let legacySeed = null;
  if (process.env.MODOT_CONFIRMED_REPLAY) {
    const seed = readJson(process.env.MODOT_CONFIRMED_REPLAY).legacySeed;
    fs.cpSync(seed.data, data, {recursive: true});
    const relocate = filename => {
      const relative = path.relative(seed.data, filename);
      assert.ok(!path.isAbsolute(relative) && relative !== ".." && !relative.startsWith(".." + path.sep));
      return path.join(data, relative);
    };
    const registryPath = path.join(data, "runs", "workbench", "registry.json");
    const registry = readJson(registryPath);
    for (const workspace of Object.values(registry.workspaces)) {
      if (workspace.kind === "conversation") workspace.path = relocate(workspace.path);
    }
    fs.writeFileSync(registryPath, JSON.stringify(registry));
    legacySeed = {...seed, data, hashes: Object.fromEntries(
      Object.entries(seed.hashes).map(([file, hash]) => [relocate(file), hash]),
    )};
  }
  const report = {out, source, cases: [], runs: [], passed: false, legacySeed};
  const {findPython} = require(path.join(source, "desktop", "find-python.cjs"));
  const python = findPython()?.exe;
  assert.ok(python, "Set HARNESS_PYTHON to an installed Python runtime");
  const fixture = await startProvider();
  const driver = new Driver({
    out, entry: __filename,
    exe: process.env.HARNESS_ELECTRON || path.join(source, "desktop/node_modules/electron/dist/electron.exe"),
    env: {
      HARNESS_DATA: data, HARNESS_UI: "v2", HARNESS_PYTHON: python, HARNESS_GIT: process.env.HARNESS_GIT,
      HARNESS_BASE_URL: fixture.endpoint, HARNESS_MODEL: model, HARNESS_API_KEY: "fixture-local",
      HARNESS_CTX: "131072", PYTHONUTF8: "1", PYTHONDONTWRITEBYTECODE: "1",
      MODOT_CONFIRMED_SOURCE: source, MODOT_CONFIRMED_OUTPUT: out,
    },
  });
  try {
    await driver.start();
    await exercise(driver, fixture.state, data, report);
    await driver.close();
    report.offscreen = readJson(path.join(out, "offscreen.json"));
    assert.ok(report.offscreen.windows.length);
    assert.ok(report.offscreen.windows.every(window => window.offscreen && !window.visible));
    assert.equal(report.offscreen.shown + report.offscreen.dialogs, 0);
    report.cases.push("Existing Electron runs offscreen without visible windows or native dialogs");
    report.passed = true;
  } catch (error) {
    report.error = error.stack;
    console.error(error);
    process.exitCode = 1;
  } finally {
    fixture.state.held?.();
    await driver.abort();
    await new Promise(resolve => {
      fixture.server.close(resolve);
      fixture.server.closeAllConnections();
    });
    report.modelRequests = fixture.state.requests;
    report.fixtureFailures = fixture.state.failures;
    const evidence = path.join(out, "result.json");
    fs.writeFileSync(evidence, JSON.stringify(report, null, 2));
    for (const item of report.cases) console.log("PASS " + item);
    console.log(evidence);
  }
}

if (process.versions.electron && process.type === "browser") mountDesktop();
else run().catch(error => { console.error(error); process.exitCode = 1; });
