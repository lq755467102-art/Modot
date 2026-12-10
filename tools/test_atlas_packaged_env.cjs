const assert = require("node:assert/strict");
const fs = require("node:fs");
const { wrap } = require("node:module");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const desktop = path.resolve(__dirname, "../desktop");
const main = path.join(desktop, "main.js");
const profile = path.join(__dirname, "atlas-fixture-profile");
const electron = path.join(desktop, "fixture-electron.exe");
const atlasOverrides = {
  HARNESS_ATLAS_API_KEY: "synthetic-atlas-key",
  HARNESS_ATLAS_BASE_URL: "https://atlas-fixture.invalid/v1",
  HARNESS_ATLAS_MODEL: "fixture-atlas-model",
  HARNESS_ATLAS_TIMEOUT: "15",
  harness_atlas_max_tokens: "10",
};

function backendEnvironment(isPackaged) {
  let launchedEnv;
  const events = { on() {} };
  const app = {
    isPackaged,
    getPath: () => profile,
    requestSingleInstanceLock: () => true,
    on() {},
    commandLine: { appendSwitch() {} },
    whenReady: () => new Promise(() => {}),
  };
  const modules = {
    electron: { app },
    child_process: {
      spawn(_command, _args, options) {
        launchedEnv = options.env;
        return { ...events, stdout: events, stderr: events };
      },
    },
    "./stdio-guard.cjs": () => {},
    "./lifecycle-v2.cjs": () => ({}),
    "./bridge-v2.cjs": () => ({}),
    [path.join(desktop, "find-python.cjs")]: {},
  };
  // Call the production backend spawn with the packaged flag and no Electron
  // window or child process. The fixtures do not read or modify any profile.
  vm.runInNewContext(
    wrap(fs.readFileSync(main, "utf8") + "\npyInfo = { cmd: 'fixture-python', args: [] }; startPython();"),
    {
      process: {
        env: {
          ...atlasOverrides,
          HARNESS_ATLAS_NODE: "ambient-node.exe",
          HARNESS_ATLAS_NODE_MODE: "ambient",
          HARNESS_ATLAS_TYPESCRIPT: "ambient-compiler.js",
          HARNESS_MODELS: "ambient-models.json",
          HARNESS_CREDS: "ambient-credentials.env",
          HARNESS_PORT: "18900",
        },
        execPath: electron,
        resourcesPath: path.join(desktop, "fixtures"),
      },
    },
    { filename: main },
  )({}, name => Object.hasOwn(modules, name) ? modules[name] : require(name), {}, main, desktop);
  assert.ok(launchedEnv);
  return launchedEnv;
}

test("packaged backend ignores ambient Atlas overrides and uses its own profile", () => {
  const env = backendEnvironment(true);
  assert.deepEqual(Object.keys(env).filter(name => /^HARNESS_ATLAS_/i.test(name)).sort(),
    ["HARNESS_ATLAS_NODE", "HARNESS_ATLAS_NODE_MODE"]);
  assert.equal(env.HARNESS_ATLAS_NODE, electron);
  assert.equal(env.HARNESS_ATLAS_NODE_MODE, "electron");
  assert.equal(env.HARNESS_MODELS, path.join(profile, "data", "models.json"));
  assert.equal(env.HARNESS_CREDS, path.join(profile, "data", "credentials.env"));
  assert.equal(env.HARNESS_PORT, "18900");
});

test("source launches retain their own Atlas overrides", () => {
  const env = backendEnvironment(false);
  for (const [name, value] of Object.entries(atlasOverrides)) {
    assert.equal(env[name], value);
  }
  assert.equal(env.HARNESS_ATLAS_TYPESCRIPT, "ambient-compiler.js");
  assert.equal(env.HARNESS_MODELS, "ambient-models.json");
  assert.equal(env.HARNESS_CREDS, "ambient-credentials.env");
});
