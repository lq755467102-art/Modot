"""Model directory capabilities are bound to the effective account, endpoint and model."""

import json
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from loop import model_capabilities, models, netpath


DEEPSEEK = "https://api.deepseek.com/v1"
GROK = "https://api.x.ai/v1"
DEEPSEEK_MODEL = {
    "id": "deepseek-flash",
    "context_window": 1048576,
    "max_input_tokens": 900000,
    "max_output_tokens": 393216,
    "effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"},
}


class Catalog:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def open(self, request, **_):
        parsed = urlsplit(request.full_url)
        self.requests.append((parsed.hostname, parsed.path))
        payload = self.responses[parsed.path]
        return BytesIO(json.dumps(payload).encode("utf-8"))


class ModelCapabilitiesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("HARNESS_")}
        environment["HARNESS_MODELS"] = str(Path(temporary.name) / "models.json")
        self.enterContext(patch.dict(os.environ, environment, clear=True))
        self.enterContext(patch.object(models, "_creds", return_value={}))

    def make_profile(self, endpoint, model):
        result = models.user_action(dict(act="save", name=model, base_url=endpoint, model=model,
                                         api_key="fixture-metadata-key"))
        self.assertTrue(result["ok"], result)
        return result["id"]

    def action(self, act, ident="", **fields):
        return models.user_action(dict(act=act, id=ident, expectedRevision=models.revision(), **fields))

    def catalog(self, **responses):
        fixture = Catalog(responses)
        self.enterContext(patch.object(netpath, "opener", return_value=fixture))
        return fixture

    def test_deepseek_normalization_keeps_independent_fields(self):
        caps = model_capabilities.from_model("deepseek", DEEPSEEK_MODEL)
        self.assertEqual(caps, dict(source="endpoint", totalContextTokens=1048576,
                                    maxInputTokens=900000, maxOutputTokens=393216,
                                    reasoningEfforts=["none", "low", "high", "max"],
                                    defaultReasoningEffort="high"))
        self.assertEqual(model_capabilities.from_model("grok", {
            "context_length": True, "max_input_tokens": 2**60, "max_output_tokens": "4096",
            "capabilities": {"reasoning_effort": ["low", "low", {}, "secret-dump"],
                             "default_reasoning_effort": "injected"},
        }), dict(source="endpoint", reasoningEfforts=["low"]))

    def test_probe_refresh_and_choice(self):
        ident = self.make_profile(DEEPSEEK, "deepseek-flash")
        catalog = self.catalog(**{"/v1/models": {"data": [DEEPSEEK_MODEL]}})
        probe = self.action("probe", ident)
        self.assertEqual(probe["models"], ["deepseek-flash"])
        self.assertIn("deepseek-flash", probe["capabilitiesByModel"])
        self.assertNotIn("capabilities", models.public()["profiles"][0])
        self.assertTrue(self.action("capabilities", ident)["ok"])
        self.assertEqual(catalog.requests, [("api.deepseek.com", "/v1/models")] * 2)
        self.assertEqual(self.action("reasoning", ident, reasoningEffort="medium")["code"],
                         "reasoning_unsupported")
        self.assertTrue(self.action("reasoning", ident, reasoningEffort="low")["ok"])
        live = models.public()["effective"]["main"]
        self.assertEqual((live["profileId"], live["reasoningEffort"], live["reasoningSource"]),
                         (ident, "low", "profile"))
        self.assertNotIn("fixture-metadata-key", json.dumps(models.public()))
        self.assertTrue(self.action("reasoning", ident, reasoningEffort="")["ok"])
        self.assertEqual(models.resolve()["reasoningEffort"], "")

    def test_grok_alias_gets_supplement_and_unknown_fields_stay_unknown(self):
        ident = self.make_profile(GROK, "grok-current")
        catalog = self.catalog(**{
            "/v1/models": {"data": [{"id": "grok-id", "aliases": ["grok-current"], "context_length": 500000}]},
            "/v1/language-models": {"models": [{
                "id": "grok-id", "capabilities": {"reasoning_effort": ["low", "high", "xhigh"],
                                                  "default_reasoning_effort": "high"},
            }]},
        })
        result = self.action("capabilities", ident)
        self.assertTrue(result["ok"], result)
        self.assertEqual(catalog.requests, [("api.x.ai", "/v1/models"), ("api.x.ai", "/v1/language-models")])
        caps = models.public()["effective"]["main"]["capabilities"]
        self.assertEqual(caps["totalContextTokens"], 500000)
        self.assertEqual(caps["reasoningEfforts"], ["low", "high", "xhigh"])
        self.assertNotIn("maxInputTokens", caps)
        self.assertNotIn("maxOutputTokens", caps)

    def test_profile_capabilities_do_not_follow_endpoint_key_or_model_changes(self):
        ident = self.make_profile(DEEPSEEK, "deepseek-flash")
        catalog = self.catalog(**{"/v1/models": {"data": [DEEPSEEK_MODEL]}})
        self.assertTrue(self.action("capabilities", ident)["ok"])
        self.assertTrue(self.action("reasoning", ident, reasoningEffort="max")["ok"])
        with patch.dict(os.environ, {"HARNESS_API_KEY": "fixture-different-key"}):
            live = models.public()["effective"]["main"]
            self.assertEqual(live["profileId"], "")
            self.assertNotIn("capabilities", live)
            self.assertNotIn("reasoningEffort", live)
            self.assertTrue(self.action("capabilities")["ok"])
            self.assertTrue(self.action("reasoning", reasoningEffort="low")["ok"])
            self.assertEqual(models.resolve()["reasoningEffort"], "low")
        self.assertEqual(models.resolve()["reasoningEffort"], "max")

        with patch.dict(os.environ, {"HARNESS_BASE_URL": GROK}):
            self.assertFalse(models.public()["effective"]["main"]["capabilityDiscovery"])
            self.assertEqual(self.action("capabilities")["code"], "capability_unavailable")
        self.assertEqual(len(catalog.requests), 2)

        changed = self.action("save", ident, api_key="another-fixture-key")
        self.assertTrue(changed["ok"], changed)
        live = models.public()["effective"]["main"]
        self.assertNotIn("capabilities", live)
        self.assertNotIn("reasoningEffort", live)

    def test_incomplete_refresh_preserves_the_users_saved_choice(self):
        ident = self.make_profile(DEEPSEEK, "deepseek-flash")
        catalog = self.catalog(**{"/v1/models": {"data": [DEEPSEEK_MODEL]}})
        self.assertTrue(self.action("capabilities", ident)["ok"])
        self.assertTrue(self.action("reasoning", ident, reasoningEffort="high")["ok"])
        catalog.responses["/v1/models"] = {"data": [{"id": "deepseek-flash", "context_window": 1048576}]}
        self.assertTrue(self.action("capabilities", ident)["ok"])
        self.assertEqual(models.load()["profiles"][0]["reasoningEffort"], "high")
        self.assertNotIn("reasoningEffort", models.resolve())
        catalog.responses["/v1/models"] = {"data": [DEEPSEEK_MODEL]}
        self.assertTrue(self.action("capabilities", ident)["ok"])
        self.assertEqual(models.resolve()["reasoningEffort"], "high")

    def test_refresh_discards_stale_result_during_network_roundtrip(self):
        ident = self.make_profile(DEEPSEEK, "deepseek-flash")

        def probe(**_):
            updated = self.action("save", ident, model="deepseek-v4-pro")
            self.assertTrue(updated["ok"])
            return dict(ok=True, selectedModelFound=True, selectedCapabilities=
                        model_capabilities.from_model("deepseek", DEEPSEEK_MODEL))

        with patch.object(models, "probe", side_effect=probe):
            self.assertEqual(self.action("capabilities", ident)["code"], "stale_models")
        self.assertEqual(models.resolve()["model"], "deepseek-v4-pro")
        self.assertNotIn("capabilities", models.resolve())


if __name__ == "__main__":
    unittest.main()
