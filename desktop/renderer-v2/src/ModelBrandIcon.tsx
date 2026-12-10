// 内置 30 家主流大模型与服务商的官方离线矢量品牌图标库（源自 @lobehub/icons-static-svg MIT）。
// 按模型 ID、档案名称与端点域名自动识别，零网络请求，与暗/亮/高对比度语义色盘完全统一。

import { MODEL_BRAND_SHAPES, type BrandSvgShape, type OfficialBrandId } from "./modelBrandPaths";
import "./model-switcher.css";

export type ModelBrandId = OfficialBrandId | "generic";

type BrandTone = "accent" | "info" | "success" | "warning" | "danger" | "neutral";

type BrandMeta = {
  label: string;
  tone: BrandTone;
};

const MODEL_PATTERNS: readonly [RegExp, ModelBrandId][] = [
  [/\b(?:gpt|chatgpt|o1|o3|o4|davinci|codex)\b|^gpt[-_./]|^o[134](?:[-_]|$)/i, "openai"],
  [/claude|sonnet|opus|haiku/i, "anthropic"],
  [/gemini|gemma|palm|imagen/i, "gemini"],
  [/\bgrok\b|grok[-_./\d]/i, "grok"],
  [/deepseek/i, "deepseek"],
  [/qwen|qwq|qvq|tongyi/i, "qwen"],
  [/kimi|moonshot/i, "kimi"],
  [/\bglm\b|glm[-_./\d]|chatglm|cogview|codegeex/i, "glm"],
  [/minimax|abab\d/i, "minimax"],
  [/doubao|ep-\d{8}|skylark/i, "doubao"],
  [/ernie|wenxin|qianfan/i, "baidu"],
  [/hunyuan/i, "hunyuan"],
  [/baichuan/i, "baichuan"],
  [/\byi[-_./\d]|yi-large|yi-lightning|01\.ai/i, "yi"],
  [/spark[-_./\d]|xinghuo|xfyun/i, "spark"],
  [/step[-_./\d]|stepfun/i, "stepfun"],
  [/llama|codellama/i, "meta"],
  [/mistral|mixtral|codestral|pixtral|ministral|devstral/i, "mistral"],
  [/cohere|command[-_]?r|c4ai|aya/i, "cohere"],
  [/sonar|pplx|perplexity/i, "perplexity"],
  [/nemotron/i, "nvidia"],
];

const HOST_PATTERNS: readonly [RegExp, ModelBrandId][] = [
  [/openai\.azure\.com|azure/i, "azure"],
  [/api\.openai\.com|openai/i, "openai"],
  [/anthropic\.com|anthropic/i, "anthropic"],
  [/googleapis\.com|google|gemini/i, "gemini"],
  [/api\.x\.ai|\bxai\b|x\.ai/i, "grok"],
  [/deepseek\.com|deepseek/i, "deepseek"],
  [/dashscope\.aliyuncs\.com|aliyun|通义|百炼/i, "qwen"],
  [/moonshot\.cn|kimi\.com|kimi/i, "kimi"],
  [/bigmodel\.cn|api\.z\.ai|智谱|z\.ai/i, "glm"],
  [/minimax/i, "minimax"],
  [/volces\.com|volcengine|豆包|火山/i, "doubao"],
  [/baidubce\.com|百度|文心|千帆/i, "baidu"],
  [/hunyuan\.cloud\.tencent\.com|混元|腾讯/i, "hunyuan"],
  [/baichuan-ai\.com|百川/i, "baichuan"],
  [/lingyiwanwu\.com|零一万物/i, "yi"],
  [/xf-yun\.com|xfyun\.cn|讯飞|星火/i, "spark"],
  [/stepfun\.com|阶跃星辰/i, "stepfun"],
  [/huggingface\.co|huggingface/i, "huggingface"],
  [/mistral\.ai|mistral/i, "mistral"],
  [/cohere\.ai|cohere\.com|cohere/i, "cohere"],
  [/openrouter\.ai|openrouter/i, "openrouter"],
  [/siliconflow|硅基流动/i, "siliconflow"],
  [/api\.groq\.com|\bgroq\b/i, "groq"],
  [/together\.(?:ai|xyz)|together/i, "together"],
  [/fireworks\.ai|fireworks/i, "fireworks"],
  [/nvidia\.com|nvidia/i, "nvidia"],
  [/:11434\b|ollama/i, "ollama"],
  [/:1234\b|lm\s*studio|lmstudio/i, "lmstudio"],
  [/perplexity\.ai|perplexity/i, "perplexity"],
];

export function detectModelBrand({
  model,
  name,
  baseUrl,
  providerName,
}: {
  model?: string;
  name?: string;
  baseUrl?: string;
  providerName?: string;
}): ModelBrandId {
  const modelText = (model || "").trim();
  for (const [pattern, brand] of MODEL_PATTERNS) {
    if (modelText && pattern.test(modelText)) return brand;
  }
  const nameText = (name || "").trim();
  for (const [pattern, brand] of MODEL_PATTERNS) {
    if (nameText && pattern.test(nameText)) return brand;
  }
  const hostText = `${baseUrl || ""} ${providerName || ""} ${nameText}`.trim();
  for (const [pattern, brand] of HOST_PATTERNS) {
    if (hostText && pattern.test(hostText)) return brand;
  }
  return "generic";
}

export function shortModelLabel(model?: string): string {
  if (!model) return "";
  return model.replace(/^models\//i, "").trim();
}

const BRANDS: Record<ModelBrandId, BrandMeta> = {
  openai: { label: "OpenAI", tone: "success" },
  anthropic: { label: "Claude", tone: "accent" },
  gemini: { label: "Gemini", tone: "info" },
  grok: { label: "Grok", tone: "neutral" },
  deepseek: { label: "DeepSeek", tone: "info" },
  qwen: { label: "Qwen", tone: "info" },
  kimi: { label: "Kimi", tone: "neutral" },
  glm: { label: "GLM", tone: "info" },
  minimax: { label: "MiniMax", tone: "accent" },
  doubao: { label: "Doubao", tone: "warning" },
  baidu: { label: "ERNIE", tone: "danger" },
  hunyuan: { label: "Hunyuan", tone: "info" },
  baichuan: { label: "Baichuan", tone: "accent" },
  yi: { label: "Yi", tone: "success" },
  spark: { label: "Spark", tone: "info" },
  stepfun: { label: "StepFun", tone: "info" },
  huggingface: { label: "HuggingFace", tone: "warning" },
  meta: { label: "Llama", tone: "info" },
  mistral: { label: "Mistral", tone: "accent" },
  cohere: { label: "Cohere", tone: "success" },
  openrouter: { label: "OpenRouter", tone: "info" },
  siliconflow: { label: "SiliconFlow", tone: "info" },
  groq: { label: "Groq", tone: "accent" },
  nvidia: { label: "NVIDIA", tone: "success" },
  ollama: { label: "Ollama", tone: "neutral" },
  lmstudio: { label: "LM Studio", tone: "info" },
  azure: { label: "Azure", tone: "info" },
  perplexity: { label: "Perplexity", tone: "success" },
  together: { label: "Together", tone: "info" },
  fireworks: { label: "Fireworks", tone: "accent" },
  generic: { label: "Model", tone: "neutral" },
};

export function modelBrandLabel(brand: ModelBrandId): string {
  return BRANDS[brand].label;
}

function renderShape(shape: BrandSvgShape, index: number) {
  if (shape.tag === "ellipse") {
    return (
      <ellipse
        key={index}
        cx={shape.cx}
        cy={shape.cy}
        rx={shape.rx}
        ry={shape.ry}
        fillOpacity={shape.fillOpacity}
      />
    );
  }
  return (
    <path
      key={index}
      d={shape.d}
      fillOpacity={shape.fillOpacity}
      clipRule={shape.clipRule}
    />
  );
}

export function ModelBrandIcon({
  brand,
  model,
  name,
  baseUrl,
  providerName,
  size = "md",
}: {
  brand?: ModelBrandId;
  model?: string;
  name?: string;
  baseUrl?: string;
  providerName?: string;
  size?: "sm" | "md" | "lg";
}) {
  const resolved = brand ?? detectModelBrand({ model, name, baseUrl, providerName });
  const meta = BRANDS[resolved];
  const shapes: readonly BrandSvgShape[] | undefined =
    resolved === "generic" ? undefined : MODEL_BRAND_SHAPES[resolved];

  return (
    <span
      className="model-brand-icon"
      data-brand={resolved}
      data-tone={meta.tone}
      data-size={size}
      aria-hidden="true"
    >
      {shapes ? (
        <svg viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd" aria-hidden="true">
          {shapes.map(renderShape)}
        </svg>
      ) : (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="5" y="5" width="14" height="14" rx="3" />
          <circle cx="12" cy="12" r="2.5" />
        </svg>
      )}
    </span>
  );
}
