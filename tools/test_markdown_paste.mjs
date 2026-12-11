// 单元测试：校验 `desktop/renderer-v2/src/markdownPaste.ts` 的 Markdown 粘贴自动转 `.md` 附件逻辑与还原逻辑。
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const ts = require(path.join(repoRoot, "desktop/renderer-v2/node_modules/typescript"));

// 动态把 markdownPaste.ts 转译成 ESM 模块，免去额外编译步骤即可在任意 Node 20+ 运行。
const sourcePath = path.join(repoRoot, "desktop/renderer-v2/src/markdownPaste.ts");
const sourceText = fs.readFileSync(sourcePath, "utf8");
const transpiled = ts.transpileModule(sourceText, {
  compilerOptions: {
    module: ts.ModuleKind.ESNext,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;
const moduleUrl = "data:text/javascript;base64," + Buffer.from(transpiled, "utf8").toString("base64");
const { countMarkdownSignals, detectMarkdownPaste, insertRestoredPaste } = await import(moduleUrl);

function runTests() {
  // 1. 普通短句与少量几行代码不应误触发转换。
  assert.equal(detectMarkdownPaste("你好，帮我看看这段报错"), null);
  assert.equal(detectMarkdownPaste("# 简短标题\n\n- 条目一\n- 条目二"), null);

  // 2. 达到 ≥ 20 行且含 ≥ 2 项 Markdown 特征时自动转换，并按首条 # 标题推断合法文件名。
  const structuredMd = [
    "# 架构改造 / 方案: <Alpha>?",
    "",
    "说明段落。",
    "",
    "## 清单",
    "- 第一步：极速通道",
    "- 第二步：队列防卡",
    "- 第三步：Markdown 自动转附件",
    "",
    "```ts",
    "export const ok = true;",
    "```",
    "",
    "| 项目 | 状态 |",
    "| --- | --- |",
    "| P1 | 完成 |",
    "| P2 | 完成 |",
    "| P3 | 完成 |",
    "",
    "> 备注：支持一键改为直接粘贴正文。",
    "",
  ].join("\n");
  assert.ok(countMarkdownSignals(structuredMd) >= 4);
  const detected = detectMarkdownPaste(structuredMd);
  assert.ok(detected, "structured Markdown >= 20 lines should convert");
  assert.equal(detected.reason, "markdown");
  assert.equal(detected.fileName, "架构改造 方案 Alpha.md");
  assert.equal(detected.file.name, "架构改造 方案 Alpha.md");
  assert.equal(detected.file.type, "text/markdown");

  // 3. 重名文件自动按大小写不敏感递增 -2、-3。
  const deduped = detectMarkdownPaste(structuredMd, ["架构改造 方案 Alpha.md", "架构改造 方案 alpha-2.md"]);
  assert.ok(deduped);
  assert.equal(deduped.fileName, "架构改造 方案 Alpha-3.md");

  // 4. Windows 保留设备名标题（如 CON / NUL）回退到默认文件名「粘贴文档.md」。
  const reservedTitle = "# CON\n\n" + Array.from({ length: 24 }, (_, i) => `- item ${i}`).join("\n");
  const reserved = detectMarkdownPaste(reservedTitle);
  assert.ok(reserved);
  assert.equal(reserved.fileName, "粘贴文档.md");

  // 5. 超长纯文本（≥ 4000 字或 ≥ 100 行）即使没有 Markdown 语法也会转成 `.md`。
  const longPlain = Array.from({ length: 105 }, (_, i) => `纯文本日志行 ${i + 1}`).join("\n");
  const detectedLong = detectMarkdownPaste(longPlain);
  assert.ok(detectedLong);
  assert.equal(detectedLong.reason, "long");
  assert.equal(detectedLong.fileName, "粘贴文档.md");

  // 6. 一键撤回「改为直接粘贴正文」按原选区准确还原，或在无法定位时安全追加。
  assert.equal(insertRestoredPaste("请看：结束", "【正文】", { start: 3, end: 3 }), "请看：【正文】结束");
  assert.equal(insertRestoredPaste("请看旧内容结束", "新内容", { start: 2, end: 5 }), "请看新内容结束");
  assert.equal(insertRestoredPaste("已有前文", "补充段落"), "已有前文\n\n补充段落");
  assert.equal(insertRestoredPaste("", "独立正文"), "独立正文");

  // 7. 等导入期间编辑了原选区或移动了两边内容，保留整份修改稿再追加原文。
  const before = "请看旧内容结束";
  const range = { start: 2, end: 5 };
  assert.equal(insertRestoredPaste(before, "新内容", range, before), "请看新内容结束");
  assert.equal(
    insertRestoredPaste("请看后来修改的内容结束  ", "新内容", range, before),
    "请看后来修改的内容结束  \n\n新内容",
  );

  // 8. 围栏代码块里的 `# 注释` 不得被误当成文档标题命名。
  const fencedShell = [
    "这是一份不带一级标题的合并说明，用来确认代码块里的井号注释不会被抓成文件名。",
    "",
    "```powershell",
    "# 方式一：两个分支一起合（推荐）",
    "git checkout master",
    "git merge --ff-only feature",
    "```",
    "",
    ...Array.from({ length: 18 }, (_, i) => `- 清单项 ${i + 1}`),
  ].join("\n");
  const fromFenced = detectMarkdownPaste(fencedShell);
  assert.ok(fromFenced);
  assert.equal(fromFenced.fileName, "粘贴文档.md");

  console.log("PASS markdownPaste unit tests (8/8)");
}

runTests();
