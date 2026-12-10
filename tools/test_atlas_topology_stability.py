"""Ensure a static Atlas projection keeps its identity across Python processes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROJECT_TIED_CLUSTER = """
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path.cwd() / "atlas-core"))
from atlas_core.topology import build_architecture

files = {f"pkg/alpha_beta_{index:03}.py": "1" * 64 for index in range(25)}
delta = {"codeGraph": {"nodes": [], "edges": []}, "behaviorPlane": {}}
print(json.dumps(build_architecture(delta, files), sort_keys=True))
"""


class AtlasTopologyStabilityTests(unittest.TestCase):
    def test_tied_cluster_has_stable_name_and_projection_across_hash_seeds(self):
        projections = [
            json.loads(subprocess.check_output(
                [sys.executable, "-B", "-c", PROJECT_TIED_CLUSTER],
                cwd=ROOT,
                env=dict(os.environ, PYTHONHASHSEED=str(seed)),
            ))
            for seed in (1, 2)
        ]
        self.assertEqual(projections[0], projections[1])
        self.assertEqual([domain["id"] for domain in projections[0]["domains"]], ["domain:pkg:alpha"])


if __name__ == "__main__":
    unittest.main()
