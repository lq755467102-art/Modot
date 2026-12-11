"""Deterministic Python Atlas extraction and incremental resolution fixtures."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core.python_extractor import PythonExtractor


def _call_pairs(results):
    return {(edge["source"], edge["target"]) for edge in results["edges"] if edge["kind"] == "call"}


class PythonExtractorTests(unittest.TestCase):
    def test_relative_imports_aliases_and_methods_bind_to_project_symbols(self):
        snapshot = {
            "app/__init__.py": "",
            "app/helpers.py": "def fetch():\n    pass\n",
            "app/worker.py": (
                "from .helpers import fetch as resource\n"
                "from . import helpers\n"
                "import app.helpers as alias\n"
                "class Worker:\n"
                "    def run(self):\n"
                "        resource()\n"
                "        helpers.fetch()\n"
                "        alias.fetch()\n"
                "        self.finish()\n"
                "    def finish(self):\n"
                "        pass\n"
                "def shadow(resource):\n"
                "    resource()\n"
            ),
        }
        facts = PythonExtractor().extract(snapshot)
        self.assertIn(("app/worker.py#Worker.run", "app/helpers.py#fetch"), _call_pairs(facts))
        self.assertIn(("app/worker.py#Worker.run", "app/worker.py#Worker.finish"), _call_pairs(facts))
        run_edges = [
            item for item in facts["edges"]
            if item["kind"] == "call" and item["source"] == "app/worker.py#Worker.run"
        ]
        self.assertEqual([6, 7, 8, 9], [item["line"] for item in run_edges])
        self.assertTrue(any(item["source"] == "app/worker.py#shadow" and item["name"] == "resource"
                            for item in facts["unresolved"]))

    def test_unchanged_sources_keep_ast_and_rebind_only_dependent_facts(self):
        scanner = PythonExtractor()
        original = {
            "app/__init__.py": "",
            "app/call.py": "from .target import invoke\n\ndef run():\n    invoke()\n",
            "app/target.py": "def invoke():\n    pass\n",
            "unrelated.py": "def print_help():\n    pass\n",
        }
        first = scanner.extract(original)
        self.assertEqual(tuple(sorted(original)), scanner.parsed_paths)
        self.assertIn(("app/call.py#run", "app/target.py#invoke"), _call_pairs(first))
        self.assertEqual(first, scanner.extract(dict(reversed(list(original.items())))))
        self.assertEqual((), scanner.parsed_paths)
        self.assertEqual((), scanner.resolved_paths)
        renamed = dict(original)
        renamed["app/elsewhere.py"] = renamed.pop("app/target.py")
        second = scanner.extract(renamed)
        self.assertEqual(("app/elsewhere.py",), scanner.parsed_paths)
        self.assertEqual(("app/call.py", "app/elsewhere.py"), scanner.resolved_paths)
        self.assertFalse(_call_pairs(second))
        self.assertTrue(any(item["source"] == "app/call.py#run" and item["name"] == "invoke"
                            for item in second["unresolved"]))

    def test_route_and_effects_use_scoped_symbols_and_mask_default_literals(self):
        source = (
            "from fastapi import FastAPI\n"
            "from pathlib import Path as LocalFile\n"
            "from subprocess import run as launch\n"
            "import os\n"
            "app = FastAPI()\n"
            "@app.post('/items')\n"
            "def add_item(name: str = 'example-secret') -> bool:\n"
            "    path = LocalFile('example.txt')\n"
            "    val = path.read_text()\n"
            "    path.write_text(name)\n"
            "    launch(['some-program'])\n"
            "    token = os.environ['DEMO_API_TOKEN']\n"
            "    return True\n"
            "def shadow(open):\n"
            "    open('unrelated', 'w')\n"
        )
        facts = PythonExtractor().extract({"routes.py": source})
        nodes = {item["name"]: item for item in facts["nodes"]}
        signature = "add_item(name: str=...) -> bool"
        self.assertEqual(signature, nodes["add_item"]["signature"])
        self.assertEqual({"kind": "http", "name": "/items", "signature": signature},
                         nodes["add_item"]["entrypoint"])
        self.assertEqual(["credential_read", "file_read", "file_write", "process"],
                         nodes["add_item"]["effects"])
        self.assertEqual([], nodes["shadow"]["effects"])
        self.assertNotIn("example-secret", str(facts))
        self.assertNotIn("DEMO_API_TOKEN", str(facts))

    def test_ambiguous_bindings_and_dynamic_calls_do_not_create_edges(self):
        facts = PythonExtractor().extract({
            "helpers.py": "def target():\n    pass\n",
            "worker.py": (
                "from helpers import target\n"
                "def run(flag):\n"
                "    if flag:\n"
                "        from helpers import target\n"
                "    else:\n"
                "        target = lambda: None\n"
                "    target()\n"
                "    (lambda target: target())(flag)\n"
            ),
        })
        self.assertFalse(_call_pairs(facts))
        calls = [item for item in facts["unresolved"] if item["kind"] == "call"]
        self.assertTrue(any(item["name"] == "target" and item["reason"] == "ambiguous" for item in calls))
        self.assertTrue(any(item["reason"] == "unsupported" for item in calls))

    def test_imported_values_track_lexical_loads_and_remain_distinct_from_calls(self):
        scanner = PythonExtractor()
        files = {
            "app.py": (
                "from settings import POLICY as rules\n"
                "import settings as cfg\n"
                "def apply():\n"
                "    return rules\n"
                "def by_module():\n"
                "    return cfg.POLICY\n"
                "def parameter(rules):\n"
                "    return rules\n"
                "def local():\n"
                "    rules = 3\n"
                "    return rules\n"
                "def attempt_call():\n"
                "    return rules()\n"
                "def invoke():\n"
                "    return cfg.run()\n"
            ),
            "settings.py": (
                "POLICY: dict = {'mode': 'baseline-fixture'}\n"
                "def run():\n"
                "    return 1\n"
            ),
            "unrelated.py": "def unrelated(): pass\n",
        }
        facts = scanner.extract(files)
        policy_id = "settings.py#POLICY"
        dependencies = {
            (edge["source"], edge["line"]) for edge in facts["edges"]
            if edge["target"] == policy_id and edge["kind"] == "import"
        }
        self.assertEqual({
            ("app.py#<module>", 1), ("app.py#apply", 4),
            ("app.py#by_module", 6), ("app.py#attempt_call", 13),
        }, dependencies)
        self.assertEqual({("app.py#invoke", "settings.py#run")}, _call_pairs(facts))
        self.assertNotIn("baseline-fixture", str(facts))

        files["settings.py"] = files["settings.py"].replace("baseline-fixture", "revision-fixture")
        updated = scanner.extract(files)
        self.assertEqual(("settings.py",), scanner.parsed_paths)
        self.assertEqual(("app.py", "settings.py"), scanner.resolved_paths)
        content = lambda report: next(
            node["fingerprint"] for node in report["nodes"] if node["id"] == policy_id
        )
        self.assertNotEqual(content(facts), content(updated))
        self.assertEqual(facts["edges"], updated["edges"])

        del files["settings.py"]
        without_import = scanner.extract(files)
        self.assertEqual((), scanner.parsed_paths)
        self.assertEqual(("app.py",), scanner.resolved_paths)
        self.assertFalse(any(edge["target"] == policy_id for edge in without_import["edges"]))

    def test_invalid_python_has_a_module_and_explicit_unresolved_diagnostic(self):
        facts = PythonExtractor().extract({"broken.py": "def unfinished("})
        self.assertEqual(["broken.py#<module>"], [item["id"] for item in facts["nodes"]])
        self.assertEqual([], facts["edges"])
        self.assertEqual("unsupported", facts["unresolved"][0]["reason"])

    def test_extracts_first_line_docstrings_for_modules_classes_and_functions(self):
        facts = PythonExtractor().extract({
            "service.py": (
                '"""Handle order checkout.\n\nSecond paragraph omitted."""\n'
                'class OrderService:\n'
                '    """Manage persisted orders."""\n'
                '    def submit(self):\n'
                '        """Submit the order to fulfillment."""\n'
                '        return True\n'
            ),
        })
        nodes = {item["id"]: item for item in facts["nodes"]}
        self.assertEqual("Handle order checkout.", nodes["service.py#<module>"]["doc"])
        self.assertEqual("Manage persisted orders.", nodes["service.py#OrderService"]["doc"])
        self.assertEqual("Submit the order to fulfillment.", nodes["service.py#OrderService.submit"]["doc"])

    def test_resolves_monorepo_subroot_packages_without_false_externals(self):
        facts = PythonExtractor().extract({
            "pkg-core/core_lib/__init__.py": "",
            "pkg-core/core_lib/math_ops.py": "def add(a, b):\n    return a + b\n",
            "pkg-app/app_srv/__init__.py": "",
            "pkg-app/app_srv/main.py": "from core_lib.math_ops import add\ndef run():\n    return add(1, 2)\n",
        })
        self.assertIn(("pkg-app/app_srv/main.py#run", "pkg-core/core_lib/math_ops.py#add"), _call_pairs(facts))

    def test_deduplicates_repeated_top_level_variable_reassignments(self):
        base_src = (
            "def mk(x):\n"
            "    return x\n"
            "w = mk(1)\n"
            "w = mk(2)\n"
            "w = mk(3)\n"
        )
        facts1 = PythonExtractor().extract({"script.py": base_src})
        var_ids = [n["id"] for n in facts1["nodes"] if n["kind"] == "variable"]
        self.assertEqual(["script.py#w"], var_ids)

        facts2 = PythonExtractor().extract({"script.py": base_src.replace("mk(3)", "mk(99)")})
        fp1 = next(n["fingerprint"] for n in facts1["nodes"] if n["id"] == "script.py#w")
        fp2 = next(n["fingerprint"] for n in facts2["nodes"] if n["id"] == "script.py#w")
        self.assertNotEqual(fp1, fp2)


if __name__ == "__main__":
    unittest.main()
