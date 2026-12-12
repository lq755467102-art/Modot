"""Tests for 4D->1D graph projection, 3D pure-code clustering, annotations, impact scale, and TurnLedger."""

import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "atlas-core"))

from atlas_core.annotations import AnnotationStore, StructuralIndex, symbol_fingerprints_map
from atlas_core.clustering import _slug
from atlas_core.engine import AtlasEngine, ScanLimits
from atlas_core.graph import build_annotation_plan, build_graph, module_paths_map, submodule_paths_map
from atlas_core.turns import TurnLedger


def _write_files(root: Path, mapping: dict[str, str]):
    for rel, text in mapping.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class AtlasGraphTests(unittest.TestCase):
    def _scan(self, files: dict[str, str]):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-graph-"))
        proj = Path(tmp) / "proj"
        cache = Path(tmp) / "cache"
        proj.mkdir()
        _write_files(proj, files)
        engine = AtlasEngine(proj, cache, ScanLimits(max_file_bytes=262144, max_files=200))
        before = engine.snapshot_sources({})
        after = engine.scan()
        return proj, cache, engine, before, after

    def test_small_repo_auto_flattens_to_2d_and_uses_real_docstrings_or_facts(self):
        _, _, _, before, after = self._scan({
            "main.py": '"""Run the game loop."""\nfrom loop import tick\ndef main():\n    return tick()\n',
            "loop.py": "def tick():\n    return helper()\ndef helper():\n    return 1\n",
        })
        graph = build_graph(before, after, run_id="tiny")
        ov = graph["overview"]
        self.assertEqual("2d", ov["mode"])
        self.assertEqual([], ov["layers"])
        files = {row["path"]: row for row in ov["files"]}
        self.assertEqual("Run the game loop.", files["main.py"]["summary"])
        self.assertEqual("doc", files["main.py"]["annotationSource"])
        self.assertEqual("", files["loop.py"]["summary"])
        self.assertEqual("facts", files["loop.py"]["annotationSource"])
        self.assertEqual(["tick", "helper"], files["loop.py"]["facts"])
        # 1D intra-file call edge is captured!
        internal = graph["symbols"]["internalEdges"]
        self.assertTrue(any(e["source"] == "loop.py#tick" and e["target"] == "loop.py#helper" for e in internal))

    def test_4d_layers_boundary_descriptions_and_relation_annotations(self):
        files = {
            "atlas.boundaries.json": json.dumps({
                "modules": {
                    "api": {"paths": ["api"], "description": "对外 HTTP 接入模块"},
                    "core": ["core"],
                    "store": ["store"],
                },
            }),
            "core/__init__.py": '"""Order processing domain logic."""\n',
        }
        for i in range(4):
            files[f"api/route_{i}.py"] = f"from core.order_{i} import handle_{i}\ndef endpoint_{i}():\n    return handle_{i}()\n"
            files[f"core/order_{i}.py"] = f"from store.repo_{i} import save_{i}\ndef handle_{i}():\n    return save_{i}()\n"
            files[f"store/repo_{i}.py"] = f"def save_{i}():\n    return {i}\n"

        proj, cache, _, before, after = self._scan(files)
        store = AnnotationStore(proj, cache)
        store.apply(
            [
                {"targetType": "relation", "target": "api->core", "summary": "api 靠 core 执行订单业务校验"},
                {"targetType": "module", "target": "core", "summary": "核心订单域", "capabilities": ["订单校验", "状态流转"]},
            ],
            live_files=after.files,
            live_modules=module_paths_map(after),
        )
        ov = build_graph(before, after, annotations=store.load())["overview"]
        self.assertEqual("4d", ov["mode"])
        layer_ids = [layer["id"] for layer in ov["layers"]]
        self.assertNotIn("layer:tests", layer_ids)
        self.assertIn("layer:core", layer_ids)
        mods = {row["id"]: row for row in ov["modules"]}
        self.assertEqual(("对外 HTTP 接入模块", "config"), (mods["api"]["summary"], mods["api"]["annotationSource"]))
        self.assertEqual(["订单校验", "状态流转"], mods["core"]["capabilities"])
        self.assertEqual(("", "facts"), (mods["store"]["summary"], mods["store"]["annotationSource"]))
        rel = next(r for r in ov["relations"] if r["from"] == "api" and r["to"] == "core")
        self.assertEqual("api 靠 core 执行订单业务校验", rel["label"])
        self.assertFalse(rel["labelStale"])

    def test_3d_pure_code_clustering_separates_shared_hub_and_clusters_flat_dir(self):
        # 14 flat files inside `loop/`: 1 shared hub + 3 coherent feature families.
        files = {
            "loop/common.py": "def log(msg):\n    return msg\n",
            "loop/plugin_loader.py": "from loop.common import log\nfrom loop.plugin_runtime import start\ndef load():\n    log('l')\n    return start()\n",
            "loop/plugin_runtime.py": "from loop.common import log\nfrom loop.plugin_hooks import run_hook\ndef start():\n    log('r')\n    return run_hook()\n",
            "loop/plugin_hooks.py": "from loop.common import log\ndef run_hook():\n    return log('h')\n",
            "loop/plugin_mcp.py": "from loop.common import log\nfrom loop.plugin_runtime import start\ndef mcp():\n    log('m')\n    return start()\n",
            "loop/memory_store.py": "from loop.common import log\ndef save_mem():\n    return log('ms')\n",
            "loop/memory_tree.py": "from loop.common import log\nfrom loop.memory_store import save_mem\ndef index_mem():\n    log('mt')\n    return save_mem()\n",
            "loop/memory_notes.py": "from loop.common import log\nfrom loop.memory_tree import index_mem\ndef add_note():\n    log('mn')\n    return index_mem()\n",
            "loop/memory_search.py": "from loop.common import log\nfrom loop.memory_tree import index_mem\ndef query_mem():\n    log('mq')\n    return index_mem()\n",
            "loop/sandbox_policy.py": "from loop.common import log\ndef allow():\n    return log('sp')\n",
            "loop/sandbox_exec.py": "from loop.common import log\nfrom loop.sandbox_policy import allow\ndef exec_cmd():\n    log('se')\n    return allow()\n",
            "loop/sandbox_guard.py": "from loop.common import log\nfrom loop.sandbox_exec import exec_cmd\ndef guard():\n    log('sg')\n    return exec_cmd()\n",
            "loop/sandbox_win.py": "from loop.common import log\nfrom loop.sandbox_policy import allow\ndef win_run():\n    log('sw')\n    return allow()\n",
            "ui/view.py": "from loop.plugin_loader import load\ndef render():\n    return load()\n",
        }
        proj, cache, engine, before, after = self._scan(files)
        ov = build_graph(before, after)["overview"]
        loop_subs = [s for s in ov["submodules"] if s["moduleId"] == "loop"]
        self.assertGreaterEqual(len(loop_subs), 3)
        self.assertLessEqual(len(loop_subs), 7)
        hub = next((s for s in loop_subs if s["isHub"]), None)
        self.assertIsNotNone(hub)
        self.assertIn("loop/common.py", hub["paths"])

        # AI can override 3D grouping and new files auto-attach.
        store = AnnotationStore(proj, cache)
        store.apply(
            [{
                "targetType": "submodule",
                "target": "loop",
                "submodules": [
                    {"id": "loop::plugins", "name": "插件系统", "summary": "加载与运行插件",
                     "paths": ["loop/plugin_loader.py", "loop/plugin_runtime.py", "loop/plugin_hooks.py", "loop/plugin_mcp.py"]},
                    {"id": "loop::memory", "name": "记忆存储", "summary": "长期记忆索引与检索",
                     "paths": ["loop/memory_store.py", "loop/memory_tree.py", "loop/memory_notes.py", "loop/memory_search.py"]},
                    {"id": "loop::sandbox", "name": "安全沙箱", "summary": "隔离命令执行",
                     "paths": ["loop/sandbox_policy.py", "loop/sandbox_exec.py", "loop/sandbox_guard.py", "loop/sandbox_win.py"]},
                    {"id": "loop::base", "name": "基础底座", "paths": ["loop/common.py"], "isHub": True},
                ],
            }],
            live_files=after.files,
            live_modules=module_paths_map(after),
        )
        # Add a new plugin file without re-annotating -> should auto-attach to loop::plugins!
        (proj / "loop/plugin_extra.py").write_text(
            "from loop.plugin_runtime import start\ndef extra():\n    return start()\n",
            encoding="utf-8",
        )
        after2 = engine.scan(["loop/plugin_extra.py"])
        ov2 = build_graph(after, after2, annotations=store.load())["overview"]
        plugin_sub = next(s for s in ov2["submodules"] if s["id"] == "loop::plugins")
        self.assertEqual("插件系统", plugin_sub["name"])
        self.assertIn("loop/plugin_extra.py", plugin_sub["paths"])
        self.assertIn("loop/plugin_extra.py", plugin_sub["newPaths"])
        # Outward 3D->4D link carries exact calls/imports/samples, and 4D relation carries subBreakdown!
        self.assertTrue(plugin_sub["externalIn"])
        ext_in = next(x for x in plugin_sub["externalIn"] if x["moduleId"] == "ui")
        self.assertGreaterEqual(ext_in["calls"], 1)
        self.assertTrue(ext_in["samples"])
        rel_ui_loop = next(r for r in ov2["relations"] if r["from"] == "ui" and r["to"] == "loop")
        self.assertFalse(rel_ui_loop["protocol"])
        self.assertTrue(any(b["toSub"] == "loop::plugins" and b["calls"] >= 1 for b in rel_ui_loop["subBreakdown"]))

    def test_cross_language_protocol_relation_annotation_emits_distinct_protocol_edge(self):
        proj, cache, _, before, after = self._scan({
            "web/app.py": "def render_ui():\n    return 'ok'\n",
            "web/panel.py": "from web.app import render_ui\ndef show():\n    return render_ui()\n",
            "server/rpc.py": "from core.engine import run\ndef serve():\n    return run()\n",
            "server/boot.py": "from server.rpc import serve\ndef start():\n    return serve()\n",
            "core/engine.py": "def run():\n    return 42\n",
            "core/store.py": "def save():\n    return True\n",
        })
        store = AnnotationStore(proj, cache)
        store.apply(
            [{"targetType": "relation", "target": "web->server", "summary": "web 靠 server 通过 JSON-RPC 拉取数据"}],
            live_files=after.files,
            live_modules=module_paths_map(after),
        )
        ov = build_graph(before, after, annotations=store.load())["overview"]
        proto = next(r for r in ov["relations"] if r["from"] == "web" and r["to"] == "server")
        self.assertTrue(proto["protocol"])
        self.assertEqual((0, 0), (proto["calls"], proto["imports"]))
        self.assertEqual("web 靠 server 通过 JSON-RPC 拉取数据", proto["label"])
        static_rel = next(r for r in ov["relations"] if r["from"] == "server" and r["to"] == "core")
        self.assertFalse(static_rel["protocol"])
        self.assertGreaterEqual(static_rel["calls"], 1)

    def test_programmatic_manifest_docs_auto_summaries_and_scratch_isolation(self):
        proj, _, _, before, after = self._scan({
            "desktop/package.json": json.dumps({"name": "app-desktop", "description": "桌面端界面外壳，负责渲染与交互"}),
            "desktop/main.py": "from core.engine import run\ndef boot():\n    return run()\n",
            "desktop/panel.py": "def draw():\n    return 1\n",
            "core/engine.py": '"""核心推理调度引擎。"""\ndef run():\n    return 42\n',
            "core/worker.py": "def work():\n    return 1\n",
            ".scratch/tmp_probe.py": "def probe():\n    return 0\n",
        })
        ov = build_graph(before, after)["overview"]
        mods = {m["id"]: m for m in ov["modules"]}
        self.assertEqual("桌面端界面外壳，负责渲染与交互", mods["desktop"]["summary"])
        self.assertEqual("核心推理调度引擎。", mods["core"]["summary"])
        self.assertTrue(mods["desktop"]["autoSummary"])
        self.assertEqual("layer:tests", mods[".scratch"]["layerId"])
        cov = ov["annotationCoverage"]
        self.assertEqual(0, cov["modulesAnnotated"])
        self.assertEqual(2, cov["modulesTotal"])
        self.assertIn("desktop", cov["unannotatedModules"])
        self.assertIn("desktop->core", cov["unannotatedRelations"])

    def test_orthogonal_impact_scales_bypass_risks_and_retired_modules(self):
        proj, _, engine, _, base = self._scan({
            "api/a.py": "from core.service import compute\ndef route_a():\n    return compute()\n",
            "api/b.py": "from core.service import compute\ndef route_b():\n    return compute()\n",
            "core/service.py": "def compute():\n    return 1\n",
            "core/helper.py": "def util():\n    return 2\n",
            "legacy/old.py": "def retired():\n    return 0\n",
        })
        # 1. Local edit inside `core/helper.py` -> 版内变更
        (proj / "core/helper.py").write_text("def util():\n    return 3\n", encoding="utf-8")
        snap1 = engine.scan(["core/helper.py"])
        ov1 = build_graph(base, snap1)["overview"]
        self.assertEqual(("local", "版内变更"), (ov1["impact"]["scale"], ov1["impact"]["label"]))

        # 2. Modify `core/service.py` while `api/a.py` & `api/b.py` stay untouched -> 多板块变更 + bypass callers!
        (proj / "core/service.py").write_text("def compute():\n    return 99\n", encoding="utf-8")
        snap2 = engine.scan(["core/service.py"])
        ov2 = build_graph(snap1, snap2)["overview"]
        self.assertEqual(("cross_module", "多板块变更"), (ov2["impact"]["scale"], ov2["impact"]["label"]))
        bypass = [r for r in ov2["risks"] if r["kind"] == "bypass"]
        self.assertEqual(1, len(bypass))
        self.assertEqual(2, len(bypass[0]["callers"]))

        # 3. Retire `legacy/old.py` (entire 4D module retired) -> 架构变更 + retiredModules!
        (proj / "legacy/old.py").unlink()
        snap3 = engine.scan(["legacy/old.py"])
        ov3 = build_graph(snap2, snap3)["overview"]
        self.assertEqual(("architectural", "架构变更"), (ov3["impact"]["scale"], ov3["impact"]["label"]))
        self.assertIn("legacy", ov3["impact"]["retiredModules"])
        self.assertTrue(any(m["id"] == "legacy" and m["change"] == "removed" for m in ov3["modules"]))

    def test_turn_ledger_records_batches_and_preserves_historical_symbol_diffs(self):
        proj, cache, engine, _, snap0 = self._scan({
            "ui/btn.py": "from api.orders import submit\ndef on_click():\n    return submit()\n",
            "api/orders.py": "def submit():\n    return 'draft'\n\ndef keep():\n    return 1\n",
        })
        ledger = TurnLedger(proj, cache)
        snap0_blobs = {
            "ui/btn.py": (proj / "ui/btn.py").read_bytes(),
            "api/orders.py": (proj / "api/orders.py").read_bytes(),
        }
        # Turn 1: change draft -> live
        (proj / "api/orders.py").write_text("def submit():\n    return 'live'\n\ndef keep():\n    return 1\n", encoding="utf-8")
        snap1 = engine.scan(["api/orders.py"])
        ov1 = build_graph(snap0, snap1)["overview"]
        t1 = ledger.record_turn(
            base_snapshot=snap0,
            head_snapshot=snap1,
            base_blobs=snap0_blobs,
            title="提交按钮从草稿改为直发",
            kind="behavior",
            topic_title="订单提交流程改造",
            before_after={"before": "点击仅保存草稿", "after": "点击直接提交审批"},
            flows=[{
                "title": "按钮直发主链路",
                "trigger": "点击提交按钮",
                "steps": [
                    {"path": "ui/btn.py", "symbolId": "ui/btn.py#on_click", "label": "点击触发"},
                    {"path": "api/orders.py", "symbolId": "api/orders.py#submit", "label": "直发审批", "changeNote": "draft -> live"},
                ],
            }],
            risks=[{"path": "api/orders.py", "symbolId": "api/orders.py#submit", "severity": "warn", "note": "确认旧草稿调用方兼容"}],
            impact=ov1["impact"],
        )

        # Turn 2 overwrites the same file again!
        (proj / "api/orders.py").write_text("def submit():\n    return 'approved'\n\ndef keep():\n    return 2\n", encoding="utf-8")
        snap2 = engine.scan(["api/orders.py"])
        ov2 = build_graph(snap1, snap2)["overview"]
        t2 = ledger.record_turn(
            base_snapshot=snap1,
            head_snapshot=snap2,
            topic_id=t1["topicId"],
            title="补齐审批终态返回",
            kind="fix",
            impact=ov2["impact"],
        )

        # Historical Turn 1 symbol diff is STILL exact ('draft' -> 'live') even after Turn 2 overwrote the file!
        r_base1 = ledger.reconstruct_snapshot(engine, t1["baseRevision"], t1["baseFiles"])
        r_head1 = ledger.reconstruct_snapshot(engine, t1["headRevision"], t1["headFiles"])
        b_node = next(n for n in r_base1.nodes if n["id"] == "api/orders.py#submit")
        a_node = next(n for n in r_head1.nodes if n["id"] == "api/orders.py#submit")
        sdiff = ledger.symbol_diff_between_snapshots("api/orders.py", r_base1, r_head1, b_node, a_node)
        self.assertIn("-    return 'draft'", sdiff["text"])
        self.assertIn("+    return 'live'", sdiff["text"])
        self.assertNotIn("keep", sdiff["text"])

        # Timeline groups Turn 1 and Turn 2 under one topic batch.
        tl = ledger.timeline_summary(current_revision=snap2.revision)
        self.assertFalse(tl["hasUnrecorded"])
        self.assertEqual(1, len(tl["batches"]))
        self.assertEqual(2, tl["batches"][0]["turnCount"])
        self.assertEqual([t2["id"], t1["id"]], [row["id"] for row in tl["batches"][0]["turns"]])

    def test_ai_annotations_verify_targets_and_automatically_mark_stale_after_edit(self):
        proj, cache, engine, before, after = self._scan({
            "api/a.py": "from core.b import run\ndef entry():\n    return run()\n",
            "api/c.py": "def helper():\n    return 2\n",
            "core/b.py": '"""Core execution."""\ndef run():\n    return 1\n',
            "core/d.py": "def calc():\n    return 3\n",
            "store/s1.py": "def load():\n    return 4\n",
            "store/s2.py": "def save():\n    return 5\n",
            "store/s3.py": "def flush():\n    return 6\n",
            "store/s4.py": "def compact():\n    return 7\n",
            "store/s5.py": "def close():\n    return 8\n",
        })
        store = AnnotationStore(proj, cache)
        live_modules = module_paths_map(after)

        with self.assertRaisesRegex(ValueError, "unknown file"):
            store.apply(
                [{"targetType": "file", "target": "fake.py", "summary": "不存在"}],
                live_files=after.files, live_modules=live_modules,
            )
        with self.assertRaisesRegex(ValueError, "unknown module"):
            store.apply(
                [{"targetType": "module", "target": "ghost", "summary": "不存在"}],
                live_files=after.files, live_modules=live_modules,
            )

        res = store.apply(
            [
                {"targetType": "file", "target": "core/b.py", "summary": "核心任务调度入口", "detail": "被 api/a.py 直接调用"},
                {"targetType": "module", "target": "core", "summary": "核心业务执行层"},
                {"targetType": "symbol", "target": "core/b.py#run", "summary": "Execute core task pipeline"},
            ],
            live_files=after.files,
            live_modules=live_modules,
            live_symbols={n["id"]: after.files[n["path"]] for n in after.nodes if n["path"] in after.files},
        )
        self.assertEqual(3, res["updated"])
        self.assertEqual(1, res["symbolAnnotations"])

        fresh_graph = build_graph(before, after, annotations=store.load())
        fresh = fresh_graph["overview"]
        core_file = next(f for f in fresh["files"] if f["path"] == "core/b.py")
        core_mod = next(m for m in fresh["modules"] if m["id"] == "core")
        run_sym = next(s for s in fresh_graph["symbols"]["nodes"] if s["id"] == "core/b.py#run")
        self.assertEqual(("核心任务调度入口", "ai", False), (core_file["summary"], core_file["annotationSource"], core_file["stale"]))
        self.assertEqual("被 api/a.py 直接调用", core_file["detail"])
        self.assertEqual(("核心业务执行层", "ai", False), (core_mod["summary"], core_mod["annotationSource"], core_mod["stale"]))
        self.assertEqual(("Execute core task pipeline", "ai", False), (run_sym["summary"], run_sym["annotationSource"], run_sym["stale"]))

        # Edit core/b.py -> file, module, AND 1D symbol annotations automatically become stale!
        (proj / "core/b.py").write_text('"""Core execution."""\ndef run():\n    return 99\n', encoding="utf-8")
        edited = engine.scan(["core/b.py"])
        stale_graph = build_graph(after, edited, annotations=store.load())
        stale_view = stale_graph["overview"]
        stale_file = next(f for f in stale_view["files"] if f["path"] == "core/b.py")
        stale_mod = next(m for m in stale_view["modules"] if m["id"] == "core")
        stale_sym = next(s for s in stale_graph["symbols"]["nodes"] if s["id"] == "core/b.py#run")
        self.assertTrue(stale_file["stale"])
        self.assertTrue(stale_mod["stale"])
        self.assertTrue(stale_sym["stale"])

        # Clearing a file annotation falls back cleanly to real docstring!
        store.apply(
            [{"targetType": "file", "target": "core/b.py", "summary": None}],
            live_files=edited.files, live_modules=module_paths_map(edited),
        )
        fallback = build_graph(after, edited, annotations=store.load())["overview"]
        restored = next(f for f in fallback["files"] if f["path"] == "core/b.py")
        self.assertEqual(("Core execution.", "doc", False), (restored["summary"], restored["annotationSource"], restored["stale"]))

    def test_isolates_tests_dir_from_other_filters_script_vars_vendor_and_embedded_test_edges(self):
        files = {
            "desktop/app.py": "def render():\n    return 'ui'\n",
            "desktop/panel.py": "from desktop.app import render\ndef show():\n    return render()\n",
            "desktop/tools/test_bridge.py": "from loop.core import run\ndef test_run():\n    return run()\n",
            "desktop/vendor/lib.bundle.js": "var x = 1;\n",
            "loop/core.py": "MAX_RETRIES = 3\ndef run():\n    return MAX_RETRIES\n",
            "loop/helper.py": "def help_me():\n    return 1\n",
            "tests/test_recheck.py": (
                "from loop.core import run\n"
                "def mk():\n    return run()\n"
                "w = mk()\n"
                "w = mk()\n"
                "n = 1\n"
            ),
        }
        # Add 11 extra production top-level directories so total dirs > 12 (tests/ must NOT fall into other!)
        for idx in range(11):
            files[f"pkg_{idx:02d}/a.py"] = f"def f{idx}():\n    return {idx}\n"
            files[f"pkg_{idx:02d}/b.py"] = f"def g{idx}():\n    return {idx}\n"

        _, _, _, before, after = self._scan(files)
        self.assertNotIn("desktop/vendor/lib.bundle.js", after.files)

        graph = build_graph(before, after)
        ov = graph["overview"]
        mods = {m["id"]: m for m in ov["modules"]}
        self.assertIn("tests", mods)
        self.assertEqual("layer:tests", mods["tests"]["layerId"])
        # Embedded test file inside desktop/ must NOT fabricate a production desktop -> loop 4D arrow!
        self.assertFalse(any(r["from"] == "desktop" and r["to"] == "loop" for r in ov["relations"]))
        # 1D symbols for tests/test_recheck.py hide throwaway lowercase vars (w, n) while keeping mk()!
        recheck_syms = [s["name"] for s in graph["symbols"]["nodes"] if s["path"] == "tests/test_recheck.py"]
        self.assertEqual(["mk"], recheck_syms)
        # UPPER_CASE constants like MAX_RETRIES stay visible in 1D!
        core_syms = [s["name"] for s in graph["symbols"]["nodes"] if s["path"] == "loop/core.py"]
        self.assertIn("MAX_RETRIES", core_syms)
        self.assertIn("run", core_syms)

    def test_all_four_layers_relation_annotations_including_1d_symbols_and_staleness(self):
        proj, cache, engine, before, after = self._scan({
            "api/entry.py": "from core.runner import run\ndef handle():\n    return run()\n",
            "api/view.py": "def render():\n    return 'ok'\n",
            "api/auth.py": "def verify():\n    return True\n",
            "core/runner.py": (
                "from core.helper import format_out\n"
                "def check():\n    return True\n"
                "def run():\n    if check():\n        return format_out()\n    return ''\n"
            ),
            "core/helper.py": "def format_out():\n    return 'done'\n",
            "core/extra.py": "def noop():\n    return 0\n",
            "core/util.py": "def clean(v):\n    return v\n",
            "store/db.py": "def load():\n    return {}\n",
            "store/cache.py": "def save(v):\n    return v\n",
        })
        store = AnnotationStore(proj, cache)
        live_modules = module_paths_map(after)
        live_symbols = {n["id"]: after.files[n["path"]] for n in after.nodes if n["path"] in after.files}

        # Invalid 1D symbol relation endpoint must be rejected.
        with self.assertRaisesRegex(ValueError, "unknown endpoints"):
            store.apply(
                [{"targetType": "relation", "target": "core/runner.py#run->core/runner.py#missing", "summary": "bad"}],
                live_files=after.files,
                live_modules=live_modules,
                live_symbols=live_symbols,
            )

        res = store.apply(
            [
                {
                    "targetType": "submodule",
                    "target": "core",
                    "submodules": [
                        {"id": "core::flow", "name": "核心流程", "paths": ["core/runner.py", "core/extra.py"]},
                        {"id": "core::base", "name": "输出底座", "paths": ["core/helper.py", "core/util.py"], "isHub": True},
                    ],
                },
                {"targetType": "relation", "target": "api->core", "summary": "接口层靠核心层执行业务任务"},
                {"targetType": "relation", "target": "core::flow->core::base", "summary": "核心流程靠输出底座格式化返回"},
                {"targetType": "relation", "target": "core/runner.py->core/helper.py", "summary": "runner 靠 helper 组装标准输出"},
                {"targetType": "relation", "target": "core/runner.py#run->core/runner.py#check", "summary": "run 执行前靠 check 做前置守卫校验"},
                {"targetType": "relation", "target": "api/entry.py#handle->core/runner.py#run", "summary": "handle 靠 run 驱动核心任务主干"},
            ],
            live_files=after.files,
            live_modules=live_modules,
            live_symbols=live_symbols,
        )
        self.assertEqual(6, res["updated"])

        g = build_graph(before, after, annotations=store.load())
        rel4 = next(r for r in g["overview"]["relations"] if r["from"] == "api" and r["to"] == "core")
        rel3 = next(r for r in g["overview"]["submoduleRelations"] if r["from"] == "core::flow" and r["to"] == "core::base")
        rel2 = next(r for r in g["overview"]["fileEdges"] if r["from"] == "core/runner.py" and r["to"] == "core/helper.py")
        rel1_in = next(e for e in g["symbols"]["internalEdges"] if e["source"] == "core/runner.py#run" and e["target"] == "core/runner.py#check")
        rel1_ex = next(e for e in g["symbols"]["externalEdges"] if e["source"] == "api/entry.py#handle" and e["target"] == "core/runner.py#run")

        self.assertEqual(("接口层靠核心层执行业务任务", False), (rel4["label"], rel4["labelStale"]))
        self.assertEqual(("核心流程靠输出底座格式化返回", False), (rel3["label"], rel3["labelStale"]))
        self.assertEqual(("runner 靠 helper 组装标准输出", False), (rel2["label"], rel2["labelStale"]))
        self.assertEqual(("run 执行前靠 check 做前置守卫校验", False), (rel1_in["label"], rel1_in["labelStale"]))
        self.assertEqual(("handle 靠 run 驱动核心任务主干", False), (rel1_ex["label"], rel1_ex["labelStale"]))

        # Modifying core/runner.py marks 2D and 1D relations involving it stale!
        (proj / "core/runner.py").write_text(
            "from core.helper import format_out\n"
            "def check():\n    return True\n"
            "def run():\n    return format_out() if check() else 'empty'\n",
            encoding="utf-8",
        )
        after2 = engine.scan(["core/runner.py"])
        g2 = build_graph(after, after2, annotations=store.load())
        rel2_s = next(r for r in g2["overview"]["fileEdges"] if r["from"] == "core/runner.py" and r["to"] == "core/helper.py")
        rel1_in_s = next(e for e in g2["symbols"]["internalEdges"] if e["source"] == "core/runner.py#run" and e["target"] == "core/runner.py#check")
        rel1_ex_s = next(e for e in g2["symbols"]["externalEdges"] if e["source"] == "api/entry.py#handle" and e["target"] == "core/runner.py#run")
        self.assertTrue(rel2_s["labelStale"])
        self.assertTrue(rel1_in_s["labelStale"])
        self.assertTrue(rel1_ex_s["labelStale"])

    def test_build_annotation_plan_supports_full_repo_tests_core_symbols_and_resumability(self):
        proj, cache, engine, before, after = self._scan({
            "api/entry.py": "from core.runner import run\ndef handle():\n    return run()\n",
            "api/view.py": "def render():\n    return 'ok'\n",
            "api/auth.py": "def verify():\n    return True\n",
            "core/runner.py": (
                "def _private_util():\n    return 1\n"
                "def run():\n    return _private_util()\n"
            ),
            "core/helper.py": "def format_out():\n    return 'done'\n",
            "core/extra.py": "def noop():\n    return 0\n",
            "store/db.py": "def load():\n    return {}\n",
            "store/cache.py": "def save(v):\n    return v\n",
            "tests/test_runner.py": "from core.runner import run\ndef test_run():\n    assert run() == 1\n",
        })
        g = build_graph(before, after)
        # Default: include_tests=True, symbol_scope='core', only_missing=True
        plan_all = build_annotation_plan(g, include_tests=True, symbol_scope="core", only_missing=True)
        mod_ids = {m["target"] for m in plan_all["functional"]["modules"]["items"]}
        self.assertIn("tests", mod_ids)
        self.assertIn("core", mod_ids)
        sym_ids_core = {s["target"] for s in plan_all["function"]["symbols"]["items"]}
        self.assertIn("core/runner.py#run", sym_ids_core)
        self.assertIn("tests/test_runner.py#test_run", sym_ids_core)
        # Private unreferenced helper is skipped in 'core' mode, but included in 'all' mode!
        self.assertNotIn("core/runner.py#_private_util", sym_ids_core)
        plan_full_syms = build_annotation_plan(g, layer="function", symbol_scope="all", only_missing=True)
        sym_ids_all = {s["target"] for s in plan_full_syms["function"]["symbols"]["items"]}
        self.assertIn("core/runner.py#_private_util", sym_ids_all)

        # Excluding tests removes the tests module from the plan.
        plan_prod = build_annotation_plan(g, include_tests=False)
        self.assertNotIn("tests", {m["target"] for m in plan_prod["functional"]["modules"]["items"]})

        # Resumability: annotate core module, file, symbol & relation -> disappears from only_missing=True!
        store = AnnotationStore(proj, cache)
        live_symbols = {n["id"]: after.files[n["path"]] for n in after.nodes if n["path"] in after.files}
        store.apply(
            [
                {"targetType": "module", "target": "core", "summary": "核心执行板块", "capabilities": ["任务调度"]},
                {"targetType": "file", "target": "core/runner.py", "summary": "核心任务执行入口"},
                {"targetType": "symbol", "target": "core/runner.py#run", "summary": "运行主流程"},
                {"targetType": "relation", "target": "api/entry.py#handle->core/runner.py#run", "summary": "入口靠 run 执行主干"},
            ],
            live_files=after.files,
            live_modules=module_paths_map(after),
            live_symbols=live_symbols,
        )
        g_ann = build_graph(before, after, annotations=store.load())
        plan_resumed = build_annotation_plan(g_ann, module_id="core", include_tests=True, symbol_scope="core", only_missing=True)
        self.assertEqual(0, plan_resumed["progress"]["functionalModules"]["remaining"])
        self.assertNotIn("core/runner.py", {f["target"] for f in plan_resumed["code"]["files"]["items"]})
        self.assertNotIn("core/runner.py#run", {s["target"] for s in plan_resumed["function"]["symbols"]["items"]})
        self.assertNotIn("api/entry.py#handle->core/runner.py#run", {r["target"] for r in plan_resumed["function"]["relations"]["items"]})

        # Pagination works cleanly on small limits.
        page1 = build_annotation_plan(g_ann, layer="code", only_missing=True, offset=0, limit=2)
        self.assertEqual(2, len(page1["code"]["files"]["items"]))
        self.assertTrue(page1["code"]["files"]["hasMore"])
        self.assertEqual(2, page1["code"]["files"]["nextOffset"])

    def test_layered_staleness_markdown_cleanup_flow_titles_and_clean_submodule_slugs(self):
        proj, cache, engine, before, after = self._scan({
            "api/a.py": '"""对外 **接入层**，提供 `entry` 和 [文档](https://example.com)。"""\nfrom core.b import run\ndef entry():\n    return run()\n',
            "api/c.py": "def helper():\n    return 2\n",
            "core/b.py": (
                '"""核心 **执行器** 模块。"""\n'
                'def run():\n    """Validate target **existence** and `save`."""\n    return 1\n'
                'def keep():\n    """Keep **untouched** sibling."""\n    return 2\n'
            ),
            "core/d.py": "def calc():\n    return 3\n",
            "store/s1.py": "def load():\n    return 4\n",
            "store/s2.py": "def save():\n    return 5\n",
            "store/s3.py": "def flush():\n    return 6\n",
            "store/s4.py": "def compact():\n    return 7\n",
            "store/s5.py": "def close():\n    return 8\n",
        })
        store = AnnotationStore(proj, cache)
        live_modules = module_paths_map(after)
        struct_index = StructuralIndex(after)
        live_symbols = symbol_fingerprints_map(after)
        store.apply(
            [
                {"targetType": "module", "target": "core", "summary": "核心执行板块", "capabilities": ["任务执行"]},
                {"targetType": "relation", "target": "api->core", "summary": "接口层靠核心层执行任务"},
                {"targetType": "file", "target": "core/b.py", "summary": "任务执行入口文件"},
                {"targetType": "symbol", "target": "core/b.py#run", "summary": "运行主任务"},
                {"targetType": "symbol", "target": "core/b.py#keep", "summary": "保留辅助函数"},
                {"targetType": "relation", "target": "api/a.py#entry->core/b.py#run", "summary": "entry 靠 run 执行核心逻辑"},
            ],
            live_files=after.files,
            live_modules=live_modules,
            live_symbols=live_symbols,
            structural_fp_fn=struct_index.fingerprint,
        )

        # Markdown stripping on docstrings across 2D & 1D.
        g0 = build_graph(before, after, annotations=store.load())
        api_file = next(f for f in g0["overview"]["files"] if f["path"] == "api/a.py")
        self.assertEqual("对外 接入层，提供 entry 和 文档。", api_file["summary"])
        run_sym0 = next(s for s in g0["symbols"]["nodes"] if s["id"] == "core/b.py#run")
        self.assertEqual("Validate target existence and save.", run_sym0["doc"])

        # 1. Internal body-only edit inside core/b.py#run:
        #    - 2D file + edited 1D symbol + 1D relation touching run -> STALE
        #    - 4D module + 4D relation + untouched sibling 1D symbol keep -> STAY FRESH!
        (proj / "core/b.py").write_text(
            '"""核心 **执行器** 模块。"""\n'
            'def run():\n    """Validate target **existence** and `save`."""\n    return 99\n'
            'def keep():\n    """Keep **untouched** sibling."""\n    return 2\n',
            encoding="utf-8",
        )
        edited_body = engine.scan(["core/b.py"])
        g1 = build_graph(after, edited_body, annotations=store.load())
        core_mod1 = next(m for m in g1["overview"]["modules"] if m["id"] == "core")
        rel4_1 = next(r for r in g1["overview"]["relations"] if r["from"] == "api" and r["to"] == "core")
        core_file1 = next(f for f in g1["overview"]["files"] if f["path"] == "core/b.py")
        run_sym1 = next(s for s in g1["symbols"]["nodes"] if s["id"] == "core/b.py#run")
        keep_sym1 = next(s for s in g1["symbols"]["nodes"] if s["id"] == "core/b.py#keep")
        rel1_1 = next(e for e in g1["symbols"]["externalEdges"] if e["source"] == "api/a.py#entry" and e["target"] == "core/b.py#run")

        self.assertFalse(core_mod1["stale"])
        self.assertFalse(rel4_1["labelStale"])
        self.assertFalse(keep_sym1["stale"])
        self.assertTrue(core_file1["stale"])
        self.assertTrue(run_sym1["stale"])
        self.assertTrue(rel1_1["labelStale"])

        # Static flow step title must be the function name ('run'), NOT its docstring; cleaned docstring moves to summary!
        flow_steps = [st for fl in g1["overview"]["changeFlows"] for st in fl["steps"]]
        run_step = next(st for st in flow_steps if st.get("symbolId") == "core/b.py#run")
        self.assertEqual("run", run_step["label"])
        self.assertEqual("Validate target existence and save.", run_step["summary"])

        # 2. Structural change (exported signature change) -> 4D module & 4D relation DO become stale!
        (proj / "core/b.py").write_text(
            '"""核心 **执行器** 模块。"""\n'
            'def run(strict: bool = False):\n    """Validate target **existence** and `save`."""\n    return 99 if strict else 1\n'
            'def keep():\n    """Keep **untouched** sibling."""\n    return 2\n',
            encoding="utf-8",
        )
        edited_sig = engine.scan(["core/b.py"])
        g2 = build_graph(edited_body, edited_sig, annotations=store.load())
        core_mod2 = next(m for m in g2["overview"]["modules"] if m["id"] == "core")
        rel4_2 = next(r for r in g2["overview"]["relations"] if r["from"] == "api" and r["to"] == "core")
        self.assertTrue(core_mod2["stale"])
        self.assertTrue(rel4_2["labelStale"])

        # 3. Clean submodule slugs: never produce '/' or empty IDs for Chinese buckets!
        self.assertEqual("misc", _slug("其他/独立文件"))
        self.assertEqual("misc", _slug("独立模块"))
        self.assertEqual("hub", _slug("共享底座"))
        self.assertEqual("tests", _slug("测试与校验"))
        self.assertNotIn("/", _slug("verify / report"))

    def test_chinese_auto_summary_and_cross_process_annotation_disk_sync(self):
        from atlas_mcp.session import AtlasSessions

        proj, cache, engine, before, after = self._scan({
            "ui/view.py": "from core.worker import run\ndef render():\n    return run()\n",
            "ui/panel.py": "def show():\n    return 1\n",
            "core/worker.py": "def run():\n    open('x.txt', 'w').write('ok')\n    return 1\n",
            "core/helper.py": "def calc():\n    return 2\n",
            "store/a.py": "def load():\n    return 3\n",
            "store/b.py": "def save():\n    return 4\n",
            "store/c.py": "def flush():\n    return 5\n",
            "store/d.py": "def close():\n    return 6\n",
        })
        g0 = build_graph(before, after)
        mods = {m["id"]: m for m in g0["overview"]["modules"]}
        self.assertIn("依赖 core", mods["ui"]["autoSummary"])
        self.assertIn("被 ui 调用", mods["core"]["autoSummary"])
        self.assertNotIn("->", mods["ui"]["autoSummary"])
        self.assertNotIn("<-", mods["core"]["autoSummary"])

        # Cross-process disk sync: another AnnotationStore writes annotations.json on disk,
        # and AtlasSessions.read_graph detects the changed disk signature, bumps revision, and updates annotationCount!
        sessions = AtlasSessions(lambda root: AtlasEngine(root, cache, engine.limits), project=proj)
        self.addCleanup(sessions.close)
        opened = sessions.open({})
        run_id = opened["runId"]
        first_meta = sessions.read_graph(run_id)
        self.assertEqual(0, first_meta["annotationCount"])

        # Simulate a separate background Agent process writing to the same cache_root/annotations.json
        ext_store = AnnotationStore(proj, cache)
        ext_store.apply(
            [{"targetType": "module", "target": "core", "name": "核心执行器", "summary": "负责落盘写入与任务执行"}],
            live_files=after.files,
            live_modules=module_paths_map(after),
            structural_fp_fn=StructuralIndex(after).fingerprint,
        )
        second_meta = sessions.read_graph(run_id)
        self.assertNotEqual(first_meta["revision"], second_meta["revision"])
        self.assertEqual(1, second_meta["annotationCount"])

    def test_drift_tolerant_modules_and_boundary_scoped_relations_survive_minor_edits(self):
        # 构造一个含 6 个文件的业务模块 ui 和 6 个文件的核心模块 core，验证小步迭代不会误伤已有 4D 白话。
        files = {
            "ui/entry.py": "from core.engine import run\ndef main():\n    return run()\n",
            "ui/a.py": "def fa(): return 1\n",
            "ui/b.py": "def fb(): return 2\n",
            "ui/c.py": "def fc(): return 3\n",
            "ui/d.py": "def fd(): return 4\n",
            "ui/e.py": "def fe(): return 5\n",
            "core/engine.py": "def run(): return 10\n",
            "core/c1.py": "def g1(): return 1\n",
            "core/c2.py": "def g2(): return 2\n",
            "core/c3.py": "def g3(): return 3\n",
            "core/c4.py": "def g4(): return 4\n",
            "core/c5.py": "def g5(): return 5\n",
        }
        proj, cache, engine, before, after = self._scan(files)
        store = AnnotationStore(proj, cache)
        struct_index = StructuralIndex(after)
        store.apply(
            [
                {"targetType": "module", "target": "ui", "summary": "前端界面层", "capabilities": ["交互渲染"]},
                {"targetType": "module", "target": "core", "summary": "核心执行层", "capabilities": ["调度引擎"]},
                {"targetType": "relation", "target": "ui->core", "summary": "前端层靠核心层执行主引擎"},
            ],
            live_files=after.files,
            live_modules=module_paths_map(after),
            structural_fp_fn=struct_index.fingerprint,
        )
        # 在 ui 新增 1 个不涉及 core 的独立辅助文件（1/7 < 20% 漂移阈值）：
        # ui 的 4D 模块白话和 ui->core 的 4D 关系白话均应继续保持新鲜（stale=False）！
        (proj / "ui/f_extra.py").write_text("def ff(): return 6\n", encoding="utf-8")
        after2 = engine.scan(["ui/f_extra.py"])
        g2 = build_graph(after, after2, annotations=store.load())
        ui_mod = next(m for m in g2["overview"]["modules"] if m["id"] == "ui")
        rel_ui_core = next(r for r in g2["overview"]["relations"] if r["from"] == "ui" and r["to"] == "core")
        self.assertFalse(ui_mod["stale"])
        self.assertFalse(rel_ui_core["labelStale"])

        # 但一旦真正修改跨边界目标函数 core/engine.py#run 的签名，ui->core 关系立即精准标成待更新。
        (proj / "core/engine.py").write_text("def run(mode: str = 'fast'): return 10\n", encoding="utf-8")
        after3 = engine.scan(["core/engine.py"])
        g3 = build_graph(after2, after3, annotations=store.load())
        rel_ui_core_3 = next(r for r in g3["overview"]["relations"] if r["from"] == "ui" and r["to"] == "core")
        self.assertTrue(rel_ui_core_3["labelStale"])

    def test_relation_marks_stale_on_same_file_target_switch_and_legacy_target_signature_change(self):
        """A3 回归：同目标文件改调 run->safe_run 或旧格式关系的目标签名变更，必须立刻标过期；改模块内无关文件保持最新。"""
        files = {
            "ui/entry.py": "from core.engine import run, safe_run\ndef main():\n    return run()\n",
            "ui/a.py": "def fa(): return 1\n",
            "ui/b.py": "def fb(): return 2\n",
            "ui/c.py": "def fc(): return 3\n",
            "ui/d.py": "def fd(): return 4\n",
            "ui/e.py": "def fe(): return 5\n",
            "core/engine.py": "def run(): return 10\ndef safe_run(): return 20\n",
            "core/c1.py": "def g1(): return 1\n",
            "core/c2.py": "def g2(): return 2\n",
            "core/c3.py": "def g3(): return 3\n",
            "core/c4.py": "def g4(): return 4\n",
            "core/c5.py": "def g5(): return 5\n",
        }
        proj, cache, engine, before, after = self._scan(files)
        store = AnnotationStore(proj, cache)
        struct_index = StructuralIndex(after)
        store.apply(
            [
                {"targetType": "module", "target": "ui", "summary": "前端模块", "capabilities": ["界面"]},
                {"targetType": "module", "target": "core", "summary": "核心模块", "capabilities": ["执行"]},
                {"targetType": "relation", "target": "ui->core", "summary": "前端调 core 的 run"},
            ],
            live_files=after.files,
            live_modules=module_paths_map(after),
            structural_fp_fn=struct_index.fingerprint,
        )
        # 1. 只修改模块内无关文件 ui/a.py -> 关系白话继续保持最新。
        (proj / "ui/a.py").write_text("def fa(): return 99\n", encoding="utf-8")
        after_unrelated = engine.scan(["ui/a.py"])
        g_unrelated = build_graph(after, after_unrelated, annotations=store.load())
        rel_unrelated = next(r for r in g_unrelated["overview"]["relations"] if r["from"] == "ui" and r["to"] == "core")
        self.assertFalse(rel_unrelated["labelStale"])

        # 2. 目标文件未变（仍是 core/engine.py），但调用符号从 run 换成 safe_run -> 关系白话必须标过期！
        (proj / "ui/entry.py").write_text("from core.engine import run, safe_run\ndef main():\n    return safe_run()\n", encoding="utf-8")
        after_switch = engine.scan(["ui/entry.py"])
        g_switch = build_graph(after_unrelated, after_switch, annotations=store.load())
        rel_switch = next(r for r in g_switch["overview"]["relations"] if r["from"] == "ui" and r["to"] == "core")
        self.assertTrue(rel_switch["labelStale"])

        # 3. 旧格式（非 rel: 指纹）的关系记录，即使两端模块整体漂移仍在容忍阈值内，一旦目标签名变化也必须标过期！
        legacy_store = AnnotationStore(proj, cache)
        legacy_store.apply(
            [
                {"targetType": "module", "target": "ui", "summary": "前端模块", "capabilities": ["界面"]},
                {"targetType": "module", "target": "core", "summary": "核心模块", "capabilities": ["执行"]},
                {"targetType": "relation", "target": "ui->core", "summary": "旧版关系白话"},
            ],
            live_files=after_switch.files,
            live_modules=module_paths_map(after_switch),
            structural_fp_fn=None,  # 写入非 rel: 旧格式关系指纹
        )
        (proj / "core/engine.py").write_text("def run(): return 10\ndef safe_run(timeout: int = 5): return 20\n", encoding="utf-8")
        after_sig = engine.scan(["core/engine.py"])
        g_sig = build_graph(after_switch, after_sig, annotations=legacy_store.load())
        rel_sig = next(r for r in g_sig["overview"]["relations"] if r["from"] == "ui" and r["to"] == "core")
        self.assertTrue(rel_sig["labelStale"])

    def test_genuine_9bb5d976_legacy_structural_relation_staleness(self):
        """A3 二次复核回归：用真实 9bb5d976 StructuralIndex 写入旧关系白话，同文件换调 run->safe_run 与内部函数 _hidden 改签名均须标过期，改无关文件继续沿用。"""
        import os, shutil, subprocess, types

        executable = os.environ.get("HARNESS_GIT") or shutil.which("git")
        if not executable:
            self.skipTest("Git binary unavailable")
        repo_root = Path(__file__).resolve().parents[1]
        show = subprocess.run(
            [executable, "-C", str(repo_root), "show", "9bb5d976:atlas-core/atlas_core/annotations.py"],
            capture_output=True, text=True, encoding="utf-8",
        )
        if show.returncode != 0:
            self.skipTest("9bb5d976 commit unavailable in current git checkout")
        old_mod = types.ModuleType("atlas_core._legacy_9bb5d976_a3")
        old_mod.__package__ = "atlas_core"
        exec(compile(show.stdout, "9bb5d976:atlas_core/annotations.py", "exec"), old_mod.__dict__)
        LegacyStore = old_mod.AnnotationStore
        LegacyStruct = old_mod.StructuralIndex

        files = {
            "ui/entry.py": (
                "from core.engine import run, safe_run, _hidden\n"
                "def main():\n"
                "    _hidden()\n"
                "    return run()\n"
            ),
            "ui/a.py": "def fa(): return 1\n",
            "ui/b.py": "def fb(): return 2\n",
            "ui/c.py": "def fc(): return 3\n",
            "ui/d.py": "def fd(): return 4\n",
            "ui/e.py": "def fe(): return 5\n",
            "core/engine.py": (
                "def _hidden(): return 0\n"
                "def run(): return 10\n"
                "def safe_run(): return 20\n"
            ),
            "core/c1.py": "def g1(): return 1\n",
            "core/c2.py": "def g2(): return 2\n",
            "core/c3.py": "def g3(): return 3\n",
            "core/c4.py": "def g4(): return 4\n",
            "core/c5.py": "def g5(): return 5\n",
        }
        proj, cache, engine, _, base_snap = self._scan(files)
        # 用真实 9bb5d976 入口以结构指纹写入关系白话。
        LegacyStore(proj, cache).apply(
            [
                {"targetType": "module", "target": "ui", "summary": "前端模块", "capabilities": ["界面"]},
                {"targetType": "module", "target": "core", "summary": "核心模块", "capabilities": ["执行"]},
                {"targetType": "relation", "target": "ui->core", "summary": "旧版关系：调 run 与 _hidden"},
            ],
            live_files=base_snap.files,
            live_modules=module_paths_map(base_snap),
            structural_fp_fn=LegacyStruct(base_snap).fingerprint,
        )
        notes = AnnotationStore(proj, cache).load()
        self.assertFalse(notes["relations"]["ui->core"]["fingerprint"].startswith("rel:"))

        # 对照 3：仅改同模块无关文件 ui/a.py -> 旧关系白话继续沿用（labelStale=False）。
        (proj / "ui/a.py").write_text("def fa(): return 999\n", encoding="utf-8")
        snap_unrelated = engine.scan(["ui/a.py"])
        rel_unrelated = next(
            r for r in build_graph(base_snap, snap_unrelated, annotations=notes)["overview"]["relations"]
            if r["from"] == "ui" and r["to"] == "core"
        )
        self.assertFalse(rel_unrelated["labelStale"])

        # 案例 1：保留两个 import，将 run() 换为 safe_run() -> 旧关系白话必须标过期（labelStale=True）。
        (proj / "ui/entry.py").write_text(
            "from core.engine import run, safe_run, _hidden\n"
            "def main():\n"
            "    _hidden()\n"
            "    return safe_run()\n",
            encoding="utf-8",
        )
        snap_switch = engine.scan(["ui/entry.py"])
        rel_switch = next(
            r for r in build_graph(base_snap, snap_switch, annotations=notes)["overview"]["relations"]
            if r["from"] == "ui" and r["to"] == "core"
        )
        self.assertTrue(rel_switch["labelStale"])

        # 案例 2：还原 ui/entry.py，改为修改实际被跨模块调用的内部函数 _hidden 签名 -> 旧关系白话必须标过期（labelStale=True）。
        (proj / "ui/entry.py").write_text(files["ui/entry.py"], encoding="utf-8")
        (proj / "core/engine.py").write_text(
            "def _hidden(extra=None): return 0\n"
            "def run(): return 10\n"
            "def safe_run(): return 20\n",
            encoding="utf-8",
        )
        snap_hidden = engine.scan(["ui/entry.py", "core/engine.py"])
        rel_hidden = next(
            r for r in build_graph(base_snap, snap_hidden, annotations=notes)["overview"]["relations"]
            if r["from"] == "ui" and r["to"] == "core"
        )
        self.assertTrue(rel_hidden["labelStale"])


if __name__ == "__main__":
    unittest.main()
