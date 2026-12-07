"""Run the TypeScript worker against isolated, in-memory inputs."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core.contracts import validate_atlas  # noqa: E402
from atlas_core.engine import AtlasEngine, ScanLimits  # noqa: E402
from atlas_core.ts_extractor import TypeScriptExtractionError, TypeScriptExtractor  # noqa: E402


class TypeScriptExtractorTests(unittest.TestCase):
    def setUp(self):
        node = os.environ.get("MODOT_ATLAS_NODE")
        compiler = os.environ.get("MODOT_ATLAS_COMPILER")
        if not node or not compiler:
            self.skipTest("Set MODOT_ATLAS_NODE and MODOT_ATLAS_COMPILER for a trusted TypeScript runtime.")
        self.extractor = self.enterContext(TypeScriptExtractor(node, compiler))

    def compiler_fixture(self, version, *, without=()):
        # Deliberately simulate only the metadata gate. The other tests run
        # with the actual compiler distribution supplied by the environment.
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "fixture.cjs"
        path.write_text(
            "module.exports = Object.create(require(" + json.dumps(str(self.extractor.compiler)) + "));\n"
            "Object.defineProperty(module.exports, 'version', {value:" + json.dumps(version) + "});\n"
            + "".join("Object.defineProperty(module.exports, " + json.dumps(name) + ", {value: undefined});\n"
                      for name in without),
            encoding="utf-8",
        )
        return TypeScriptExtractor(self.extractor.node, path)

    def test_stable_version_range_boundaries(self):
        for version in ("5.8.3", "5.9.0", "6.0.0", "6.0.99"):
            with self.subTest(version=version), self.compiler_fixture(version) as worker:
                self.assertEqual(worker.extract({}), {"nodes": [], "edges": [], "unresolved": []})
        for version in ("5.8.2", "6.1.0", "7.0.0"):
            with self.subTest(version=version), self.compiler_fixture(version) as worker:
                with self.assertRaisesRegex(TypeScriptExtractionError, r"outside the Atlas range"):
                    worker.extract({})
        for version in ("5.8.3-beta", "6.0.0-dev.20260101", "6.0"):
            with self.subTest(version=version), self.compiler_fixture(version) as worker:
                with self.assertRaisesRegex(TypeScriptExtractionError, r"stable TypeScript release"):
                    worker.extract({})

    def test_supported_version_still_checks_required_compiler_apis(self):
        with self.compiler_fixture("5.8.3", without=("resolveModuleName", "isPartOfTypeNode")) as worker:
            with self.assertRaisesRegex(TypeScriptExtractionError, r"missing: .*resolveModuleName.*isPartOfTypeNode"):
                worker.extract({"entry.ts": "export const sample = 1;"})

    def test_compiler_resolves_import_aliases_jsx_and_direct_methods(self):
        result = self.extractor.extract({
            "src/app.tsx": (
                "import { format as formatText, Button, Controls } from './controls';\n"
                "export function App(name: string) {\n"
                "  const local = formatText;\n"
                "  local(name); new Controls().render(); return <Button />;\n"
                "}\n"
            ),
            "src/controls.tsx": (
                "export function format(value: string) { return value; }\n"
                "export function Button() { return <button />; }\n"
                "export class Controls { render() { return format('controls'); } }\n"
            ),
        })
        edges = {(row["source"], row["target"], row["kind"]) for row in result["edges"]}
        self.assertIn(("src/app.tsx#<module>", "src/controls.tsx#<module>", "import"), edges)
        self.assertIn(("src/app.tsx#App", "src/controls.tsx#format", "call"), edges)
        self.assertIn(("src/app.tsx#App", "src/controls.tsx#Button", "jsx"), edges)
        self.assertIn(("src/controls.tsx#Controls.render", "src/controls.tsx#format", "call"), edges)
        nodes = {row["id"]: row for row in result["nodes"]}
        self.assertEqual(nodes["src/app.tsx#App"]["signature"], "App(name: string)")
        self.assertEqual(nodes["src/app.tsx#App"]["startLine"], 2)
        self.assertEqual(nodes["src/app.tsx#App"]["endLine"], 5)

    def test_commonjs_exports_and_effects_follow_import_binding(self):
        result = self.extractor.extract({
            "shared.cjs": "function warm() {} module.exports = {warm};",
            "shell.cjs": (
                "const {warm: boot} = require('./shared.cjs'); const fs = require('node:fs');\n"
                "exports.run = function run(){ boot(); fs.writeFile('ignored'); };"
            ),
            "shadow.ts": (
                "export function run(require: (name: string) => void, fetch: () => void) {\n"
                "  require('./shared.cjs'); fetch();\n"
                "}"
            ),
        })
        records = {row["id"]: row for row in result["nodes"]}
        self.assertTrue(records["shared.cjs#warm"]["exported"])
        self.assertTrue(records["shell.cjs#run"]["exported"])
        self.assertEqual(records["shell.cjs#run"]["effects"], ["file_write"])
        self.assertEqual(records["shadow.ts#run"]["effects"], [])
        self.assertTrue(any(edge["target"] == "shared.cjs#warm" and edge["kind"] == "call"
                            for edge in result["edges"]))
        self.assertFalse(any(edge["path"] == "shadow.ts" and edge["kind"] == "import"
                             for edge in result["edges"]))

    def test_known_http_and_mcp_registrations_have_anchored_handlers(self):
        result = self.extractor.extract({
            "routes.ts": (
                "import express from 'express';\n"
                "import {McpServer} from '@modelcontextprotocol/sdk/server/mcp.js';\n"
                "import {show} from './view';\n"
                "const app = express();\n"
                "const mcp = new McpServer({name:'fixture',version:'1'});\n"
                "app.get('/show', show);\n"
                "app.put('/write', (request) => fetch(request.url));\n"
                "mcp.registerTool('show-item', {}, (args) => show(args));"
            ),
            "view.ts": "export function show(id: string) { return id; }",
        })
        entrypoints = {row["entrypoint"]["name"]: row for row in result["nodes"] if "entrypoint" in row}
        self.assertEqual(entrypoints["GET /show"]["id"], "view.ts#show")
        self.assertEqual(entrypoints["GET /show"]["entrypoint"]["signature"], "show(id: string)")
        self.assertEqual(entrypoints["PUT /write"]["effects"], ["network"])
        self.assertEqual(entrypoints["show-item"]["entrypoint"]["kind"], "mcp")
        self.assertEqual({edge["kind"] for edge in result["edges"] if edge["kind"] in {"route", "tool"}},
                         {"route", "tool"})

    def test_warm_change_reparses_one_file_and_only_rebinds_affected_edges(self):
        sources = {
            "entry.ts": "import {old} from './shared'; export function invoke(){ return old(); }",
            "shared.ts": "export function old(){return 1;}",
            "unrelated.ts": "export const value = 4;",
        }
        before = self.extractor.extract(sources)
        self.assertTrue(any(edge["target"] == "shared.ts#old" and edge["kind"] == "call"
                            for edge in before["edges"]))
        changed = {**sources, "shared.ts": "export function newName(){return 2;}"}
        after = self.extractor.extract(changed)
        self.assertEqual(self.extractor.parsed_paths, ("shared.ts",))
        self.assertEqual(self.extractor.resolved_paths, ("entry.ts", "shared.ts"))
        self.assertFalse(any(edge["target"] == "shared.ts#old" for edge in after["edges"]))
        self.assertTrue(any(row["name"] == "old" and row["reason"] == "unresolved" for row in after["unresolved"]))
        self.assertEqual(self.extractor.extract(dict(reversed(tuple(changed.items())))), after)
        self.assertEqual(self.extractor.parsed_paths, ())
        self.assertEqual(self.extractor.resolved_paths, ())
        validate_atlas({
            "schema": "modot.atlas/1-draft",
            "scope": {"projectRoot": "/fixture", "headRevision": "after", "baseRevision": "before", "runId": None},
            "modules": [],
            "codeGraph": {**after, "blastRadius": [], "orphanSymbols": []},
            "behaviorPlane": {"bindings": [], "steps": [], "entrypoints": [], "deliverables": []},
            "consistencyAlerts": [],
        })

    def test_compiler_reads_only_virtual_snapshot_and_never_persists_raw_initializers(self):
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory) / "outside.ts"
            external.write_text("export function neverLoadThis() {}", encoding="utf-8")
            result = self.extractor.extract({
                "tsconfig.json": json.dumps({"compilerOptions": {
                    "baseUrl": ".", "paths": {"@external": [external.as_posix()], "@ok": ["included.ts"]},
                }}),
                "entry.ts": (
                    "import {neverLoadThis} from '@external'; import {known} from '@ok';\n"
                    "export function run(token: 'secret-type' = 'secret-initializer') {\n"
                    "  known(); neverLoadThis(); table[token]();\n"
                    "}\n"
                ),
                "included.ts": "export function known() {}",
            })
        output = json.dumps(result)
        self.assertNotIn("secret-initializer", output)
        self.assertNotIn("secret-type", output)
        self.assertTrue(any(edge["target"] == "included.ts#known" for edge in result["edges"]))
        self.assertFalse(any(edge["target"].endswith("#neverLoadThis") for edge in result["edges"]))
        self.assertTrue(any(row["name"] == "<dynamic call>" and row["reason"] == "unsupported"
                            for row in result["unresolved"]))
        self.assertNotIn(str(external), output)
        with self.assertRaises(ValueError):
            self.extractor.extract({"../outside.ts": "export const outside = 1;"})


    def test_external_import_diagnostics_never_expose_credentials_or_absolute_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            project = base / "project"
            project.mkdir()
            cache = base / "cache"
            engine = AtlasEngine(project, cache, ScanLimits(8192, 20), typescript=self.extractor)
            sources = {
                "external.ts": (
                    "import 'https://user:FIXTURE_PASSWORD@example.test/pkg?secret=FIXTURE_QUERY';\n"
                    "export * from 'file:///Users/FIXTURE_USER/private.ts';\n"
                    "import 'C:/Users/FIXTURE_DRIVE/file.ts';\n"
                    "import 'data:text/javascript,FIXTURE_DATA';\n"
                    "import 'pkg?key=FIXTURE_BARE';\n"
                    "import '/home/FIXTURE_POSIX/other.ts';\n"
                    "import 'ordinary-package';\n"
                ).encode("utf-8"),
            }
            snapshot = engine.snapshot_sources(sources)
            labels = {row["name"] for row in snapshot.unresolved}
            self.assertEqual(labels, {"ordinary-package", "<external module URI>", "<absolute module path>",
                                      "<nonstandard module specifier>"})
            cached = next(cache.glob(f"*/{snapshot.revision}.json")).read_text(encoding="utf-8")
            self.assertNotIn("FIXTURE_", json.dumps(snapshot.unresolved))
            self.assertNotIn("FIXTURE_", cached)

    def test_named_namespace_and_commonjs_runtime_data_reads_are_import_edges(self):
        result = self.extractor.extract({
            "settings.ts": "export const POLICY = true; export const details = {enabled: true};",
            "main.ts": (
                "import {POLICY} from './settings'; import * as data from './settings';\n"
                "export function decide() { const local = POLICY; return local && data.details.enabled; }\n"
                "export function shorthand() { return {POLICY}; }\n"
                "export function shadow(POLICY: boolean) { return POLICY; }\n"
                "export function typeOnly(): typeof POLICY { return true; }"
            ),
            "shared.cjs": "const MODE = 7; module.exports = { MODE };",
            "cli.cjs": (
                "const {MODE} = require('./shared.cjs');\n"
                "exports.choose = function choose() { return MODE; };"
            ),
        })
        data = {(edge["source"], edge["target"]) for edge in result["edges"] if edge["kind"] == "import"}
        self.assertIn(("main.ts#decide", "settings.ts#POLICY"), data)
        self.assertIn(("main.ts#decide", "settings.ts#details"), data)
        self.assertIn(("main.ts#shorthand", "settings.ts#POLICY"), data)
        self.assertIn(("cli.cjs#choose", "shared.cjs#MODE"), data)
        self.assertFalse(any(source in {"main.ts#shadow", "main.ts#typeOnly"} for source, _ in data))
        self.assertFalse(any(edge["kind"] == "call" and edge["target"] in {"settings.ts#POLICY", "settings.ts#details"}
                             for edge in result["edges"]))
