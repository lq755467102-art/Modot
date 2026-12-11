from pathlib import Path
import json
import os
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core.boundaries import (  # noqa: E402
    BoundaryError, checked_source, load_boundaries, module_description, module_for, open_source,
    project_root,
)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-boundary-"))
        self.root = project_root(self.temp)
        self.config = self.root / "atlas.boundaries.json"

    def config_text(self, value):
        self.config.write_text(value, encoding="utf-8")

    def test_missing_config_activates_defaults(self):
        rules = load_boundaries(self.root)
        self.assertEqual(rules["modules"], {})
        self.assertEqual(rules["descriptions"], {})

    def test_module_objects_support_optional_description(self):
        self.config_text(json.dumps({
            "modules": {
                "core": {"paths": ["core"], "description": "核心图谱引擎"},
                "ui": ["ui"],
            },
        }))
        rules = load_boundaries(self.root)
        self.assertEqual(module_for(rules, "core/engine.py"), "core")
        self.assertEqual(module_description(rules, "core"), "核心图谱引擎")
        self.assertIsNone(module_description(rules, "ui"))

    def test_declared_scope_supports_specific_prefix_and_dependency_rules(self):
        self.config_text(json.dumps({
            "modules": {"app": ["src"], "web": ["src/web"], "auth": ["auth"]},
            "allow": [{"from": "web", "to": "app"}],
            "deny": [{"from": "web", "toPath": "auth/raw_cookies"}],
            "sensitive": [{"label": "auth", "paths": ["auth"]}],
        }))
        rules = load_boundaries(self.root)
        self.assertEqual(module_for(rules, "src/web/main.ts"), "web")
        self.assertEqual(module_for(rules, "src/websocket.py"), "app")
        self.assertIsNone(module_for(rules, "src2/example.py"))

    def test_malformed_unknown_and_duplicate_rules_are_rejected(self):
        for text in ("{", '{"modules":{},"unknown":true}', '{"modules":{},"modules":{}}',
                     '{"modules":{"a":["src"]},"allow":[{"from":"a","to":"absent"}]}'):
            with self.subTest(text=text):
                self.config_text(text)
                with self.assertRaises(BoundaryError):
                    load_boundaries(self.root)

    def test_ambiguous_module_prefix_is_rejected(self):
        self.config_text(json.dumps({"modules": {"one": ["src"], "two": ["src"]}}))
        with self.assertRaisesRegex(BoundaryError, "ambiguous module prefix"):
            load_boundaries(self.root)

    def test_absolute_parent_windows_and_empty_paths_are_rejected(self):
        for path in ("../src", "/src", "a/../src", "C:src", "C:\\src", "a//b", "src."):
            with self.subTest(path=path):
                self.config_text(json.dumps({"modules": {"app": [path]}}))
                with self.assertRaises(BoundaryError):
                    load_boundaries(self.root)

    def test_linked_paths_rejected_by_configuration_and_file_reader(self):
        with tempfile.TemporaryDirectory(prefix="atlas-outside-") as directory:
            outside = Path(directory)
            (outside / "external.py").write_text("secret", encoding="utf-8")
            link = self.root / "linked"
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
            try:
                self.config_text(json.dumps({"modules": {"app": ["linked/external.py"]}}))
                with self.assertRaises(BoundaryError):
                    load_boundaries(self.root)
                with self.assertRaises(BoundaryError), open_source(self.root, "linked/external.py"):
                    self.fail("linked source opened")
            finally:
                link.rmdir() if os.name == "nt" else link.unlink()

    def test_known_secret_files_are_rejected_before_open(self):
        for path in (".env.local", "credentials.json", "credentials.yaml", ".netrc", ".npmrc",
                     "private.pem", "secrets/config.py"):
            with self.subTest(path=path):
                target = self.root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture", encoding="utf-8")
                with self.assertRaises(BoundaryError), open_source(self.root, path):
                    self.fail("secret source opened")
        (self.root / "plain.py").write_bytes(b"answer = 42\n")
        with open_source(self.root, "plain.py") as source:
            self.assertEqual(source.read(), b"answer = 42\n")

    def test_checked_source_cannot_open_a_replacement_file(self):
        path = self.root / "source.py"
        path.write_bytes(b"answer = 42\n")
        checked = checked_source(self.root, "source.py")
        path.rename(self.root / "previous.py")
        path.write_bytes(b"answer = 43\n")
        with self.assertRaisesRegex(BoundaryError, "File identity changed"), checked.open():
            self.fail("replacement source was opened")
