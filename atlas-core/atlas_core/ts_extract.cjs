"use strict";

const fs = require("node:fs");
const { createHash } = require("node:crypto");
const path = require("node:path");
const readline = require("node:readline");

// Admit stable releases only. A compatible version still needs the compiler
// operations used by this worker. Tested distributions are recorded separately.
const COMPILER_RANGE = ">=5.8.3 <6.1.0";
const COMPILER_FUNCTIONS = [
  "canHaveModifiers", "convertCompilerOptionsFromJson", "createDocumentRegistry", "createLanguageService",
  "forEachChild", "getDefaultLibFileName", "getModifiers", "parseConfigFileTextToJson", "resolveModuleName",
  "tokenToString", "isArrayTypeNode", "isArrowFunction", "isBinaryExpression", "isBindingElement",
  "isCallExpression", "isClassDeclaration", "isClassExpression", "isConstructorDeclaration", "isEnumDeclaration",
  "isExportAssignment", "isExportDeclaration", "isExportSpecifier", "isExternalModule", "isExternalModuleReference",
  "isFunctionDeclaration", "isFunctionExpression", "isGetAccessorDeclaration", "isIdentifier", "isImportClause",
  "isImportDeclaration", "isImportEqualsDeclaration", "isImportSpecifier", "isInterfaceDeclaration",
  "isIntersectionTypeNode", "isJsxClosingElement", "isJsxOpeningElement", "isJsxSelfClosingElement",
  "isMethodDeclaration", "isNamespaceImport", "isNewExpression", "isNumericLiteral", "isObjectBindingPattern",
  "isObjectLiteralExpression", "isParameter", "isParenthesizedExpression", "isParenthesizedTypeNode",
  "isPartOfTypeNode", "isPrivateIdentifier", "isPropertyAccessExpression", "isPropertyAssignment",
  "isQualifiedName", "isSetAccessorDeclaration", "isShorthandPropertyAssignment", "isSourceFile",
  "isStringLiteral", "isStringLiteralLike", "isTypeAliasDeclaration", "isTypeQueryNode", "isTypeReferenceNode",
  "isUnionTypeNode", "isVariableDeclaration",
];
const COMPILER_ENUMS = {
  JsxEmit: ["ReactJSX"],
  ModuleKind: ["Preserve"],
  ModuleResolutionKind: ["Bundler"],
  NodeFlags: ["Const"],
  ScriptTarget: ["ESNext"],
  SymbolFlags: ["Alias"],
  SyntaxKind: ["DefaultKeyword", "EqualsToken", "ImportKeyword", "SuperKeyword", "ThisKeyword"],
};

function compilerProblem(compiler) {
  const version = typeof compiler?.version === "string"
    ? /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(compiler.version) : null;
  if (!version) return "Atlas requires a stable TypeScript release in " + COMPILER_RANGE + ".";
  const [major, minor, patch] = version.slice(1).map(Number);
  const supported = (major === 5 && (minor > 8 || (minor === 8 && patch >= 3))) ||
    (major === 6 && minor === 0);
  if (!supported) return "TypeScript " + version[0] + " is outside the Atlas range " + COMPILER_RANGE + ".";
  const missing = COMPILER_FUNCTIONS.filter(key => typeof compiler[key] !== "function");
  if (typeof compiler.ScriptSnapshot?.fromString !== "function") missing.push("ScriptSnapshot.fromString");
  for (const [kind, values] of Object.entries(COMPILER_ENUMS)) {
    for (const value of values) {
      if (typeof compiler[kind]?.[value] !== "number") missing.push(kind + "." + value);
    }
  }
  return missing.length ? "TypeScript Compiler API is missing: " + missing.join(", ") + "." : null;
}

function startupFailure(message) {
  process.stdout.write(JSON.stringify({ error: message }) + "\n");
  process.exitCode = 1;
}

let compiler, ts;
try {
  compiler = fs.realpathSync(process.argv[2]);
  ts = require(compiler);
} catch {
  startupFailure("Could not load the trusted TypeScript compiler.");
  return;
}
const incompatibility = compilerProblem(ts);
if (incompatibility) {
  startupFailure(incompatibility);
  return;
}
const compilerDir = path.dirname(compiler);

const ROOT = "/__atlas_project__";
const LIB = "/__atlas_compiler__";
const SCRIPT = /\.(?:[mc]?[jt]s|[jt]sx)$/i;
const CONFIG = /(?:^|\/)(?:tsconfig|jsconfig|package)\.json$/;
const moduleName = "<module>";
const files = new Map();
const libraries = new Map();
let generation = 0;
let options;
let configText;
let directories = new Set();
let previousSources = new Map();
let previousExports = new Map();
let catalogs = new Map();
let fragments = new Map();
const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const normalized = file => path.posix.normalize(file.replace(/\\/g, "/"));
const relative = file => normalized(file).slice(ROOT.length + 1);
const sha256 = text => createHash("sha256").update(text, "utf8").digest("hex");

function localPath(relativePath) {
  const name = ROOT + "/" + relativePath;
  if (normalized(name) !== name || relativePath.startsWith("/") || relativePath.includes("\\") ||
      !relativePath || !(SCRIPT.test(relativePath) || CONFIG.test(relativePath))) {
    throw new Error("Invalid virtual project input.");
  }
  return name;
}

function readVirtual(file) {
  const name = normalized(file);
  if (files.has(name)) return files.get(name).text;
  if (!name.startsWith(LIB + "/")) return undefined;
  const basename = name.slice(LIB.length + 1);
  if (!/^lib(?:\.[\w.-]+)?\.d\.ts$/.test(basename)) return undefined;
  if (!libraries.has(name)) {
    const candidate = path.join(compilerDir, basename);
    const info = fs.lstatSync(candidate, { throwIfNoEntry: false });
    if (!info?.isFile()) return undefined;
    libraries.set(name, fs.readFileSync(candidate, "utf8"));
  }
  return libraries.get(name);
}

function listDirectories(dir) {
  const base = normalized(dir);
  return [...directories].filter(item => item !== base && path.posix.dirname(item) === base)
    .map(item => path.posix.basename(item)).sort(compare);
}

const host = {
  useCaseSensitiveFileNames: () => true,
  getCurrentDirectory: () => ROOT,
  getCompilationSettings: () => options,
  getDefaultLibFileName: config => LIB + "/" + ts.getDefaultLibFileName(config),
  getScriptFileNames: () => [...files.keys()].filter(name => SCRIPT.test(name)).sort(compare),
  getScriptVersion: file => String(files.get(normalized(file))?.version ?? 0),
  getProjectVersion: () => String(generation),
  getScriptSnapshot: file => {
    const text = readVirtual(file);
    return text === undefined ? undefined : ts.ScriptSnapshot.fromString(text);
  },
  fileExists: file => readVirtual(file) !== undefined,
  readFile: readVirtual,
  directoryExists: dir => directories.has(normalized(dir)),
  getDirectories: listDirectories,
  realpath: normalized,
};
let service;
try {
  service = ts.createLanguageService(host, ts.createDocumentRegistry(true, ROOT));
} catch {
  startupFailure("TypeScript could not start a virtual-project language service.");
  return;
}

function updateProject(request) {
  for (const name of request.removed) files.delete(localPath(name));
  for (const [name, text] of Object.entries(request.changed)) {
    files.set(localPath(name), { text, version: generation + 1 });
  }
  const config = readVirtual(ROOT + "/tsconfig.json") ?? readVirtual(ROOT + "/jsconfig.json");
  if (options === undefined || config !== configText) {
    let configured = {};
    if (config !== undefined) {
      const parsed = ts.parseConfigFileTextToJson(ROOT + "/tsconfig.json", config);
      if (parsed.error) throw new Error("Unable to parse the approved TypeScript configuration.");
      // Only compiler options affect the known snapshot. Module resolution still
      // uses the virtual file host even if baseUrl or paths mentions other files.
      configured = ts.convertCompilerOptionsFromJson(parsed.config.compilerOptions ?? {}, ROOT).options;
    }
    options = {
      target: ts.ScriptTarget.ESNext,
      module: ts.ModuleKind.Preserve,
      moduleResolution: ts.ModuleResolutionKind.Bundler,
      jsx: ts.JsxEmit.ReactJSX,
      ...configured,
      allowJs: true,
      noEmit: true,
      noResolve: false,
      plugins: [],
      typeRoots: [],
      types: [],
    };
    configText = config;
  }
  if (generation === 0 || request.removed.length || Object.keys(request.changed).length) {
    directories = new Set([ROOT, LIB]);
    for (const name of files.keys()) {
      for (let dir = path.posix.dirname(name); dir.startsWith(ROOT + "/"); dir = path.posix.dirname(dir)) {
        directories.add(dir);
      }
    }
    generation++;
  }
}

function nameOf(node) {
  if (!node) return undefined;
  if (ts.isIdentifier(node) || ts.isPrivateIdentifier(node) || ts.isStringLiteral(node) ||
      ts.isNumericLiteral(node)) return node.text;
  return undefined;
}

function partsOf(expression) {
  if (!expression) return [];
  if (ts.isIdentifier(expression)) return [expression.text];
  if (expression.kind === ts.SyntaxKind.ThisKeyword) return ["this"];
  if (expression.kind === ts.SyntaxKind.SuperKeyword) return ["super"];
  if (ts.isPropertyAccessExpression(expression)) {
    const prefix = partsOf(expression.expression);
    return prefix.length ? [...prefix, expression.name.text] : [];
  }
  if (ts.isParenthesizedExpression(expression)) return partsOf(expression.expression);
  return [];
}

function firstIdentifier(expression) {
  if (ts.isIdentifier(expression)) return expression;
  if (ts.isPropertyAccessExpression(expression) || ts.isParenthesizedExpression(expression)) {
    return firstIdentifier(expression.expression);
  }
  return undefined;
}

function hasModifier(node, modifier) {
  return ts.canHaveModifiers(node) && Boolean(ts.getModifiers(node)?.some(item => item.kind === modifier));
}

function typeLabel(node) {
  if (ts.isArrayTypeNode(node)) return typeLabel(node.elementType) + "[]";
  if (ts.isUnionTypeNode(node)) return node.types.map(typeLabel).join(" | ");
  if (ts.isIntersectionTypeNode(node)) return node.types.map(typeLabel).join(" & ");
  if (ts.isParenthesizedTypeNode(node)) return "(" + typeLabel(node.type) + ")";
  if (ts.isTypeReferenceNode(node)) {
    const identifier = type => ts.isQualifiedName(type) ? identifier(type.left) + "." + type.right.text : type.text;
    const parameters = node.typeArguments?.map(typeLabel).join(", ");
    return identifier(node.typeName) + (parameters ? "<" + parameters + ">" : "");
  }
  return ts.tokenToString(node.kind) ?? "…";
}

function functionType(node, name) {
  const parameters = node.parameters.map(param => {
    const label = nameOf(param.name) ?? (ts.isObjectBindingPattern(param.name) ? "{…}" : "[…]");
    return (param.dotDotDotToken ? "..." : "") + label +
      (param.questionToken || param.initializer ? "?" : "") + (param.type ? ": " + typeLabel(param.type) : "");
  });
  return name + "(" + parameters.join(", ") + ")" + (node.type ? ": " + typeLabel(node.type) : "");
}

function cjsExportName(expression) {
  const parts = partsOf(expression);
  if (parts.length === 2 && parts[0] === "exports") return parts[1];
  if (parts[0] === "module" && parts[1] === "exports") {
    if (parts.length === 3) return parts[2];
    if (parts.length === 2) return "default";
  }
  return undefined;
}

function symbolInfo(node, checker) {
  if (ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) {
    const name = nameOf(node.name) ?? (hasModifier(node, ts.SyntaxKind.DefaultKeyword) ? "default" : undefined);
    if (!name) return undefined;
    const kind = ts.isClassDeclaration(node) ? "class" : "function";
    return { name, kind, callable: ts.isFunctionDeclaration(node) ? node : undefined };
  }
  if (ts.isMethodDeclaration(node) || ts.isConstructorDeclaration(node) ||
      ts.isGetAccessorDeclaration(node) || ts.isSetAccessorDeclaration(node)) {
    const name = nameOf(node.name) ?? (ts.isConstructorDeclaration(node) ? "constructor" : undefined);
    return name ? { name, kind: "method", callable: node } : undefined;
  }
  if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name)) {
    const value = node.initializer;
    const callable = value && (ts.isArrowFunction(value) || ts.isFunctionExpression(value)) ? value : undefined;
    const kind = callable ? "function" :
      (value && ts.isClassExpression(value) ? "class" :
        (node.parent.flags & ts.NodeFlags.Const ? "constant" : "variable"));
    return { name: node.name.text, kind, callable };
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
    const name = cjsExportName(node.left);
    if (name && (ts.isArrowFunction(node.right) || ts.isFunctionExpression(node.right))) {
      return { name, kind: "function", callable: node.right };
    }
  }
  if (ts.isExportAssignment(node) && !node.isExportEquals &&
      (ts.isArrowFunction(node.expression) || ts.isFunctionExpression(node.expression))) {
    return { name: "default", kind: "function", callable: node.expression };
  }
  if ((ts.isArrowFunction(node) || ts.isFunctionExpression(node)) && node.parent &&
      ts.isCallExpression(node.parent) && node.parent.arguments.at(-1) === node &&
      registeredHandler(node.parent, checker)) {
    return { name: nameOf(node.name) ?? "<registered-handler>", kind: "function", callable: node };
  }
  if (ts.isInterfaceDeclaration(node)) return { name: node.name.text, kind: "interface" };
  if (ts.isTypeAliasDeclaration(node)) return { name: node.name.text, kind: "type" };
  if (ts.isEnumDeclaration(node)) return { name: node.name.text, kind: "enum" };
  return undefined;
}

function cleanDocText(raw, limit = 160) {
  if (!raw) return undefined;
  const lines = String(raw).split(/\r?\n/);
  for (let line of lines) {
    line = line
      .replace(/^\s*\/\*\*?/, "")
      .replace(/\*\/\s*$/, "")
      .replace(/^\s*\*+\s?/, "")
      .replace(/^\s*\/\/+\s?/, "")
      .trim();
    if (!line) continue;
    if (/^(?:@[a-z]|eslint|prettier|ts-|@ts-|spdx-license-identifier|copyright\b|use strict\b)/i.test(line)) {
      continue;
    }
    const text = line.replace(/\s+/g, " ").trim();
    if (!text) continue;
    return text.length <= limit ? text : text.slice(0, limit - 1).trimEnd() + "…";
  }
  return undefined;
}

function leadingDoc(source, node) {
  const text = source.text;
  if (ts.isSourceFile(node)) {
    let cursor = 0;
    if (text.startsWith("\uFEFF")) cursor += 1;
    if (text.startsWith("#!", cursor)) {
      const nl = text.indexOf("\n", cursor);
      cursor = nl < 0 ? text.length : nl + 1;
    }
    while (cursor < text.length) {
      while (cursor < text.length && /\s/.test(text[cursor])) cursor++;
      const strict = /^["']use strict["']\s*;?/.exec(text.slice(cursor));
      if (strict) {
        cursor += strict[0].length;
        continue;
      }
      if (text.startsWith("/*", cursor)) {
        const end = text.indexOf("*/", cursor + 2);
        if (end < 0) break;
        const doc = cleanDocText(text.slice(cursor, end + 2));
        if (doc) return doc;
        cursor = end + 2;
        continue;
      }
      if (text.startsWith("//", cursor)) {
        const nl = text.indexOf("\n", cursor);
        const end = nl < 0 ? text.length : nl;
        const doc = cleanDocText(text.slice(cursor, end));
        if (doc) return doc;
        cursor = end + 1;
        continue;
      }
      break;
    }
    return undefined;
  }
  const anchor = ts.isVariableDeclaration(node) && node.parent?.parent ? node.parent.parent : node;
  const start = anchor.getStart(source);
  const trivia = text.slice(anchor.pos, start);
  const blockMatches = trivia.match(/\/\*[\s\S]*?\*\//g);
  if (blockMatches?.length) {
    const doc = cleanDocText(blockMatches.at(-1));
    if (doc) return doc;
  }
  const lineMatches = trivia.match(/^\s*\/\/.*$/gm);
  if (lineMatches?.length) {
    return cleanDocText(lineMatches.join("\n"));
  }
  return undefined;
}

function collectSymbols(source, graph, checker) {
  const filename = relative(source.fileName);
  const language = /\.[cm]?jsx?$/i.test(filename) ? "javascript" : "typescript";
  const lineAt = position => source.getLineAndCharacterOfPosition(position).line + 1;
  const symbolNames = new Map();
  const declarationRecords = new Map();
  const create = (node, info, parent) => {
    const base = parent ? parent.qualifiedName + "." + info.name : info.name;
    const count = (symbolNames.get(base) ?? 0) + 1;
    symbolNames.set(base, count);
    const qualifiedName = count === 1 ? base : base + "@" + count;
    const isComponent = info.kind === "function" && /^[A-Z]/.test(info.name) && /\.[jt]sx$/i.test(filename);
    const start = ts.isSourceFile(node) ? 0 : node.getStart(source);
    const record = {
      id: filename + "#" + qualifiedName,
      path: filename,
      name: info.name,
      qualifiedName,
      kind: isComponent ? "component" : info.kind,
      language,
      startLine: lineAt(start),
      endLine: lineAt(Math.max(start, node.end - 1)),
      fingerprint: sha256(source.text.slice(start, node.end)),
      exported: false,
      effects: [],
    };
    if (info.callable) record.signature = functionType(info.callable, info.name);
    const doc = leadingDoc(source, node);
    if (doc) record.doc = doc;
    graph.nodes.push(record);
    return record;
  };
  const module = create(source, { name: moduleName, kind: "module" });
  graph.modules.set(source.fileName, module);
  const walk = (node, parent) => {
    const info = symbolInfo(node, checker);
    let record = parent;
    if (info) {
      const symbol = (ts.isFunctionDeclaration(node) || info.kind === "method") && node.name
        ? checker.getSymbolAtLocation(node.name) : undefined;
      const prior = declarationRecords.get(symbol);
      if (prior) {
        // Overload signatures share one static identity with their implementation.
        record = prior;
        if (info.callable?.body) {
          record.startLine = lineAt(node.getStart(source));
          record.endLine = lineAt(node.end - 1);
          record.fingerprint = sha256(node.getText(source));
          record.signature = functionType(info.callable, info.name);
        }
      } else {
        record = create(node, info, parent === module ? undefined : parent);
        if (symbol) declarationRecords.set(symbol, record);
      }
      graph.declarations.set(node, record);
      if (info.callable) graph.declarations.set(info.callable, record);
    }
    ts.forEachChild(node, child => walk(child, record));
  };
  ts.forEachChild(source, child => walk(child, module));
}

function unalias(symbol, checker) {
  return symbol && symbol.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(symbol) : symbol;
}

function recordsFor(symbol, graph, checker) {
  const records = new Set();
  for (const item of [symbol, unalias(symbol, checker)]) {
    for (const declaration of item?.declarations ?? []) {
      const record = graph.declarations.get(declaration);
      if (record) records.add(record);
    }
  }
  return [...records];
}

function requiredModule(node, checker) {
  if (!node || !ts.isCallExpression(node) || !ts.isIdentifier(node.expression) ||
      node.expression.text !== "require" || node.arguments.length !== 1 ||
      !ts.isStringLiteralLike(node.arguments[0])) return undefined;
  const symbol = checker.getSymbolAtLocation(node.expression);
  if (symbol?.declarations?.some(decl => ts.isFunctionDeclaration(decl) || ts.isParameter(decl) ||
      ts.isVariableDeclaration(decl))) return undefined;
  return node.arguments[0].text;
}

function bindingOrigin(expression, checker) {
  const root = firstIdentifier(expression);
  const parts = partsOf(expression);
  if (!root) return undefined;
  const symbol = ts.isShorthandPropertyAssignment(root.parent) && root.parent.name === root
    ? checker.getShorthandAssignmentValueSymbol(root.parent) : checker.getSymbolAtLocation(root);
  for (const node of symbol?.declarations ?? []) {
    if (ts.isImportSpecifier(node)) {
      const statement = node.parent.parent.parent;
      return [statement.moduleSpecifier.text, (node.propertyName ?? node.name).text, ...parts.slice(1)];
    }
    if (ts.isImportClause(node)) {
      return [node.parent.moduleSpecifier.text, ...parts.slice(1)];
    }
    if (ts.isNamespaceImport(node)) {
      return [node.parent.parent.moduleSpecifier.text, ...parts.slice(1)];
    }
    if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference) &&
        ts.isStringLiteralLike(node.moduleReference.expression)) {
      return [node.moduleReference.expression.text, ...parts.slice(1)];
    }
    if (ts.isVariableDeclaration(node) && node.parent.flags & ts.NodeFlags.Const) {
      const required = requiredModule(node.initializer, checker);
      if (required) return [required, ...parts.slice(1)];
    }
    if (ts.isBindingElement(node) && ts.isVariableDeclaration(node.parent.parent) &&
        node.parent.parent.parent.flags & ts.NodeFlags.Const) {
      const required = requiredModule(node.parent.parent.initializer, checker);
      const name = nameOf(node.propertyName ?? node.name);
      if (required && name) return [required, name, ...parts.slice(1)];
    }
  }
  return undefined;
}

const fsRead = new Set(["readFile", "readFileSync", "readdir", "readdirSync", "createReadStream", "stat", "statSync"]);
const fsWrite = new Set(["writeFile", "writeFileSync", "appendFile", "appendFileSync", "unlink", "unlinkSync",
  "mkdir", "mkdirSync", "rm", "rmSync", "rename", "renameSync", "copyFile", "copyFileSync", "createWriteStream"]);
const subprocessCalls = new Set(["spawn", "spawnSync", "exec", "execSync", "execFile", "execFileSync", "fork"]);

function externalEffect(expression, checker) {
  const parts = partsOf(expression);
  const origin = bindingOrigin(expression, checker);
  if (origin) {
    const [packageName, ...member] = origin;
    const module = packageName.replace(/^node:/, "");
    const method = member.at(-1);
    if (module === "fs" || module === "fs/promises") {
      if (fsRead.has(method)) return "file_read";
      if (fsWrite.has(method)) return "file_write";
    }
    if (module === "child_process" && subprocessCalls.has(method)) return "process";
    if (["http", "https", "net", "tls", "axios", "undici", "node-fetch"].includes(module) &&
        (method === undefined || ["get", "post", "request", "fetch", "connect"].includes(method))) {
      return "network";
    }
    if (module === "process" && member[0] === "env") return "credential_read";
  }
  const root = firstIdentifier(expression);
  if (!root) return undefined;
  const symbol = checker.getSymbolAtLocation(root);
  const global = !symbol || symbol.declarations?.every(node => normalized(node.getSourceFile().fileName).startsWith(LIB + "/"));
  if (global && parts.length === 1 && parts[0] === "fetch") return "network";
  if (global && parts[0] === "process" && parts[1] === "env") return "credential_read";
  return undefined;
}

function addEffect(fragment, owner, effect) {
  if (!effect) return;
  if (!fragment.effects.has(owner.id)) fragment.effects.set(owner.id, new Set());
  fragment.effects.get(owner.id).add(effect);
}

function specifierLabel(specifier) {
  if (/^(?:[a-z]:[\\/]|[\\/])/i.test(specifier)) return "<absolute module path>";
  if (/^[a-z][a-z0-9+.-]*:/i.test(specifier)) return "<external module URI>";
  return /^[a-z0-9_@./-]+$/i.test(specifier) ? specifier : "<nonstandard module specifier>";
}

function moduleTarget(specifier, source, graph) {
  const result = ts.resolveModuleName(specifier, source.fileName, options, host).resolvedModule;
  return result ? graph.modules.get(normalized(result.resolvedFileName)) : undefined;
}

function moduleSymbol(source, checker) {
  return checker.getSymbolAtLocation(source);
}

function exportedBy(module, exportName, graph, checker) {
  const source = graph.sources.get(ROOT + "/" + module.path);
  const symbol = moduleSymbol(source, checker);
  if (!symbol) return [];
  const values = checker.getExportsOfModule(symbol);
  const value = values.find(item => item.name === exportName);
  return recordsFor(value, graph, checker);
}

function isConcrete(record) {
  return ["function", "method", "component", "class"].includes(record.kind);
}

function expressionTargets(expression, source, graph, checker) {
  const seen = new Set();
  let reference = expression;
  while (!seen.has(reference)) {
    seen.add(reference);
    const inline = graph.declarations.get(reference);
    if (inline && isConcrete(inline)) return [inline];
    const symbol = checker.getSymbolAtLocation(reference);
    const records = recordsFor(symbol, graph, checker).filter(isConcrete);
    if (records.length) return records;
    const origin = bindingOrigin(reference, checker);
    if (origin) {
      const [specifier, exportName] = origin;
      const module = moduleTarget(specifier, source, graph);
      return module ? exportedBy(module, exportName ?? "default", graph, checker).filter(isConcrete) : [];
    }
    if (ts.isParenthesizedExpression(reference)) {
      reference = reference.expression;
      continue;
    }
    const [declaration] = symbol?.declarations ?? [];
    if (!ts.isIdentifier(reference) || symbol?.declarations?.length !== 1 ||
        !ts.isVariableDeclaration(declaration) || !(declaration.parent.flags & ts.NodeFlags.Const) ||
        !declaration.initializer || !ts.isIdentifier(declaration.initializer)) break;
    reference = declaration.initializer;
  }
  return [];
}

function declaredReceiver(expression, checker) {
  const binding = firstIdentifier(expression);
  const symbol = binding && checker.getSymbolAtLocation(binding);
  for (const decl of symbol?.declarations ?? []) {
    if (!ts.isVariableDeclaration(decl) || !decl.initializer ||
        !(ts.isCallExpression(decl.initializer) || ts.isNewExpression(decl.initializer))) continue;
    const origin = bindingOrigin(decl.initializer.expression, checker);
    if (origin?.[0] === "express" || origin?.[0] === "fastify") return "http";
    if (origin?.[0] === "@modelcontextprotocol/sdk/server/mcp.js" && origin[1] === "McpServer") return "mcp";
  }
  return undefined;
}

function isRuntimeValueRead(node) {
  if ((!ts.isIdentifier(node) && !ts.isPropertyAccessExpression(node)) || ts.isPartOfTypeNode(node)) return false;
  const parent = node.parent;
  if (ts.isPropertyAccessExpression(parent) || ts.isQualifiedName(parent) || ts.isTypeQueryNode(parent) ||
      ts.isImportSpecifier(parent) || ts.isExportSpecifier(parent)) return false;
  if (parent.name === node && !ts.isShorthandPropertyAssignment(parent)) return false;
  if ((ts.isCallExpression(parent) || ts.isNewExpression(parent)) && parent.expression === node) return false;
  if ((ts.isJsxOpeningElement(parent) || ts.isJsxSelfClosingElement(parent) || ts.isJsxClosingElement(parent)) &&
      parent.tagName === node) return false;
  return !(ts.isBinaryExpression(parent) && parent.left === node && parent.operatorToken.kind === ts.SyntaxKind.EqualsToken);
}

function importedValue(expression, source, graph, checker) {
  const origin = bindingOrigin(expression, checker);
  if (!origin) return undefined;
  const [specifier, member] = origin;
  const module = moduleTarget(specifier, source, graph);
  if (!module) return undefined;
  const valueKind = record => !["interface", "type", "module"].includes(record.kind);
  const records = recordsFor(checker.getSymbolAtLocation(expression), graph, checker).filter(valueKind);
  if (records.length === 1) return records[0];
  if (records.length) return module;
  const exported = exportedBy(module, member ?? "default", graph, checker).filter(valueKind);
  return exported.length === 1 ? exported[0] : module;
}

const routeMethods = new Set(["get", "post", "put", "patch", "delete", "head", "options", "all"]);

function registeredHandler(node, checker) {
  if (!ts.isPropertyAccessExpression(node.expression) || node.arguments.length < 2 ||
      !ts.isStringLiteralLike(node.arguments[0]) || !node.arguments[0].text) return undefined;
  const { expression, name } = node.expression;
  const role = declaredReceiver(expression, checker);
  const method = name.text;
  if (role === "http" && routeMethods.has(method)) {
    return { kind: role, label: method.toUpperCase() + " " + node.arguments[0].text };
  }
  if (role === "mcp" && ["tool", "registerTool"].includes(method)) {
    return { kind: role, label: node.arguments[0].text };
  }
  return undefined;
}

function scanReferences(source, graph, checker) {
  const fragment = {
    edges: [], unresolved: [], exports: new Set(), effects: new Map(),
    entrypoints: new Map(), dependencies: new Set(), imports: new Map(),
  };
  const module = graph.modules.get(source.fileName);
  const position = node => source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
  const edge = (owner, target, kind, node) => {
    fragment.dependencies.add(ROOT + "/" + target.path);
    fragment.edges.push({ source: owner.id, target: target.id, kind, path: module.path, line: position(node) });
  };
  const unresolved = (owner, name, kind, node, reason) => {
    fragment.unresolved.push({ source: owner.id, name, kind, path: module.path, line: position(node), reason });
  };
  const importFrom = (owner, specifier, node, kind = "import") => {
    const target = moduleTarget(specifier, source, graph);
    fragment.imports.set(specifier, target?.id);
    if (target) edge(owner, target, kind, node);
    else unresolved(owner, specifierLabel(specifier), kind, node, specifier.startsWith(".") ? "unresolved" : "external");
  };
  const recordExport = (target, node) => {
    fragment.exports.add(target.id);
    edge(module, target, "export", node);
  };

  const exports = moduleSymbol(source, checker);
  for (const exported of exports ? checker.getExportsOfModule(exports) : []) {
    for (const target of recordsFor(exported, graph, checker)) {
      const location = exported.declarations?.find(node => node.getSourceFile() === source);
      recordExport(target, location ?? source);
    }
  }

  const convertEntrypoint = (node, owner) => {
    const registration = registeredHandler(node, checker);
    if (!registration) return;
    const handler = node.arguments.at(-1);
    const targets = expressionTargets(handler, source, graph, checker);
    const kind = registration.kind === "http" ? "route" : "tool";
    if (targets.length !== 1) {
      unresolved(owner, partsOf(handler).join(".") || "<inline handler>", kind, node,
        targets.length ? "ambiguous" : "unresolved");
      return;
    }
    const target = targets[0];
    if (!fragment.entrypoints.has(target.id)) {
      fragment.entrypoints.set(target.id, {
        kind: registration.kind,
        name: registration.label,
        signature: target.signature ?? target.name + "(…)",
      });
    }
    edge(owner, target, kind, node);
  };

  const walk = (node, current, enclosingRuntime) => {
    const owner = graph.declarations.get(node) ?? current;
    const runtime = isConcrete(owner) ? owner : enclosingRuntime;
    if (runtime !== module && isRuntimeValueRead(node)) {
      const dependency = importedValue(node, source, graph, checker);
      if (dependency) edge(runtime, dependency, "import", node);
    }
    if (ts.isImportDeclaration(node) && ts.isStringLiteralLike(node.moduleSpecifier)) {
      importFrom(owner, node.moduleSpecifier.text, node);
    } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference) &&
        ts.isStringLiteralLike(node.moduleReference.expression)) {
      importFrom(owner, node.moduleReference.expression.text, node);
    } else if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteralLike(node.moduleSpecifier)) {
      importFrom(owner, node.moduleSpecifier.text, node, "export");
    } else if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
        cjsExportName(node.left)) {
      const records = graph.declarations.has(node)
        ? [graph.declarations.get(node)]
        : expressionTargets(node.right, source, graph, checker);
      for (const target of records) recordExport(target, node);
      if (ts.isObjectLiteralExpression(node.right)) {
        for (const property of node.right.properties) {
          if (ts.isShorthandPropertyAssignment(property)) {
            const item = checker.getShorthandAssignmentValueSymbol(property);
            for (const target of recordsFor(item, graph, checker)) recordExport(target, property);
          } else if (ts.isPropertyAssignment(property)) {
            for (const target of expressionTargets(property.initializer, source, graph, checker)) recordExport(target, property);
          }
        }
      }
    } else if (ts.isCallExpression(node) || (ts.isNewExpression(node) && node.arguments)) {
      const required = requiredModule(node, checker);
      if (required) {
        importFrom(owner, required, node);
      } else if (node.expression.kind === ts.SyntaxKind.ImportKeyword) {
        const argument = node.arguments[0];
        if (argument && ts.isStringLiteralLike(argument)) importFrom(owner, argument.text, node);
        else unresolved(owner, "<dynamic import>", "import", node, "unsupported");
      } else {
        const parts = partsOf(node.expression);
        addEffect(fragment, owner, externalEffect(node.expression, checker));
        if (!parts.length) {
          unresolved(owner, "<dynamic call>", "call", node, "unsupported");
        } else {
          const targets = expressionTargets(node.expression, source, graph, checker);
          if (targets.length === 1) edge(owner, targets[0], "call", node);
          else {
            const origin = bindingOrigin(node.expression, checker);
            const external = origin && !origin[0].startsWith(".") && !moduleTarget(origin[0], source, graph);
            unresolved(owner, parts.join("."), "call", node,
              targets.length ? "ambiguous" : external ? "external" : "unresolved");
          }
        }
        if (ts.isCallExpression(node)) convertEntrypoint(node, owner);
      }
    } else if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const parts = partsOf(node.tagName);
      if (parts.length > 1 || /^[A-Z]/.test(parts[0] ?? "")) {
        const targets = expressionTargets(node.tagName, source, graph, checker);
        if (targets.length === 1) edge(owner, targets[0], "jsx", node);
        else unresolved(owner, parts.join("."), "jsx", node, targets.length ? "ambiguous" : "unresolved");
      }
    } else if (ts.isPropertyAccessExpression(node)) {
      const effect = externalEffect(node, checker);
      if (effect === "credential_read") addEffect(fragment, owner, effect);
    }
    ts.forEachChild(node, child => walk(child, owner, runtime));
  };
  ts.forEachChild(source, node => walk(node, module, module));
  return fragment;
}

function deduplicated(rows) {
  const byIdentity = new Map(rows.map(row => [JSON.stringify(row), row]));
  return [...byIdentity.entries()].sort(([a], [b]) => compare(a, b)).map(([, row]) => row);
}

function sourceCatalog(source, checker) {
  const catalog = { nodes: [], modules: new Map(), declarations: new Map() };
  collectSymbols(source, catalog, checker);
  return catalog;
}

function exportSurface(source, graph, checker) {
  const symbol = moduleSymbol(source, checker);
  if (!symbol) return "";
  const exports = checker.getExportsOfModule(symbol).map(value => [
    value.name,
    recordsFor(value, graph, checker).map(record => record.id).sort(compare),
  ]);
  exports.sort(([a], [b]) => compare(a, b));
  return JSON.stringify(exports);
}

function collectGraph(sources, checker) {
  const graph = { nodes: [], modules: new Map(), declarations: new Map(), sources };
  const nextCatalogs = new Map();
  for (const [name, source] of sources) {
    const catalog = previousSources.get(name) === source && catalogs.has(name) ? catalogs.get(name)
      : sourceCatalog(source, checker);
    nextCatalogs.set(name, catalog);
    graph.nodes.push(...catalog.nodes);
    for (const [key, value] of catalog.modules) graph.modules.set(key, value);
    for (const [key, value] of catalog.declarations) graph.declarations.set(key, value);
  }
  catalogs = nextCatalogs;
  return graph;
}

function collectFragments(graph, checker, request) {
  const nextExports = new Map();
  const affected = new Set();
  let namespaceChanged = false;
  for (const [name, source] of graph.sources) {
    const surface = exportSurface(source, graph, checker);
    nextExports.set(name, surface);
    if (surface !== previousExports.get(name) || source !== previousSources.get(name)) affected.add(name);
    if (source !== previousSources.get(name) && !ts.isExternalModule(source) && !source.commonJsModuleIndicator) {
      namespaceChanged = true;
    }
  }
  const fileNamesChanged = graph.sources.size !== previousSources.size ||
    [...previousSources.keys()].some(name => !graph.sources.has(name));
  for (const [name, source] of previousSources) {
    if (graph.sources.has(name)) continue;
    affected.add(name);
    if (!ts.isExternalModule(source) && !source.commonJsModuleIndicator) namespaceChanged = true;
  }
  const settingsChanged = request.removed.some(name => CONFIG.test(name)) ||
    Object.keys(request.changed).some(name => CONFIG.test(name));
  const next = new Map();
  const rescanned = [];
  for (const [name, source] of graph.sources) {
    const current = fragments.get(name);
    const importChanged = current && fileNamesChanged && [...current.imports].some(([specifier, target]) =>
      moduleTarget(specifier, source, graph)?.id !== target);
    if (!current || namespaceChanged || settingsChanged || affected.has(name) ||
        [...current.dependencies].some(dependency => affected.has(dependency)) || importChanged) {
      next.set(name, scanReferences(source, graph, checker));
      rescanned.push(relative(name));
    } else {
      next.set(name, current);
    }
  }
  previousExports = nextExports;
  fragments = next;
  return rescanned;
}

function extract(request) {
  updateProject(request);
  const program = service.getProgram();
  const sourceList = (program?.getSourceFiles() ?? []).filter(source => files.has(source.fileName))
    .sort((a, b) => compare(a.fileName, b.fileName));
  const sources = new Map(sourceList.map(source => [source.fileName, source]));
  const parsedPaths = [...sources.entries()].filter(([name, source]) => previousSources.get(name) !== source)
    .map(([name]) => relative(name));
  const checker = program?.getTypeChecker();
  const graph = collectGraph(sources, checker);
  const resolvedPaths = collectFragments(graph, checker, request);
  previousSources = sources;

  const nodes = new Map(graph.nodes.map(record => [record.id, { ...record, effects: [] }]));
  const edges = [];
  const unresolved = [];
  for (const fragment of fragments.values()) {
    edges.push(...fragment.edges);
    unresolved.push(...fragment.unresolved);
    for (const id of fragment.exports) nodes.get(id).exported = true;
    for (const [id, effects] of fragment.effects) nodes.get(id).effects = [...effects].sort(compare);
    for (const [id, entrypoint] of fragment.entrypoints) nodes.get(id).entrypoint ??= entrypoint;
  }
  return {
    nodes: [...nodes.values()].sort((a, b) => compare(a.id, b.id)),
    edges: deduplicated(edges),
    unresolved: deduplicated(unresolved),
    parsedPaths,
    resolvedPaths,
  };
}

process.stdout.write(JSON.stringify({ ready: true }) + "\n");
const reader = readline.createInterface({ input: process.stdin, crlfDelay: Infinity, terminal: false });
reader.on("line", line => {
  try {
    process.stdout.write(JSON.stringify(extract(JSON.parse(line))) + "\n");
  } catch (error) {
    process.stdout.write(JSON.stringify({ error: String(error.message ?? error) }) + "\n");
  }
});
reader.on("close", () => service.dispose());
