// Exercise the real draft button, form, and conversation send paths without an external model.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const Module = require("node:module");
const {once} = require("node:events");
const os = require("node:os");
const path = require("node:path");
const {Driver, wait} = require("./electron_cdp.cjs");

const source = path.resolve(process.env.MODOT_DELEGATION_SOURCE || path.join(__dirname, ".."));
const threadRoute = "/api/v2/conversations/threads";
const model = "delegation-local-fixture";
// Inventory observed at the old draft entry; keep existing read, check and question capabilities.
const draftTools = [
  "ask_human","inspect_code","propose_delegation","read_action_evidence","read_check_output",
  "read_code_history","read_context_history","read_conversation_dialogue","read_memory_tree",
  "read_project_activity","read_project_resource","run_project_check","search_project_code",
];
const firstNote = "已保存扫描报告的待确认约定";
const retryNote = "已保存重试后的待确认版本";
const question = "刚才那份扫描报告的约定，验收人应先看什么？";
const clarification = "先核对报告是否列明目录范围及扫描时间。";
const waitQuestion = "这份只读约定是否还应记录空目录？";
const waitAnswer = "要记录空目录，先不用保存新版本。";
const waitDone = "已记录你对空目录的补充说明。";
const initialSpec = {
  goal:"扫描报告初始约定", boundaries:"只使用本会话资料，不保存项目文件",
  criteria:[{id:"human",kind:"manual",text:"由用户核查报告"}],maxRounds:4,modelCalls:28,
};
const proposedSpec = {
  goal:"扫描报告只读检查约定", boundaries:"只读取已授权资料，避免改动项目文件，不自动接受",
  criteria:[{id:"coverage",kind:"manual",text:"验收人核对目录范围及扫描时间"}],maxRounds:3,modelCalls:18,
};
const recoveredSpec = {
  ...proposedSpec,
  goal:"扫描报告的重试版本",
  criteria:[{id:"coverage",kind:"manual",text:"验收人逐项核对范围、时间和遗漏情况"}],
};

function startDesktop() {
  const {app, BrowserWindow, dialog} = require("electron");
  const report = {electron:process.versions.electron, windows:[], shown:0, dialogs:0};
  for (const method of ["show","showInactive"]) {
    BrowserWindow.prototype[method] = () => {report.shown++;throw Error("Visible test window blocked");};
  }
  for (const method of ["showOpenDialog","showOpenDialogSync","showSaveDialog","showSaveDialogSync",
                        "showMessageBox","showMessageBoxSync","showErrorBox"]) {
    dialog[method] = () => {report.dialogs++;throw Error("Native test dialogue blocked");};
  }
  app.on("browser-window-created", (_,win) => {
    report.windows.push({visible:win.isVisible(),offscreen:win.webContents.isOffscreen()});
  });
  app.on("will-quit", () => fs.writeFileSync(
    path.join(process.env.MODOT_DELEGATION_TEST_OUTPUT,"offscreen.json"),JSON.stringify(report,null,2),
  ));
  const main = path.join(source,"desktop","main.js");
  const compile = Module.prototype._compile;
  Module.prototype._compile = function(code,filename) {
    if (filename === main) {
      const marker = "webPreferences: {";
      assert.ok(code.includes(marker));
      code = code.replace(marker,marker + "\n      offscreen: true,");
    }
    return compile.call(this,code,filename);
  };
  require(main);
}

function answer(res, body, content, tool) {
  const finish = tool ? "tool_calls" : "stop";
  const choice = tool ? {content:null,tool_calls:[tool]} : {content};
  if (!body.stream) {
    res.writeHead(200,{"content-type":"application/json"});
    res.end(JSON.stringify({id:"local-delegation",model,choices:[{
      index:0,message:{role:"assistant",...choice},finish_reason:finish,
    }]}));
    return;
  }
  const delta = tool ? {tool_calls:[{index:0,...tool}]} : {content};
  const chunk = (part, reason) => "data: " + JSON.stringify({
    id:"local-delegation",model,choices:[{index:0,delta:part,finish_reason:reason}],
  }) + "\n\n";
  res.writeHead(200,{"content-type":"text/event-stream"});
  res.end(chunk(delta,null) + chunk({},finish) + "data: [DONE]\n\n");
}

async function startProvider() {
  const state = {expected:[], requests:[], failures:[]};
  const server = http.createServer(async (req,res) => {
    try {
      if (req.method === "GET") {
        res.writeHead(200,{"content-type":"application/json"});
        res.end(JSON.stringify({data:[{id:model}]}));
        return;
      }
      assert.equal(req.url,"/v1/chat/completions");
      let raw="";
      for await (const chunk of req) raw += chunk;
      const body=JSON.parse(raw);
      const step=state.expected.shift();
      assert.ok(step,"fixture received a model request outside an explicitly tested UI action");
      const messages=body.messages;
      const tools=(body.tools || []).map(item => item.function.name);
      const includesUser=value=>messages.some(item => item.role === "user" && JSON.stringify(item.content).includes(value));
      state.requests.push({step:step.kind,tools});
      if (step.kind === "followup") {
        assert.ok(includesUser(question),"natural follow-up must reach the model");
        assert.ok(includesUser(firstNote) && includesUser("previous-public-exchange"),
          "the completed draft's public reply must remain visible to the follow-up");
        assert.ok(!messages.some(item => item.tool_calls?.some(call => call.function.name === "propose_delegation")),
          "ordinary follow-up must not replay the private draft tool call");
        assert.ok(!tools.includes("propose_delegation"),"ordinary work must use regular L0 tools");
        answer(res,body,clarification);
        return;
      }
      assert.deepEqual([...tools].sort(),draftTools,"the migrated draft keeps the old tool inventory");
      if (step.kind === "pause") {
        assert.ok(tools.includes("ask_human"));
        answer(res,body,"",{
          id:"local-draft-question",type:"function",
          function:{name:"ask_human",arguments:JSON.stringify({question:waitQuestion,options:[]})},
        });
        return;
      }
      if (step.kind === "resume") {
        assert.ok(includesUser(waitAnswer),"the composer answer reaches the waiting run");
        assert.ok(JSON.stringify(messages).includes(waitQuestion),
          "the resumed draft keeps the question with its answer");
        answer(res,body,waitDone);
        return;
      }
      if (step.kind === "declined") {
        res.writeHead(400,{"content-type":"application/json"});
        res.end(JSON.stringify({error:{message:"固定夹具拒绝本次起草",type:"invalid_request_error"}}));
        return;
      }
      if (step.kind === "proposal") {
        assert.ok(messages.some(item => JSON.stringify(item.content).includes(step.before.versions.at(-1).spec.goal)),
          "the draft must receive the current agreement");
        answer(res,body,"",{
          id:"proposal-" + state.requests.length,type:"function",
          function:{name:"propose_delegation",arguments:JSON.stringify({
            job_id:step.before.id,expected_revision:step.before.revision,spec:step.spec,
          })},
        });
        return;
      }
      assert.equal(step.kind,"receipt");
      const rawReceipt=messages.findLast(item => item.role === "tool")?.content;
      assert.ok(typeof rawReceipt === "string","the proposal must return an actual tool receipt");
      const receipt=JSON.parse(rawReceipt);
      assert.equal(receipt.ok,true);
      assert.equal(receipt.delegation.id,step.before.id);
      assert.ok(receipt.delegation.pendingVersion);
      state.requests.at(-1).pendingVersion=receipt.delegation.pendingVersion;
      answer(res,body,step.note);
    } catch(error) {
      state.failures.push(error.message);
      res.writeHead(500,{"content-type":"application/json"});
      res.end(JSON.stringify({error:{message:"Unexpected fixture request"}}));
    }
  });
  server.listen(0,"127.0.0.1");
  await once(server,"listening");
  return {server,state,endpoint:"http://127.0.0.1:" + server.address().port + "/v1"};
}

async function exercise(driver, provider, data, report) {
  const q=JSON.stringify;
  const dialog=".settings-dialog";
  const pane='[aria-label="持续委托约定"]';
  const editor='[aria-label="编辑委托约定"]';
  const element=s => "document.querySelector(" + q(s) + ")";
  const text=(s,value) => element(s) + "?.textContent.includes(" + q(value) + ")";
  async function check(expression, label) {
    try {
      return await wait(() => driver.evaluate(expression),15000);
    } catch (error) {
      const contents=await driver.evaluate(
        'document.querySelector(".settings-dialog,.application-surface:not([hidden])")?.innerText.slice(0,1600)',
      ).catch(() => null);
      throw Error(label + (contents ? "\n"+contents : ""),{cause:error});
    }
  }
  async function click(selector) {
    await check(element(selector) + "?.checkVisibility() && !" + element(selector) + ".disabled",selector);
    await driver.evaluate(element(selector)+".click()");
  }
  function button(label, area=".delegation-control") {
    const target="Array.from(document.querySelectorAll(" + q(area+" button") + ")).find(button=>"
      + "(button.textContent.trim()==="+q(label)+" || button.getAttribute('aria-label')==="+q(label)+") && button.checkVisibility() && !button.disabled)";
    return (async () => {
      await check("!!("+target+")",label);
      await driver.evaluate(target+".click()");
    })();
  }
  async function write(selector,value) {
    const target=element(selector);
    await check(target+"?.checkVisibility()",selector);
    await driver.evaluate("(()=>{const field="+target+";const type=Object.getPrototypeOf(field);"
      +"Object.getOwnPropertyDescriptor(type,'value').set.call(field,"+q(String(value))+");"
      +"field.dispatchEvent(new Event('input',{bubbles:true}));})()");
  }
  async function api(route,body,status=200) {
    const reply=await driver.request(route,body);
    assert.equal(reply.status,status,route + " returned " + reply.status);
    return reply.body;
  }

  const legacyId="old-delegation-l4-fixture";
  const legacyPath=path.join(data,"runs","jobs",legacyId);
  fs.mkdirSync(legacyPath,{recursive:true});
  const workspace=path.join(report.out,"owned-legacy-folder");
  fs.mkdirSync(workspace);
  fs.writeFileSync(path.join(legacyPath,"job.json"),JSON.stringify({crew:"l4",cwd:workspace}));
  fs.writeFileSync(path.join(legacyPath,"task.md"),"可保留的旧委托任务记录\n");
  const oldBytes=fs.readFileSync(path.join(legacyPath,"job.json"));
  const oldTask=fs.readFileSync(path.join(legacyPath,"task.md"));
  const oldRoute="/api/jobs/"+legacyId;
  assert.equal((await api(oldRoute)).job.crew,"l4");

  const thread=await api(threadRoute,{title:"原生起草路径验收"});
  const conversation=threadRoute+"/"+thread.id;
  const collection=conversation+"/delegations";
  const job=async () => (await api(collection)).current;
  const runtime=async () => (await api(conversation+"/progress")).runtime;
  const execution=async () => (await api(conversation+"/execution")).current;
  const preference=(await api(conversation+"/execution")).next;
  await api(conversation+"/execution",{
    expectedRevision:preference.revision,crew:"l0",maxTurns:0,modelCalls:9,charter:"off",
  });
  async function idle(count) {
    await wait(async () => provider.requests.length>=count && !(await runtime()).active,25000);
    assert.equal(provider.requests.length,count,"fixture request count changed");
    assert.deepEqual(provider.failures,[]);
  }
  async function openTask() {
    if (!await driver.evaluate(element(dialog)+"?.checkVisibility()")) await click(".application-settings-trigger");
    await click("#tab-resources");
    await click('#settings-resources [data-workflow-target="task"]');
    if (!await driver.evaluate(element(".delegation-control")+"?.open")) await click(".delegation-control summary");
  }
  async function inspectNative(purpose) {
    const current=await execution();
    assert.equal(current.config.crew,"l0");
    assert.equal(current.config.purpose,purpose);
    const name=path.join(data,"runs",thread.id,"execution-runs",current.runId+".json");
    const record=JSON.parse(fs.readFileSync(name,"utf8"));
    assert.equal(record.runId,current.runId);
    if (purpose==="delegation_draft") {
      assert.equal(record.entry,"native_l0","record the actual selected executor entry, not just the configured crew");
      assert.equal(current.config.modelCalls,6);
    } else {
      const session=JSON.parse(fs.readFileSync(path.join(data,"runs",thread.id,"session.json"),"utf8"));
      assert.equal(session.executorCompletion.runId,current.runId,"the ordinary exchange settles through ExecutorCore");
    }
    report.nativeRuns.push({id:record.runId,purpose,entry:"native_l0",usedCalls:record.usedCalls});
    return current.runId;
  }
  async function verifyProposal(before,spec,versionCount) {
    const current=await job();
    assert.equal(current.id,before.id);
    assert.equal(current.activeVersion,null);
    assert.equal(current.versions.length,versionCount);
    assert.deepEqual(current.versions.slice(0,before.versions.length),before.versions);
    const pending=current.versions.find(row => row.id===current.pendingVersion);
    assert.equal(pending.actor,"agent");
    assert.deepEqual(pending.spec,spec);
    await check(text(pane,spec.goal)+" && "+text(pane,current.pendingVersion),"Render the new pending agreement");
    return current;
  }
  async function verifyEditor(spec) {
    await button("修改为新约定");
    await check(element(editor+' [aria-label="委托目标"]') + "?.value===" + q(spec.goal),"Fill the editor from the selected pending version");
    const fields=[
      ['[aria-label="委托目标"]',spec.goal],
      ['[aria-label="委托边界"]',spec.boundaries],
      ['fieldset textarea',spec.criteria[0].text],
      ['[aria-label="委托总轮次"]',spec.maxRounds],
      ['[aria-label="委托总调用预算"]',spec.modelCalls],
    ];
    for (const [selector,expected] of fields) {
      assert.equal(await driver.evaluate(element(editor+" "+selector)+".value"),String(expected),selector);
    }
    await button("取消编辑");
  }
  const requestDraft=()=>button("请 Agent 补全约定");

  await driver.evaluate("window.workbench.displayLanguage('zh-CN')");
  await driver.page.call("Page.reload");
  await check("document.documentElement.lang==='zh-CN'","Load the Chinese test UI");
  await click('[data-conversation-id="'+thread.id+'"] > button');
  await check(text(".conversation-header",thread.title),"Open the fixture conversation");
  await openTask();
  await button("建立委托草案");
  await write(editor+' [aria-label="委托目标"]',initialSpec.goal);
  await write(editor+' [aria-label="委托边界"]',initialSpec.boundaries);
  await write(editor+" fieldset textarea",initialSpec.criteria[0].text);
  await write(editor+' [aria-label="委托总调用预算"]',initialSpec.modelCalls);
  await button("保存待确认约定");
  await check(text(pane,initialSpec.goal),"Save the user's first agreement version");
  const initial=await job();
  assert.equal(initial.versions[0].actor,"human");
  assert.equal(initial.activeVersion,null);

  provider.expected.push({kind:"proposal",before:initial,spec:proposedSpec},{kind:"receipt",before:initial,note:firstNote});
  await requestDraft();
  await idle(2);
  const native=await inspectNative("delegation_draft");
  const first=await verifyProposal(initial,proposedSpec,2);
  await verifyEditor(proposedSpec);
  report.cases.push("The real draft button uses native L0, produces exactly one unconfirmed version and fills all editor fields");

  await click(".settings-dialog header button");
  await check(text(".agent-messages",firstNote),"The public draft outcome appears in the original conversation");
  provider.expected.push({kind:"followup"});
  await driver.type(question);
  await button("发送",".agent-dialogue");
  await idle(3);
  await check(text(".agent-messages",clarification),"Follow-up answer appears in the same conversation");
  assert.notEqual(await inspectNative("execute"),native);
  assert.deepEqual((await job()).versions,first.versions);
  report.cases.push("The ordinary follow-up receives the public draft exchange without replaying its proposal or changing the agreement");

  await openTask();
  provider.expected.push({kind:"declined"});
  await requestDraft();
  await idle(4);
  const failed=await inspectNative("delegation_draft");
  assert.notEqual(failed,native);
  assert.deepEqual((await job()).versions,first.versions);
  await check(text(pane,proposedSpec.goal),"A rejected draft still shows the previous pending version");

  provider.expected.push({kind:"proposal",before:first,spec:recoveredSpec},{kind:"receipt",before:first,note:retryNote});
  await requestDraft();
  await idle(6);
  assert.notEqual(await inspectNative("delegation_draft"),failed);
  const recovered=await verifyProposal(first,recoveredSpec,3);
  await click(".settings-dialog header button");
  await check(text(".agent-messages",retryNote),"Retry result appears in the original conversation");
  report.cases.push("Provider refusal leaves the draft unchanged and an explicit retry produces a new unconfirmed version");

  await openTask();
  provider.expected.push({kind:"pause"});
  await requestDraft();
  await idle(7);
  await inspectNative("delegation_draft");
  await click(".settings-dialog header button");
  await check(text(".agent-messages",waitQuestion),"The draft question is visible in the original conversation");
  provider.expected.push({kind:"resume"});
  await driver.type(waitAnswer);
  await button("发送",".agent-dialogue");
  await idle(8);
  await inspectNative("delegation_draft");
  await check(text(".agent-messages",waitDone),"The resumed draft reports the answer");
  assert.deepEqual((await job()).versions,recovered.versions);
  report.cases.push("Answering a draft question resumes the restricted native draft without publishing another version");

  assert.equal((await api(oldRoute)).job.crew,"l4");
  assert.equal((await api(oldRoute+"/run",{},410)).code,"execution_retired");
  assert.ok(oldBytes.equals(fs.readFileSync(path.join(legacyPath,"job.json"))));
  assert.ok(oldTask.equals(fs.readFileSync(path.join(legacyPath,"task.md"))));
  assert.deepEqual(provider.expected,[]);
  assert.equal(provider.requests.length,8);
  report.cases.push("Old L4 job records remain readable and byte-identical, while their retired launch route stays closed");
}

async function run() {
  const out=fs.mkdtempSync(path.join(process.env.MODOT_DELEGATION_RUNS || os.tmpdir(),"modot-native-draft-"));
  const data=path.join(out,"data");
  const result={out,source,cases:[],nativeRuns:[],passed:false};
  const {findPython}=require(path.join(source,"desktop","find-python.cjs"));
  const python=findPython()?.exe;
  assert.ok(python,"Set HARNESS_PYTHON to a real Python runtime");
  const provider=await startProvider();
  const driver=new Driver({
    exe:process.env.HARNESS_ELECTRON || path.join(source,"desktop/node_modules/electron/dist/electron.exe"),
    out,entry:__filename,
    env:{
      HARNESS_DATA:data,HARNESS_UI:"v2",HARNESS_PYTHON:python,HARNESS_GIT:process.env.HARNESS_GIT,
      HARNESS_BASE_URL:provider.endpoint,HARNESS_MODEL:model,HARNESS_API_KEY:"fixture-local",
      HARNESS_CTX:"131072",PYTHONUTF8:"1",PYTHONDONTWRITEBYTECODE:"1",
      MODOT_DELEGATION_SOURCE:source,MODOT_DELEGATION_TEST_OUTPUT:out,
    },
  });
  try {
    await driver.start();
    await exercise(driver,provider.state,data,result);
    await driver.close();
    result.offscreen=JSON.parse(fs.readFileSync(path.join(out,"offscreen.json"),"utf8"));
    assert.ok(result.offscreen.windows.length);
    assert.ok(result.offscreen.windows.every(win => win.offscreen && !win.visible));
    assert.equal(result.offscreen.shown+result.offscreen.dialogs,0);
    result.cases.push("The installed Electron runtime shows no window and opens no native dialog");
    result.passed=true;
  } catch(error) {
    result.error=error.stack;
    console.error(error);
    process.exitCode=1;
  } finally {
    await driver.abort();
    await new Promise(resolve => provider.server.close(resolve));
    result.requests=provider.state.requests;
    result.providerFailures=provider.state.failures;
    const evidence=path.join(out,"result.json");
    fs.writeFileSync(evidence,JSON.stringify(result,null,2));
    for (const item of result.cases) console.log("PASS "+item);
    console.log(evidence);
  }
}

if (process.versions.electron && process.type==="browser") startDesktop();
else run().catch(error => {console.error(error);process.exitCode=1;});
