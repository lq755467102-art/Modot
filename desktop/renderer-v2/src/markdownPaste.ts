/**
 * 输入框粘贴 Markdown / 超长文本自动转为 `.md` 附件的识别与命名工具。
 *
 * 在 Modot 对话输入框与新建会话首页的 `onPaste` 事件里调用：
 * - 普通短句或几行代码照常直接粘贴进输入框；
 * - 达到阈值（≥ 800 字或 ≥ 20 行且包含 ≥ 2 项 Markdown 结构特征，或任意 ≥ 4000 字 / ≥ 100 行长文本）时，
 *   自动封装成 `.md` 文件对象交给极速附件队列，同时保留原始文本供用户一键「改为直接粘贴正文」。
 */

/** 自动转成 `.md` 附件的识别结果。 */
export interface DetectedMarkdownPaste {
  /** 封装好的 `File` 对象（`type: "text/markdown"`）。 */
  file: File;
  /** 去重且过滤掉 Windows 非法字符后的 `.md` 文件名。 */
  fileName: string;
  /** 原始粘贴文本（供「改为直接粘贴正文」一键还原）。 */
  rawText: string;
  /** 触发原因：结构化 Markdown 或超长纯文本。 */
  reason: "markdown" | "long";
}

const MARKDOWN_MIN_CHARS = 800;
const MARKDOWN_MIN_LINES = 20;
const LONG_TEXT_MIN_CHARS = 4000;
const LONG_TEXT_MIN_LINES = 100;
const MAX_STEM_CHARS = 36;

/**
 * 统计文本命中的 Markdown 结构特征类别数（最多 7 类）。
 *
 * @param text 已统一为 `\n` 换行的粘贴纯文本
 * @returns 命中的不同 Markdown 语法特征种类数
 */
export function countMarkdownSignals(text: string): number {
  let signals = 0;
  // 1. ATX 标题（# / ## / ### ...）
  if (/^#{1,6}\s+\S/m.test(text)) signals++;
  // 2. 围栏代码块（```）
  if (/^```[\w-]*\s*$/m.test(text)) signals++;
  // 3. Markdown 表格分隔行
  if (/^\|.+\|\s*\n\|[\s:|-]+\|/m.test(text)) signals++;
  // 4. 无序列表或任务清单（至少 2 行，避免单个短横线误判）
  if ((text.match(/^\s*[-*+]\s+(?:\[[ xX]\]\s+)?\S/gm)?.length ?? 0) >= 2) signals++;
  // 5. 有序列表（至少 2 行）
  if ((text.match(/^\s*\d+\.\s+\S/gm)?.length ?? 0) >= 2) signals++;
  // 6. 引用块（> ...）
  if (/^>\s+\S/m.test(text)) signals++;
  // 7. 分隔线或至少 2 个 Markdown 链接
  if (/^---+\s*$/m.test(text) || (text.match(/\[[^\]]+\]\([^)\s]+\)/g)?.length ?? 0) >= 2) signals++;
  return signals;
}

/**
 * 从 Markdown 正文首条 `#` / `##` 标题提取干净的文件名主干；提取不到时回退默认名称。
 *
 * @param text 已归一换行的正文
 * @param fallback 默认主干名（默认 `"粘贴文档"`）
 * @returns 合法的跨平台文件名主干（不含 `.md` 后缀）
 */
function inferStem(text: string, fallback = "粘贴文档"): string {
  const match = text.match(/^\s*#{1,2}\s+(.+?)\s*#*$/m);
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
 * 检测粘贴进输入框的纯文本是否应该自动转换为 `.md` 附件文件。
 *
 * 触发条件：
 * - 结构化 Markdown：字数 ≥ 800（或行数 ≥ 20）且命中 ≥ 2 项 Markdown 语法特征；
 * - 超长文本兜底：字数 ≥ 4000 或行数 ≥ 100。
 *
 * @param raw 剪贴板 `text/plain` 原文
 * @param existingNames 当前待发/已有附件名列表（用于避免重名覆盖）
 * @returns 满足条件时返回封装好的 `.md` 文件与元数据；普通文本返回 `null`
 */
export function detectMarkdownPaste(
  raw: string,
  existingNames?: Iterable<string>,
): DetectedMarkdownPaste | null {
  if (!raw || !raw.trim()) return null;
  const normalized = raw.replace(/\r\n?/g, "\n");
  const charCount = normalized.length;
  const lineCount = normalized.split("\n").length;
  const signals = countMarkdownSignals(normalized);

  const isStructuredMarkdown = (charCount >= MARKDOWN_MIN_CHARS || lineCount >= MARKDOWN_MIN_LINES) && signals >= 2;
  const isLongText = charCount >= LONG_TEXT_MIN_CHARS || lineCount >= LONG_TEXT_MIN_LINES;
  if (!isStructuredMarkdown && !isLongText) return null;

  const stem = inferStem(normalized);
  const fileName = uniqueMarkdownName(stem, existingNames);
  const file = new File([normalized], fileName, { type: "text/markdown" });
  return {
    file,
    fileName,
    rawText: raw,
    reason: isStructuredMarkdown ? "markdown" : "long",
  };
}

/**
 * 把撤回后的原始粘贴文本插回输入框草稿中（优先按原光标位置，无法定位时追加到末尾）。
 *
 * @param current 输入框当前文本
 * @param text 要恢复的粘贴原文
 * @param range 粘贴发生瞬间记录的光标选区（可选）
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
