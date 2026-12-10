"""Host-independent contracts and analysis for the Dual-Plane Project Atlas."""

from .contracts import ATLAS_SCHEMA_VERSION, ContractError, validate_atlas, validate_boundary_config
from .topology import (
    build_architecture,
    validate_architecture_input,
    validate_flow_input,
    validate_refinement_input,
)

__all__ = [
    "ATLAS_SCHEMA_VERSION", "ContractError", "validate_atlas", "validate_boundary_config",
    "build_architecture", "validate_architecture_input", "validate_flow_input",
]
