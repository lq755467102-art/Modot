"""Host-independent static analysis, 4D/3D clustering, turn ledger, and graph projection."""

from .annotations import AnnotationStore, module_fingerprint, relation_fingerprint
from .boundaries import BoundaryError, load_boundaries, parse_boundaries
from .clustering import discover_3d_submodules, discover_4d_modules
from .engine import ATLAS_GRAPH_VERSION, AtlasEngine, ScanLimits, Snapshot, graph_delta
from .graph import build_graph, discover_modules, module_paths_map, submodule_paths_map
from .turns import TurnLedger

__all__ = [
    "ATLAS_GRAPH_VERSION",
    "AnnotationStore",
    "AtlasEngine",
    "BoundaryError",
    "ScanLimits",
    "Snapshot",
    "TurnLedger",
    "build_graph",
    "discover_3d_submodules",
    "discover_4d_modules",
    "discover_modules",
    "graph_delta",
    "load_boundaries",
    "module_fingerprint",
    "module_paths_map",
    "relation_fingerprint",
    "parse_boundaries",
    "submodule_paths_map",
]
