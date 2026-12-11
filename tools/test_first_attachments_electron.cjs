// Start an isolated desktop and capture only the requests to a local provider.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { once } = require("node:events");

if (process.versions.electron && process.type === "browser") {
  const { app } = require("electron");
  app.on("browser-window-created", (_event, win) => {
    win.on("show", () => {
      win.hide();
      process.exitCode = 1;
      console.error("The isolated test window became visible");
    });
  });
  require("../desktop/main.js");
} else {
  run().catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}

async function run() {
  const { Driver, wait } = require("./electron_cdp.cjs");
  const out = fs.mkdtempSync(path.join(process.env.MODOT_TEST_OUTPUT || os.tmpdir(), "modot-first-attachments-"));
  const exe = process.env.HARNESS_ELECTRON || require("../desktop/node_modules/electron");
  const requests = [];
  const provider = http.createServer(async (req, res) => {
    if (req.method === "GET") {
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({data: [{ id: "attachment-fixture" }]}));
      return;
    }
    let payload = "";
    for await (const chunk of req) payload += chunk;
    const body = JSON.parse(payload);
    requests.push(body);
    const content = "Attachment fixture finished.";
    if (body.stream) {
      res.writeHead(200, {"Content-Type": "text/event-stream"});
      res.end("data: " + JSON.stringify({id: "attachment-fixture",
        choices: [{index: 0, delta: {content}, finish_reason: "stop"}]}) + "\n\ndata: [DONE]\n\n");
      return;
    }
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({id: "attachment-fixture",
      choices: [{index: 0, message: {role: "assistant", content}, finish_reason: "stop"}]}));
  });
  provider.listen(0, "127.0.0.1");
  await once(provider, "listening");
  const driver = new Driver({exe, out, entry: __filename, env: {
    HARNESS_DATA: path.join(out, "data"),
    HARNESS_BASE_URL: "http://127.0.0.1:" + provider.address().port + "/v1",
    HARNESS_MODEL: "attachment-fixture",
    HARNESS_API_KEY: "local-fixture",
    HARNESS_PYTHON: process.env.HARNESS_PYTHON,
    HARNESS_GIT: process.env.HARNESS_GIT,
    HARNESS_SANDBOX_PYTHON_ROOT: process.env.HARNESS_SANDBOX_PYTHON_ROOT,
    HARNESS_ATTACHMENT_COUNT: "4",
    PYTHONDONTWRITEBYTECODE: "1",
  }});
  const firstQuestion = "FIRST_ATTACHMENT_FIXTURE Compare the three selected files.";
  const threads = "/api/v2/conversations/threads";
  const names = ["fixture-accepted.txt", "fixture-unavailable.txt", "fixture-not-attempted.txt"];
  const files = names.map(name => {
    const filename = path.join(out, name);
    fs.writeFileSync(filename, name + "\n");
    return filename;
  });
  const request = async endpoint => {
    const result = await driver.request(endpoint);
    assert.equal(result.status, 200, JSON.stringify(result.body));
    return result.body;
  };
  const js = expression => driver.evaluate(expression);
  const pasteText = (text, start, end) => js(`(() => {
    const composer = document.querySelector("#agent-composer");
    composer.setSelectionRange(${start}, ${end});
    const data = new DataTransfer();
    data.setData("text/plain", ${JSON.stringify(text)});
    return !composer.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, cancelable: true, clipboardData: data}));
  })()`);
  const submit = () => wait(() => js(`(() => {
    const button = document.querySelector("#go");
    if (!button || button.disabled) return false;
    button.click();
    return true;
  })()`), 10000);
  let moved = false;
  try {
    await driver.start();
    await wait(() => js("!!document.querySelector('.new-conversation-setup')"));
    const {root: document} = await driver.page.call("DOM.getDocument");
    const {nodeId} = await driver.page.call("DOM.querySelector", {
      nodeId: document.nodeId,
      selector: 'input[type="file"]',
    });
    assert.notEqual(nodeId, 0);
    await driver.page.call("DOM.setFileInputFiles", {nodeId, files});
    await wait(() => js("document.querySelectorAll('.new-conversation-setup .attachment-name').length === 3"));
    await driver.type(firstQuestion);
    fs.renameSync(files[1], files[1] + ".moved");
    moved = true;
    await submit();
    const created = await wait(async () => (await request(threads)).threads.find(thread => thread.title === firstQuestion));
    const attachmentRoute = threads + "/" + created.id + "/attachments";
    const attachments = async () => (await request(attachmentRoute)).attachments;
    await wait(() => js(`document.querySelector("#composer-feedback")?.textContent.includes(${JSON.stringify(names[1])})`));
    assert.equal(await js('document.querySelector("#agent-composer").value'), firstQuestion);
    const partiallyReady = await attachments();
    assert.deepEqual(partiallyReady.map(item => item.name), [names[0]]);
    assert.equal(partiallyReady[0].storage, "local_reference");
    assert.equal(requests.length, 0, "do not send the first question with missing attachments");

    fs.renameSync(files[1] + ".moved", files[1]);
    moved = false;
    await submit();
    await wait(() => requests.length);
    assert.equal(requests.length, 1);
    const wire = JSON.stringify(requests[0].messages);
    assert.ok(wire.includes(firstQuestion));
    for (const name of names) assert.ok(wire.includes(name), name + " absent from first request");
    const ready = await attachments();
    assert.deepEqual(ready.map(item => item.name), names);
    assert.ok(ready.every(item => item.storage === "local_reference"));
    assert.equal(ready[0].id, partiallyReady[0].id, "retry must reuse the accepted attachment");
    console.log("PASS first attachment failure preserves draft; retry sends all three and reuses the accepted ID");

    await wait(() => js("document.body.innerText.includes('Attachment fixture finished.')"));
    const before = "请看旧内容结束";
    const edited = "请看后来修改的内容结束";
    const markdown = "# Restore Clipboard\n\n" + "Markdown fixture. ".repeat(300);
    await driver.type(before);
    assert.equal(await pasteText(markdown, 2, 5), true);
    await wait(() => js("!!document.querySelector('.ui-toast-action')"));
    await driver.type(edited);
    await js("document.querySelector('.ui-toast-action').click()");
    await wait(() => js(`document.querySelector("#agent-composer").value === ${JSON.stringify(edited + "\n\n" + markdown)}`));
    assert.deepEqual((await attachments()).map(item => item.name), names);
    console.log("PASS Markdown undo preserves later draft edits and removes the converted attachment");

    const filler = await driver.request(attachmentRoute, { name: "fixture-capacity.txt", data: "VEVTVA==" });
    assert.equal(filler.status, 200);
    const rejectedMarkdown = "# Rejected Clipboard\n\n" + "Markdown fixture. ".repeat(300);
    await driver.type(before);
    assert.equal(await pasteText(rejectedMarkdown, 2, 5), true);
    await wait(() => js(`document.querySelector("#agent-composer").value === ${JSON.stringify(before.slice(0, 2) + rejectedMarkdown + before.slice(5))}`));
    assert.ok(await js("Array.from(document.querySelectorAll('.ui-toast[data-tone=danger]')).some(toast => toast.textContent.includes('Rejected Clipboard.md'))"));
    assert.deepEqual((await attachments()).map(item => item.name), [...names, "fixture-capacity.txt"]);
    assert.equal(requests.length, 1);
    console.log("PASS Markdown upload failure restores the clipboard text and reports the failed filename");
  } finally {
    if (moved) fs.renameSync(files[1] + ".moved", files[1]);
    await driver.close().catch(() => driver.abort());
    provider.closeAllConnections();
    await new Promise(resolve => provider.close(resolve));
    console.log(out);
  }
}
