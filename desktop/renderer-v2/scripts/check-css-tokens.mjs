// Modot Design-System CSS Guard — enforces token discipline, file-size modularity,
// and zero regressions across all stylesheets in desktop/renderer-v2/src/.
// Run via: npm run lint:css (or npm run check)

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import postcss from "postcss";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcRoot = path.resolve(__dirname, "..", "src");
const tokensPath = path.join(srcRoot, "styles", "tokens.css");

const MAX_FILE_BYTES = 40 * 1024; // 40 KB ceiling per CSS file
const LIMITS = {
  totalHex: 80,
  featureHex: 0,
  fontSize: 10,
  borderRadius: 6,
  boxShadow: 6,
  zIndex: 7,
};

const HEX_RE = /#[0-9a-fA-F]{3,8}\b/g;
const SPACE_VAR_RE = /var\(\s*(--space-[a-zA-Z0-9_-]+)/g;
const FORBIDDEN_CHEVRON_RE = /[⌄⌃›▸▾]/;

function walkCss(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walkCss(full, out);
    else if (entry.isFile() && entry.name.endsWith(".css")) out.push(full);
  }
  return out.sort();
}

const cssFiles = walkCss(srcRoot);
const errors = [];

// 1. Collect defined --space-* tokens from styles/tokens.css
const definedSpaceTokens = new Set();
if (fs.existsSync(tokensPath)) {
  const tokenAst = postcss.parse(fs.readFileSync(tokensPath, "utf8"), { from: tokensPath });
  tokenAst.walkDecls(decl => {
    if (decl.prop.startsWith("--space-")) definedSpaceTokens.add(decl.prop);
  });
}

const allHex = new Set();
const featureHex = [];
const fontSizes = new Map();
const borderRadii = new Map();
const boxShadows = new Map();
const zIndices = new Map();
const badZIndex = [];
const badSpaceVars = [];
const badChevrons = [];
const oversizedFiles = [];

const inc = (map, key) => map.set(key, (map.get(key) ?? 0) + 1);

for (const file of cssFiles) {
  const rel = path.relative(srcRoot, file).replace(/\\/g, "/");
  const isTokens = path.resolve(file) === path.resolve(tokensPath);
  const content = fs.readFileSync(file, "utf8");
  const bytes = Buffer.byteLength(content, "utf8");

  if (bytes > MAX_FILE_BYTES) {
    oversizedFiles.push({ rel, kb: (bytes / 1024).toFixed(1) });
  }

  let root;
  try {
    root = postcss.parse(content, { from: file });
  } catch (err) {
    errors.push(`CSS syntax error in ${rel}: ${err.message}`);
    continue;
  }

  root.walkDecls(decl => {
    const line = decl.source?.start?.line ?? 0;
    const val = decl.value.trim();

    // Check hex colors
    for (const match of val.matchAll(HEX_RE)) {
      const hex = match[0].toLowerCase();
      allHex.add(hex);
      if (!isTokens) {
        featureHex.push(`${rel}:${line} (${decl.prop}: ${val})`);
      }
    }

    // Check --space-* token typos
    for (const match of val.matchAll(SPACE_VAR_RE)) {
      const token = match[1];
      if (definedSpaceTokens.size > 0 && !definedSpaceTokens.has(token)) {
        badSpaceVars.push(`${rel}:${line} references undefined ${token}`);
      }
    }

    // Check forbidden raw Unicode chevron glyphs in CSS content
    if (decl.prop === "content" && FORBIDDEN_CHEVRON_RE.test(val)) {
      badChevrons.push(`${rel}:${line} uses Unicode UI chevron glyph in content: ${val}`);
    }

    // Track scale cardinality (outside tokens.css definitions)
    if (!isTokens) {
      if (decl.prop === "font-size") inc(fontSizes, val);
      else if (decl.prop === "border-radius") inc(borderRadii, val);
      else if (decl.prop === "box-shadow") inc(boxShadows, val);
      else if (decl.prop === "z-index") {
        inc(zIndices, val);
        if (!/^var\(--z-[a-z-]+\)$/.test(val) && val !== "auto") {
          badZIndex.push(`${rel}:${line} (${decl.prop}: ${val})`);
        }
      }
    }
  });
}

if (allHex.size > LIMITS.totalHex) {
  errors.push(`Total unique hex colors ${allHex.size} exceeds limit ${LIMITS.totalHex}`);
}
if (featureHex.length > LIMITS.featureHex) {
  errors.push(`Found ${featureHex.length} hardcoded hex declaration(s) outside styles/tokens.css:\n  - ${featureHex.slice(0, 10).join("\n  - ")}`);
}
if (fontSizes.size > LIMITS.fontSize) {
  errors.push(`Unique font-size values ${fontSizes.size} exceeds limit ${LIMITS.fontSize}: ${[...fontSizes.keys()].join(", ")}`);
}
if (borderRadii.size > LIMITS.borderRadius) {
  errors.push(`Unique border-radius values ${borderRadii.size} exceeds limit ${LIMITS.borderRadius}: ${[...borderRadii.keys()].join(", ")}`);
}
if (boxShadows.size > LIMITS.boxShadow) {
  errors.push(`Unique box-shadow values ${boxShadows.size} exceeds limit ${LIMITS.boxShadow}: ${[...boxShadows.keys()].join(", ")}`);
}
if (zIndices.size > LIMITS.zIndex) {
  errors.push(`Unique z-index values ${zIndices.size} exceeds limit ${LIMITS.zIndex}: ${[...zIndices.keys()].join(", ")}`);
}
if (badZIndex.length > 0) {
  errors.push(`Raw non-token z-index declaration(s):\n  - ${badZIndex.join("\n  - ")}`);
}
if (badSpaceVars.length > 0) {
  errors.push(`Undefined --space-* token reference(s):\n  - ${badSpaceVars.join("\n  - ")}`);
}
if (badChevrons.length > 0) {
  errors.push(`Unicode UI chevron glyph(s) found:\n  - ${badChevrons.join("\n  - ")}`);
}
if (oversizedFiles.length > 0) {
  errors.push(`CSS file(s) exceeding 40 KB limit:\n  - ${oversizedFiles.map(f => `${f.rel} (${f.kb} KB)`).join("\n  - ")}`);
}

const maxKb = Math.max(...cssFiles.map(f => fs.statSync(f).size)) / 1024;
console.log(
  `Modot CSS Guard (${cssFiles.length} files, max ${maxKb.toFixed(1)} KB): ` +
  `hex=${allHex.size} (feature=${featureHex.length}), ` +
  `font-size=${fontSizes.size}/${LIMITS.fontSize}, ` +
  `radius=${borderRadii.size}/${LIMITS.borderRadius}, ` +
  `shadow=${boxShadows.size}/${LIMITS.boxShadow}, ` +
  `z-index=${zIndices.size}/${LIMITS.zIndex}`
);

if (errors.length > 0) {
  console.error("\nCSS Design-System Guard FAILED:\n" + errors.map(e => `* ${e}`).join("\n"));
  process.exit(1);
}
console.log("CSS Design-System Guard PASSED.");
