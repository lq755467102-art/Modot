"""Tests for neutral-layer topology clustering, causal logic flows, and zero-hallucination AI overlays."""

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "atlas-core"))

from atlas_core import ContractError, validate_atlas
from atlas_core.behavior import BehaviorLedger, project_behavior
from atlas_core.engine import AtlasEngine, ScanLimits
from atlas_core.topology import validate_architecture_input, validate_flow_input


def _write_files(root: Path, mapping: dict[str, str]):
    for rel, text in mapping.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class AtlasTopologyTests(unittest.TestCase):
    def _scan_project(self, files: dict[str, str]):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        proj = Path(tmp.name) / "proj"
        cache = Path(tmp.name) / "cache"
        proj.mkdir()
        _write_files(proj, files)
        engine = AtlasEngine(proj, cache, ScanLimits(max_file_bytes=262144, max_files=200))
        before = engine.snapshot_sources({})
        after = engine.scan()
        return proj, cache, engine, before, after

    def test_tiny_repo_auto_flattens_with_zero_forced_layers_and_traces_logic_flow(self):
        _, _, _, before, after = self._scan_project({
            "main.py": "from game_loop import tick\ndef main():\n    return tick()\n",
            "controller.py": "def read_key():\n    return 'right'\n",
            "snake_state.py": "def step(direction):\n    return direction\n",
            "renderer.py": "def draw(state):\n    return state\n",
            "game_loop.py": (
                "from controller import read_key\n"
                "from snake_state import step\n"
                "from renderer import draw\n"
                "def tick():\n"
                "    d = read_key()\n"
                "    s = step(d)\n"
                "    return draw(s)\n"
            ),
        })
        report = project_behavior(before, after, "tiny-run", {"bindings": [], "steps": [], "deliverables": []})
        validate_atlas(report)
        arch = report["architecture"]
        self.assertEqual(arch["mode"], "flat")
        self.assertEqual(arch["layers"], [])
        self.assertEqual(len(arch["fileSummaries"]), 5)
        self.assertGreaterEqual(len(arch["flows"]), 1)
        self.assertGreaterEqual(len(arch["flows"][0]["steps"]), 2)

    def test_pure_backend_omits_ui_and_test_layers(self):
        files = {}
        for i in range(4):
            files[f"api/route_{i}.py"] = f"from domain.order_{i} import handle_{i}\ndef endpoint_{i}():\n    return handle_{i}()\n"
            files[f"domain/order_{i}.py"] = f"from store.repo_{i} import save_{i}\ndef handle_{i}():\n    return save_{i}()\n"
            files[f"store/repo_{i}.py"] = f"def save_{i}():\n    return {i}\n"
        _, _, _, before, after = self._scan_project(files)
        report = project_behavior(before, after, "backend-run", {"bindings": [], "steps": [], "deliverables": []})
        validate_atlas(report)
        arch = report["architecture"]
        self.assertEqual(arch["mode"], "layered")
        layer_titles = [layer["title"] for layer in arch["layers"]]
        self.assertNotIn("交互与接入层", layer_titles)
        self.assertNotIn("验证与工具支撑", layer_titles)
        self.assertTrue(any(layer["emphasis"] == "primary" for layer in arch["layers"]))
        self.assertGreaterEqual(len(arch["relations"]), 2)

    def test_mega_flat_folder_splits_into_multiple_cohesive_domains(self):
        files = {}
        for prefix in ("session", "provider", "memory", "atlas"):
            for i in range(7):
                nxt = (i + 1) % 7
                files[f"loop/{prefix}_{i}.py"] = (
                    f"from loop.{prefix}_{nxt} import fn_{prefix}_{nxt}\n"
                    f"def fn_{prefix}_{i}():\n"
                    f"    return fn_{prefix}_{nxt}()\n"
                )
        _, _, _, before, after = self._scan_project(files)
        report = project_behavior(before, after, "flat-dir-run", {"bindings": [], "steps": [], "deliverables": []})
        validate_atlas(report)
        arch = report["architecture"]
        self.assertEqual(arch["mode"], "layered")
        self.assertGreaterEqual(len(arch["domains"]), 3)
        self.assertEqual(sum(d["fileCount"] for d in arch["domains"]), 28)

    def test_ai_architecture_and_flow_host_verification_stale_and_drift(self):
        proj, cache, engine, before, after = self._scan_project({
            "data/loader.py": "def next_batch():\n    return [1, 2]\n",
            "train/trainer.py": (
                "from data.loader import next_batch\n"
                "from eval.evaluator import score\n"
                "def run_epoch():\n"
                "    return score(next_batch())\n"
            ),
            "eval/evaluator.py": "def score(batch):\n    return len(batch)\n",
        })
        # 1. Reject fabricated file path
        with self.assertRaisesRegex(ValueError, "unknown path"):
            validate_architecture_input({
                "mode": "layered",
                "layers": [{"id": "l1", "title": "层1", "emphasis": "primary", "rank": 0}],
                "domains": [{"id": "d1", "layerId": "l1", "name": "伪造", "role": "x", "paths": ["fake.py"]}],
            }, after)

        # 2. Reject fabricated relation with zero backing static edges
        with self.assertRaisesRegex(ValueError, "no backing static code edge"):
            validate_architecture_input({
                "mode": "layered",
                "layers": [
                    {"id": "l-data", "title": "数据摄取", "emphasis": "standard", "rank": 0},
                    {"id": "l-eval", "title": "离线评测", "emphasis": "peripheral", "rank": 1},
                ],
                "domains": [
                    {"id": "d-data", "layerId": "l-data", "name": "数据", "role": "加载", "paths": ["data/loader.py"]},
                    {"id": "d-eval", "layerId": "l-eval", "name": "评测", "role": "打分", "paths": ["eval/evaluator.py"]},
                ],
                "relations": [{"from": "d-eval", "to": "d-data", "label": "伪造连线", "preset": "drives"}],
            }, after)

        # 3. Reject fabricated flow symbol
        with self.assertRaisesRegex(ValueError, "does not exist"):
            validate_flow_input({
                "id": "f1", "name": "bad", "trigger": "t",
                "steps": [{
                    "title": "s", "path": "data/loader.py", "symbolId": "data/loader.py#nonexistent",
                    "input": "i", "action": "a", "output": "o", "branches": [],
                }],
            }, after)

        # 4. Record valid neutral 3-layer ML architecture + causal flow through BehaviorLedger
        ledger = BehaviorLedger(proj, cache, "ml-run")
        ledger.record_architecture({
            "mode": "layered",
            "summary": "AI 自主划定 3 层训练管线",
            "layers": [
                {"id": "l-data", "title": "数据摄取", "emphasis": "standard", "rank": 0},
                {"id": "l-train", "title": "训练核心", "emphasis": "primary", "rank": 1},
                {"id": "l-eval", "title": "离线评测", "emphasis": "peripheral", "rank": 2},
            ],
            "domains": [
                {"id": "d-data", "layerId": "l-data", "name": "数据集", "role": "清洗样本", "paths": ["data/loader.py"]},
                {"id": "d-train", "layerId": "l-train", "name": "训练循环", "role": "迭代更新", "paths": ["train/trainer.py"]},
                {"id": "d-eval", "layerId": "l-eval", "name": "评测导出", "role": "验证早停", "paths": ["eval/evaluator.py"]},
            ],
            "relations": [
                {"from": "d-train", "to": "d-data", "label": "读取批次", "preset": "feeds"},
                {"from": "d-train", "to": "d-eval", "label": "触发评测", "preset": "verifies"},
            ],
            "fileRoles": [{"path": "train/trainer.py", "role": "训练主循环入口"}],
        }, after)
        ledger.record_flow({
            "id": "ml-epoch",
            "name": "单轮训练与早停",
            "trigger": "启动训练",
            "steps": [
                {
                    "title": "读取批次并评测",
                    "domainId": "d-train",
                    "path": "train/trainer.py",
                    "symbolId": "train/trainer.py#run_epoch",
                    "input": "训练配置",
                    "action": "拉取样本并送入评测",
                    "output": "本轮得分",
                    "branches": [{"cond": "连续无提升", "outcome": "触发早停", "tone": "warning"}],
                },
            ],
        }, after)
        projected = ledger.project(before, after)
        arch = projected["architecture"]
        self.assertEqual(arch["provenance"], "ai_report")
        self.assertFalse(arch["stale"])
        self.assertEqual([l["title"] for l in arch["layers"]], ["数据摄取", "训练核心", "离线评测"])
        self.assertEqual(arch["flows"][0]["id"], "ml-epoch")
        self.assertFalse(arch["flows"][0]["stale"])

        # 5. Modify source + add new file with unexpected cross-layer edge -> stale lock + auto-attach + drift alert!
        _write_files(proj, {
            "eval/evaluator.py": "from data.loader import next_batch\ndef score(batch):\n    return len(batch) + len(next_batch())\n",
            "train/metrics.py": "from train.trainer import run_epoch\ndef report():\n    return run_epoch()\n",
        })
        after_edit = engine.scan()
        updated = ledger.project(after, after_edit)
        arch2 = updated["architecture"]
        self.assertTrue(arch2["stale"])
        self.assertIn("train/metrics.py", {f["path"] for f in arch2["fileSummaries"]})
        self.assertTrue(any(rel.get("drift") for rel in arch2["relations"]))
        self.assertGreaterEqual(len(arch2.get("driftAlerts", [])), 1)

    def test_flow_projects_only_source_backed_transitions_even_for_legacy_records(self):
        _, _, _, before, after = self._scan_project({
            "entry/main.py": "from worker.task import run\ndef start():\n    return run()\n",
            "worker/task.py": "def run():\n    return 42\n",
            "unused/other.py": "def isolated():\n    return None\n",
        })
        source = dict(title="Start", path="entry/main.py", symbolId="entry/main.py#start",
                      input="Request", action="Call", output="Value", domainId="invented-source")
        dest = dict(source, title="Run", path="worker/task.py", symbolId="worker/task.py#run",
                    domainId="invented-destination", edgeFrom="invented-source", edgeLabel="AI label")
        disconnected = dict(dest, path="unused/other.py", symbolId="unused/other.py#isolated")
        flow = dict(id="two-steps", name="Run a request", trigger="Start", steps=[source, disconnected])
        with self.assertRaisesRegex(ValueError, "no backing static code edge"):
            validate_flow_input(flow, after)
        with self.assertRaisesRegex(ValueError, "no backing static code edge"):
            reverse_start = {key: value for key, value in dest.items() if key not in {"edgeFrom", "edgeLabel"}}
            validate_flow_input(dict(flow, steps=[reverse_start, source | {"edgeFrom": "invented-destination"}]), after)

        plane = dict(bindings=[], steps=[], deliverables=[])
        old_view = project_behavior(before, after, "r", plane, ai_overlay={"flows": [flow]})
        legacy = old_view["architecture"]["flows"][0]
        self.assertEqual(legacy["id"], flow["id"])
        self.assertNotIn("edgeFrom", legacy["steps"][1])
        self.assertNotEqual(legacy["steps"][1]["domainId"], "invented-destination")

        normalized, fingerprints = validate_flow_input(dict(flow, steps=[source, dest]), after)
        actual_view = project_behavior(before, after, "r", plane, ai_overlay={
            "flows": [dict(flow=normalized, fingerprints=fingerprints)],
        })
        first, second = actual_view["architecture"]["flows"][0]["steps"]
        self.assertEqual(second["edgeFrom"], first["domainId"])
        self.assertEqual(second["edgeLabel"], "静态依赖")
        self.assertNotEqual(second["domainId"], "invented-destination")

    def test_legacy_ledger_records_architecture_and_flow(self):
        proj, cache, _, before, after = self._scan_project({
            "app.py": "from helper import work\ndef main():\n    return work()\n",
            "helper.py": "def work():\n    return 42\n",
        })
        ledger = BehaviorLedger(proj, cache, "r1")
        ledger.record_architecture({
            "mode": "flat",
            "layers": [],
            "domains": [{"id": "core", "layerId": "layer:flat", "name": "核心", "role": "全部", "paths": ["app.py", "helper.py"]}],
        }, after)
        self.assertEqual(ledger.project(before, after)["architecture"]["provenance"], "ai_report")
        ledger.record_flow({
            "id": "f-main", "name": "启动主流程", "trigger": "执行 main()",
            "steps": [{"title": "调用 work", "path": "app.py", "symbolId": "app.py#main", "input": "无", "action": "调用 helper", "output": "42", "branches": []}],
        }, after)
        self.assertEqual(ledger.project(before, after)["architecture"]["flows"][0]["id"], "f-main")

    def test_refine_domain_split_demote_restore_and_zero_hallucination(self):
        files = {
            "api/routes.py": "from core.orders import create\nfrom core.billing import charge\ndef handle():\n    return create(), charge()\n",
            "api/health.py": "def ok():\n    return True\n",
            "api/auth.py": "def check():\n    return True\n",
            "core/orders.py": "from db.repo import save\ndef create():\n    return save('order')\n",
            "core/inventory.py": "from db.repo import save\ndef reserve():\n    return save('inv')\n",
            "core/billing.py": "from db.repo import save\ndef charge():\n    return save('bill')\n",
            "core/ledger.py": "from core.billing import charge\ndef audit():\n    return charge()\n",
            "db/repo.py": "def save(x):\n    return x\n",
            "db/pool.py": "def conn():\n    return 1\n",
            "db/cache.py": "def get(k):\n    return k\n",
        }
        proj, cache, _, before, after = self._scan_project(files)
        ledger = BehaviorLedger(proj, cache, "r-refine")

        def refine(**refinement):
            ledger.refine_domain(refinement, after)
            return ledger.project(before, after)["architecture"]

        orig_domains = {d["id"] for d in ledger.project(before, after)["architecture"]["domains"]}
        self.assertIn("domain:core", orig_domains)
        self.assertIn("domain:db", orig_domains)

        with self.assertRaises(ContractError):
            refine(action="split", domainId="domain:core", groups=[
                {"id": "core:orders", "name": "订单", "paths": ["core/orders.py"]},
                {"id": "core:fake", "name": "幻觉", "paths": ["core/does_not_exist.py"]},
            ])

        arch_split = refine(action="split", domainId="domain:core", groups=[
            {"id": "core:orders", "name": "订单处理", "role": "下单与库存", "paths": ["core/orders.py", "core/inventory.py"]},
            {"id": "core:billing", "name": "计费结算", "role": "扣费与账务", "paths": ["core/billing.py"]},
        ])
        dom_map = {d["id"]: d for d in arch_split["domains"]}
        self.assertNotIn("domain:core", dom_map)
        self.assertIn("core:orders", dom_map)
        self.assertEqual(dom_map["core:orders"]["splitFrom"], "domain:core")
        # ledger.py calls billing.py and is attached even though it wasn't listed in the plan.
        self.assertIn("core/ledger.py", dom_map["core:billing"]["paths"])
        self.assertTrue(any(r["from"] == "domain:api" and r["to"] == "core:orders" for r in arch_split["relations"]))
        self.assertTrue(any(r["from"] == "core:billing" and r["to"] == "domain:db" for r in arch_split["relations"]))

        demoted = refine(action="demote", domainId="domain:db")
        dom_dem = {d["id"]: d for d in demoted["domains"]}
        self.assertTrue(dom_dem["domain:db"].get("demoted"))
        self.assertTrue(any(r["to"] == "domain:db" for r in demoted["relations"]))

        dom_rest = {d["id"]: d for d in refine(action="restore", domainId="domain:db")["domains"]}
        self.assertFalse(dom_rest["domain:db"].get("demoted", False))
        dom_merged = {d["id"] for d in refine(action="merge", domainId="domain:core")["domains"]}
        self.assertIn("domain:core", dom_merged)
        self.assertNotIn("core:orders", dom_merged)


if __name__ == "__main__":
    unittest.main()
