/**
 * 输入框粘贴 Markdown / 富文本 / 超长文本自动转为 `.md` 附件的识别、HTML 转 Markdown 与命名工具。
 *
 * 在 Modot 对话输入框与新建会话首页的 `onPaste` 事件里调用：
 * - 普通短句或几行代码照常直接粘贴进输入框；
 * - 若剪贴板携带网页/文档阅读器复制的结构化 HTML（含标题、表格、代码块、列表等）而纯文本已被抹平，
 *   先用浏览器内置 `DOMParser` 无损还原为标准 GFM Markdown，避免表格塌成一行或丢失代码块围栏；
 * - 达到阈值（≥ 800 字或 ≥ 20 行且包含 ≥ 2 项 Markdown 结构特征，或任意 ≥ 4000 字 / ≥ 100 行长文本）时，
 *   自动封装成 `.md` 文件对象交给极速附件队列，同时保留原始粘贴文本供用户一键「改为直接粘贴正文」。
 */

/** 自动转成 `.md` 附件的识别结果。 */
export interface DetectedMarkdownPaste {
  /** 封装好的 `File` 对象（`type: "text/markdown"`）。 */
  file: File;
  /** 去重且过滤掉 Windows 非法字符后的 `.md` 文件名。 */
  fileName: string;
  /** 原始粘贴文本（供「改为直接粘贴正文」一键还原）。 */
  rawText: string;
  /** 写入 `.md` 文件的最终文本（原 Markdown 或由剪贴板 HTML 转换出的 GFM Markdown）。 */
  markdown: string;
  /** 触发原因：结构化 Markdown 或超长纯文本。 */
  reason: "markdown" | "long";
}

const MARKDOWN_MIN_CHARS = 800;
const MARKDOWN_MIN_LINES = 20;
const LONG_TEXT_MIN_CHARS = 4000;
const LONG_TEXT_MIN_LINES = 100;
const MAX_STEM_CHARS = 36;

/** 移出围栏代码块后再做标题/语法检查，防止 Shell/Python 代码里的 `# 注释` 被误认成文档标题。 */
function stripFencedCodeBlocks(text: string): string {
  return text.replace(/^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?^[ \t]*\1[ \t]*$/gm, "");
}

/**
 * 统计文本命中的 Markdown 结构特征类别数（最多 7 类）。
 *
 * @param text 已统一为 `\n` 换行的粘贴纯文本
 * @returns 命中的不同 Markdown 语法特征种类数
 */
export function countMarkdownSignals(text: string): number {
  let signals = 0;
  const outsideCode = stripFencedCodeBlocks(text);
  // 1. ATX 标题（# / ## / ### ...，跳过围栏代码块内部注释）
  if (/^#{1,6}\s+\S/m.test(outsideCode)) signals++;
  // 2. 围栏代码块（```）
  if (/^[ \t]*```[\w-]*[ \t]*$/m.test(text)) signals++;
  // 3. Markdown 表格分隔行
  if (/^\|.+\|\s*\n\|[\s:|-]+\|/m.test(outsideCode)) signals++;
  // 4. 无序列表或任务清单（至少 2 行，避免单个短横线误判）
  if ((outsideCode.match(/^\s*[-*+]\s+(?:\[[ xX]\]\s+)?\S/gm)?.length ?? 0) >= 2) signals++;
  // 5. 有序列表（至少 2 行）
  if ((outsideCode.match(/^\s*\d+\.\s+\S/gm)?.length ?? 0) >= 2) signals++;
  // 6. 引用块（> ...）
  if (/^>\s+\S/m.test(outsideCode)) signals++;
  // 7. 分隔线或至少 2 个 Markdown 链接
  if (/^---+\s*$/m.test(outsideCode) || (outsideCode.match(/\[[^\]]+\]\([^)\s]+\)/g)?.length ?? 0) >= 2) signals++;
  return signals;
}

/** 判断纯文本本身是否已经包含原始 Markdown 源码语法（例如从编辑器直接复制 `.md` 原文）。 */
function looksLikeRawMarkdownSource(text: string): boolean {
  if (/^[ \t]*```[\w-]*[ \t]*$/m.test(text)) return true;
  if (/^\|.+\|\s*\n\|[\s:|-]+\|/m.test(text)) return true;
  if (/^#{2,6}\s+\S/m.test(text)) return true;
  if ((text.match(/\[[^\]]+\]\([^)\s]+\)/g)?.length ?? 0) >= 2) return true;
  return false;
}

const SKIP_HTML_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "BUTTON", "TEMPLATE", "HEAD"]);
const STANDALONE_CODE_LANGUAGES = new Set([
  "bash", "c", "c#", "c++", "console", "cpp", "csharp", "css", "diff", "dockerfile", "go", "html",
  "ini", "java", "javascript", "js", "json", "jsx", "kotlin", "lua", "markdown", "md", "mermaid",
  "php", "plaintext", "plain-text", "powershell", "ps1", "py", "python", "r", "ruby", "rust",
  "sh", "shell", "sql", "swift", "text", "toml", "ts", "tsx", "typescript", "xml", "yaml", "yml", "zsh",
]);
const BLOCK_HTML_TAGS = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "DD", "DETAILS", "DIALOG", "DIV", "DL", "DT",
  "FIELDSET", "FIGCAPTION", "FIGURE", "FOOTER", "FORM", "H1", "H2", "H3", "H4", "H5", "H6",
  "HEADER", "HR", "LI", "MAIN", "NAV", "OL", "P", "PRE", "SECTION", "SUMMARY", "TABLE", "UL",
]);

function skipHtmlElement(element: Element): boolean {
  return SKIP_HTML_TAGS.has(element.tagName.toUpperCase())
    || element.getAttribute("aria-hidden") === "true" || element.getAttribute("role") === "button";
}

function collapseInlineWhitespace(value: string): string {
  return value.replace(/\u00a0/g, " ").replace(/[\t\r\n ]+/g, " ");
}

function wrapEmphasis(content: string, marker: string): string {
  const lead = content.match(/^\s*/)?.[0] ?? "";
  const trail = content.match(/\s*$/)?.[0] ?? "";
  const core = content.trim();
  if (!core) return content;
  return `${lead}${marker}${core}${marker}${trail}`;
}

function formatInlineCode(raw: string): string {
  const text = raw.replace(/\u00a0/g, " ").replace(/\r\n?/g, "\n").replace(/\n+/g, " ");
  if (!text) return "";
  const longestRun = Math.max(0, ...(text.match(/`+/g) ?? []).map(s => s.length));
  const fence = "`".repeat(longestRun + 1);
  const needsPad = text.startsWith("`") || text.endsWith("`");
  return needsPad ? `${fence} ${text} ${fence}` : `${fence}${text}${fence}`;
}

function detectCodeLanguage(pre: Element): string {
  const code = pre.querySelector("code");
  const candidates = [
    code?.getAttribute("data-language"),
    code?.getAttribute("data-lang"),
    pre.getAttribute("data-language"),
    pre.getAttribute("data-lang"),
    code?.className,
    pre.className,
  ];
  for (const raw of candidates) {
    if (!raw) continue;
    const match = raw.match(/(?:^|\s)(?:language-|lang-)([A-Za-z0-9_+#.-]+)/i);
    if (match) return match[1].toLowerCase();
    if (/^[A-Za-z0-9_+#.-]{1,24}$/.test(raw.trim())) return raw.trim().toLowerCase();
  }
  return "";
}

function renderInlineChildren(node: Node): string {
  let out = "";
  for (const child of Array.from(node.childNodes)) {
    out += renderInlineNode(child);
  }
  return out;
}

function renderInlineNode(node: Node): string {
  if (node.nodeType === 3) {
    return collapseInlineWhitespace(node.textContent ?? "");
  }
  if (node.nodeType !== 1) return "";
  const el = node as Element;
  const tag = el.tagName.toUpperCase();
  if (skipHtmlElement(el)) {
    return "";
  }
  if (tag === "BR") return "\n";
  if (tag === "CODE") return formatInlineCode(el.textContent ?? "");
  if (tag === "STRONG" || tag === "B") return wrapEmphasis(renderInlineChildren(el), "**");
  if (tag === "EM" || tag === "I") return wrapEmphasis(renderInlineChildren(el), "*");
  if (tag === "DEL" || tag === "S" || tag === "STRIKE") return wrapEmphasis(renderInlineChildren(el), "~~");
  if (tag === "A") {
    const label = renderInlineChildren(el).trim();
    const href = (el.getAttribute("href") ?? "").trim();
    if (!label) return "";
    if (!href || /^javascript:/i.test(href) || href === "#") return label;
    return `[${label}](${href})`;
  }
  if (tag === "IMG") {
    const alt = (el.getAttribute("alt") ?? "").trim();
    return alt;
  }
  return renderInlineChildren(el);
}

function renderTable(table: Element): string {
  const rowEls = Array.from(table.querySelectorAll("tr"));
  const rows: string[][] = [];
  for (const tr of rowEls) {
    // 跳过嵌套表格里的行，只处理当前表直属单元格
    if (tr.closest("table") !== table) continue;
    const cells = Array.from(tr.children)
      .filter(cell => cell.tagName === "TH" || cell.tagName === "TD")
      .map(cell => renderInlineChildren(cell).replace(/\s*\n\s*/g, " ").replace(/\|/g, "\\|").trim());
    if (cells.length) rows.push(cells);
  }
  if (!rows.length) return "";
  const colCount = Math.max(...rows.map(r => r.length));
  const normalizeRow = (cells: string[]) => {
    const padded = [...cells];
    while (padded.length < colCount) padded.push("");
    return `| ${padded.join(" | ")} |`;
  };
  const header = normalizeRow(rows[0]);
  const divider = `| ${Array.from({ length: colCount }, () => "---").join(" | ")} |`;
  const body = rows.slice(1).map(normalizeRow);
  return [header, divider, ...body].join("\n") + "\n\n";
}

function renderList(list: Element, depth: number): string {
  const ordered = list.tagName.toUpperCase() === "OL";
  const start = Math.max(1, Number.parseInt(list.getAttribute("start") ?? "1", 10) || 1);
  const indent = "  ".repeat(depth);
  const lines: string[] = [];
  let index = 0;

  for (const child of Array.from(list.children)) {
    if (child.tagName.toUpperCase() !== "LI") continue;
    const checkbox = child.querySelector(":scope > input[type='checkbox']");
    const marker = ordered
      ? `${start + index}. `
      : checkbox
        ? ((checkbox as HTMLInputElement).checked || checkbox.hasAttribute("checked") ? "- [x] " : "- [ ] ")
        : "- ";
    index++;

    const inlineParts: string[] = [];
    const nestedBlocks: string[] = [];
    for (const part of Array.from(child.childNodes)) {
      if (part.nodeType === 1) {
        const el = part as Element;
        const tag = el.tagName.toUpperCase();
        if (tag === "INPUT" && el.getAttribute("type") === "checkbox") continue;
        if (tag === "UL" || tag === "OL") {
          const sub = renderList(el, depth + 1).trimEnd();
          if (sub) nestedBlocks.push(sub);
          continue;
        }
        if (tag === "PRE" || tag === "TABLE" || tag === "BLOCKQUOTE") {
          const block = renderBlockNode(el, depth + 1).trim();
          if (block) nestedBlocks.push(block.split("\n").map(line => `${indent}  ${line}`).join("\n"));
          continue;
        }
      }
      const text = renderInlineNode(part);
      if (text) inlineParts.push(text);
    }

    const head = inlineParts.join("").replace(/[ \t]+/g, " ").trim();
    if (head) lines.push(`${indent}${marker}${head}`);
    else if (nestedBlocks.length) lines.push(`${indent}${marker}`);
    for (const block of nestedBlocks) lines.push(block);
  }
  return lines.join("\n") + (depth === 0 ? "\n\n" : "\n");
}

function renderCodeBlock(pre: Element, fallbackLanguage = ""): string {
  const code = pre.querySelector("code");
  const lang = detectCodeLanguage(pre) || fallbackLanguage;
  const raw = (code ? code.textContent : pre.textContent) ?? "";
  const body = raw.replace(/\r\n?/g, "\n").replace(/\n$/, "");
  const longestFence = Math.max(2, ...(body.match(/^`+/gm) ?? []).map(s => s.length));
  const fence = "`".repeat(longestFence + 1);
  return `${fence}${lang}\n${body}\n${fence}\n\n`;
}

function renderChildrenAsBlocks(parent: Node, depth: number): string {
  let out = "";
  let inlineBuf = "";

  const flushInline = () => {
    const cleaned = inlineBuf.replace(/[ \t]+\n/g, "\n").replace(/\n[ \t]+/g, "\n").trim();
    if (cleaned) out += cleaned + "\n\n";
    inlineBuf = "";
  };

  const nodes = Array.from(parent.childNodes).filter(node => node.nodeType !== 1 || !skipHtmlElement(node as Element));
  for (let i = 0; i < nodes.length; i++) {
    const child = nodes[i];
    if (child.nodeType === 1) {
      const el = child as Element;
      const tag = el.tagName.toUpperCase();
      // 网页的代码语言标签通常是单独的文本块，标题和段落仍按正文处理。
      if ((tag === "DIV" || tag === "SPAN") && !el.children.length) {
        const label = (el.textContent ?? "").trim().toLowerCase();
        if (/^[a-z0-9_+#.-]{1,20}$/.test(label)) {
          const following = nodes.slice(i + 1).find(node => node.nodeType === 1
            || (node.nodeType === 3 && (node.textContent ?? "").trim()));
          if (following?.nodeType === 1 && (following as Element).tagName.toUpperCase() === "PRE") {
            const pre = following as Element;
            const language = detectCodeLanguage(pre);
            if (language ? label === language : STANDALONE_CODE_LANGUAGES.has(label)) {
              flushInline();
              out += renderCodeBlock(pre, label);
              i = nodes.indexOf(pre);
              continue;
            }
          }
        }
      }
      if (BLOCK_HTML_TAGS.has(tag)) {
        flushInline();
        out += renderBlockNode(el, depth);
        continue;
      }
    }
    inlineBuf += renderInlineNode(child);
  }
  flushInline();
  return out;
}

function renderBlockNode(el: Element, depth: number): string {
  const tag = el.tagName.toUpperCase();
  if (skipHtmlElement(el)) {
    return "";
  }
  const headingMatch = tag.match(/^H([1-6])$/);
  if (headingMatch) {
    const level = Number(headingMatch[1]);
    const text = renderInlineChildren(el).replace(/\s*\n\s*/g, " ").trim();
    return text ? `${"#".repeat(level)} ${text}\n\n` : "";
  }
  if (tag === "HR") return "---\n\n";
  if (tag === "PRE") return renderCodeBlock(el);
  if (tag === "TABLE") return renderTable(el);
  if (tag === "UL" || tag === "OL") return renderList(el, depth);
  if (tag === "BLOCKQUOTE") {
    const inner = renderChildrenAsBlocks(el, depth).trim();
    if (!inner) return "";
    return inner.split("\n").map(line => (line ? `> ${line}` : ">")).join("\n") + "\n\n";
  }
  if (tag === "P") {
    const text = renderInlineChildren(el).replace(/[ \t]+\n/g, "\n").trim();
    return text ? `${text}\n\n` : "";
  }
  return renderChildrenAsBlocks(el, depth);
}

/**
 * 把剪贴板中的结构化 HTML（如从浏览器、文档阅读器或聊天界面复制的富文本）转换为标准 GFM Markdown。
 *
 * 仅使用浏览器内置惰性 `DOMParser`（不执行脚本、不发网络请求），在无 DOM 环境（如纯 Node 单测未传解析器）下安全返回 `null`。
 *
 * @param html 剪贴板 `text/html` 字符串
 * @param parseHtml 可选的自定义 HTML→Document 解析器（便于测试注入）
 * @returns 转换后的 Markdown 字符串；无有效结构时返回 `null`
 */
export function htmlToMarkdown(
  html: string,
  parseHtml?: (markup: string) => Document,
): string | null {
  if (!html || !/<(h[1-6]|table|pre|ul|ol|blockquote)\b/i.test(html)) return null;
  const parser = parseHtml ?? (typeof DOMParser !== "undefined"
    ? (markup: string) => new DOMParser().parseFromString(markup, "text/html")
    : undefined);
  if (!parser) return null;
  const doc = parser(html);
  if (!doc?.body) return null;
  // 代码块已经封装成围栏，整篇清理行尾空白会改变代码字面量。
  const converted = renderChildrenAsBlocks(doc.body, 0).trim();
  return converted || null;
}

/**
 * 从 Markdown 正文首条 `#` / `##`（退而求其次 `###`）标题提取干净的文件名主干；提取不到时回退默认名称。
 * 会自动跳过围栏代码块，避免把 PowerShell/Bash/Python 里的 `# 注释` 误当成文件名。
 *
 * @param text 已归一换行的正文
 * @param fallback 默认主干名（默认 `"粘贴文档"`）
 * @returns 合法的跨平台文件名主干（不含 `.md` 后缀）
 */
function inferStem(text: string, fallback = "粘贴文档"): string {
  const outsideCode = stripFencedCodeBlocks(text);
  const match = outsideCode.match(/^\s*#{1,2}\s+(.+?)\s*#*$/m) ?? outsideCode.match(/^\s*###\s+(.+?)\s*#*$/m);
  if (!match) return fallback;
  const cleaned = match[1]
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[`*_~]/g, "")
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/[. ]+$/g, "");
  if (!cleaned) return fallback;
  const clipped = Array.from(cleaned).slice(0, MAX_STEM_CHARS).join("").trim().replace(/[. ]+$/g, "");
  if (!clipped || /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(clipped)) return fallback;
  return clipped;
}

/**
 * 在已有文件名集合中分配不重名的 `.md` 文件名（重名时自动追加 `-2`、`-3`）。
 *
 * @param stem 目标文件名主干
 * @param existingNames 当前会话已存在或待上传的文件名集合
 * @returns 唯一的 `.md` 文件名
 */
function uniqueMarkdownName(stem: string, existingNames?: Iterable<string>): string {
  const taken = new Set<string>();
  if (existingNames) {
    for (const name of existingNames) taken.add(name.toLocaleLowerCase());
  }
  const base = `${stem}.md`;
  if (!taken.has(base.toLocaleLowerCase())) return base;
  for (let i = 2; i < 999; i++) {
    const candidate = `${stem}-${i}.md`;
    if (!taken.has(candidate.toLocaleLowerCase())) return candidate;
  }
  return `${stem}-${Date.now().toString(36)}.md`;
}

/**
 * 检测粘贴进输入框的内容是否应该自动转换为 `.md` 附件文件。
 *
 * 触发条件：
 * - 若剪贴板同时提供结构化 `text/html` 且纯文本并非原始 Markdown 源码，先将 HTML 还原为标准 GFM Markdown；
 * - 结构化 Markdown：字数 ≥ 800（或行数 ≥ 20）且命中 ≥ 2 项 Markdown 语法特征；
 * - 超长文本兜底：字数 ≥ 4000 或行数 ≥ 100。
 *
 * @param raw 剪贴板 `text/plain` 原文
 * @param existingNames 当前待发/已有附件名列表（用于避免重名覆盖）
 * @param html 可选的剪贴板 `text/html` 富文本（用于保留网页/文档阅读器里的标题、表格和代码块）
 * @returns 满足条件时返回封装好的 `.md` 文件与元数据；普通文本返回 `null`
 */
export function detectMarkdownPaste(
  raw: string,
  existingNames?: Iterable<string>,
  html?: string,
): DetectedMarkdownPaste | null {
  if (!raw || !raw.trim()) return null;
  const normalizedPlain = raw.replace(/\r\n?/g, "\n");
  let candidate = normalizedPlain;
  if (html && !looksLikeRawMarkdownSource(normalizedPlain)) {
    const fromHtml = htmlToMarkdown(html);
    if (fromHtml && countMarkdownSignals(fromHtml) >= 2) {
      candidate = fromHtml;
    }
  }

  const charCount = candidate.length;
  const lineCount = candidate.split("\n").length;
  const signals = countMarkdownSignals(candidate);

  const isStructuredMarkdown = (charCount >= MARKDOWN_MIN_CHARS || lineCount >= MARKDOWN_MIN_LINES) && signals >= 2;
  const isLongText = charCount >= LONG_TEXT_MIN_CHARS || lineCount >= LONG_TEXT_MIN_LINES;
  if (!isStructuredMarkdown && !isLongText) return null;

  const stem = inferStem(candidate);
  const fileName = uniqueMarkdownName(stem, existingNames);
  const file = new File([candidate], fileName, { type: "text/markdown" });
  return {
    file,
    fileName,
    rawText: raw,
    markdown: candidate,
    reason: isStructuredMarkdown ? "markdown" : "long",
  };
}

/**
 * 把撤回后的原始粘贴文本插回输入框草稿中（优先按原光标位置，无法定位时追加到末尾）。
 *
 * @param current 输入框当前文本
 * @param text 要恢复的粘贴原文
 * @param range 粘贴发生瞬间记录的光标选区（可选）
 * @param originalDraft 粘贴发生瞬间输入框中的草稿快照
 * @returns 合并后的新草稿文本
 */
export function insertRestoredPaste(
  current: string,
  text: string,
  range?: { start: number; end: number },
  originalDraft = current,
): string {
  if (current === originalDraft && range && range.start >= 0 && range.end <= current.length && range.start <= range.end) {
    return current.slice(0, range.start) + text + current.slice(range.end);
  }
  return current ? `${current}\n\n${text}` : text;
}
