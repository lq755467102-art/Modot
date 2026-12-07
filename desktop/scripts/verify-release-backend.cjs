const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

// Run the shipped interpreter against the shipped backend, including lazy context imports.
function verifyReleaseBackend(resourceRoot) {
  const root = fs.realpathSync(resourceRoot);
  const backend = path.join(root, "backend");
  const compiler = path.join(backend, "atlas-core", "compiler");
  for (const name of ["lib/typescript.js", "lib/lib.d.ts", "LICENSE.txt", "ThirdPartyNoticeText.txt"]) {
    if (!fs.statSync(path.join(compiler, name), { throwIfNoEntry: false })?.isFile())
      throw Error("Missing Atlas compiler asset: " + name);
  }
  const python = path.join(root, "python", "python.exe");
  const temp = fs.realpathSync(os.tmpdir());
  const profile = fs.mkdtempSync(path.join(temp, "modot-release-smoke-"));
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    !/^(HARNESS_|MODOT_|PYTHON)/i.test(key)));
  Object.assign(env, { HARNESS_APP: backend, HARNESS_DATA: profile });
  const program = [
    "import sys; from pathlib import Path",
    "root = Path(sys.argv[1]).resolve(); sys.path.insert(0, str(root))",
    "from bin import server",
    "from loop import archived_conversations, atlas_observations, context_manager, context_view, history_groups, input_budget, native_atlas",
    "from atlas_core import contracts, ts_extractor",
    "for module in (server, archived_conversations, atlas_observations, context_manager, context_view, history_groups, input_budget, native_atlas, contracts, ts_extractor):",
    "    if not Path(module.__file__).resolve().is_relative_to(root):",
    "        raise RuntimeError('Imported outside packaged backend: ' + module.__name__)",
    "contracts._schema('atlas.schema.json')",
    "contracts._schema('boundaries.schema.json')",
    "if not Path(ts_extractor.__file__).with_name('ts_extract.cjs').is_file():",
    "    raise RuntimeError('Missing Atlas TypeScript extractor')",
  ].join("\n");
  try {
    const check = spawnSync(python, ["-I", "-B", "-c", program, backend], {
      cwd: profile, env, encoding: "utf8", windowsHide: true, timeout: 30000,
    });
    if (check.error || check.status !== 0)
      throw Error("Packaged backend cannot load: " + (check.error || check.stderr.trim()));
  } finally {
    if (path.dirname(fs.realpathSync(profile)) === temp && !fs.lstatSync(profile).isSymbolicLink())
      fs.rmSync(profile, { recursive: true, force: true });
  }
}

module.exports = { verifyReleaseBackend };
if (require.main === module) {
  if (process.argv.length !== 3) throw Error("Usage: node verify-release-backend.cjs <app.asar.unpacked>");
  verifyReleaseBackend(process.argv[2]);
  console.log("Packaged backend imports verified.");
}
