"""Replay-side identity checks for LTspice netlist, RAW and log artifacts.

Each ``validate_ltspice_vNN_run`` function inspects one replayed run mapping
and requires the optional identity pair for its round to be self-consistent
when present. These round numbers form their own lineage and do not match the
``ltspice_knowhow.ltspice_vNN_gates`` modules.
"""

from __future__ import annotations

from .ltspice_behavioral_pwl_review import validate_ltspice_v59_run
from .ltspice_startup_device_review import validate_ltspice_v60_run
from .ltspice_v43_review import include_library_identity_ok, raw_binary_identity_ok
from .ltspice_v44_review import validate_ltspice_v44_run
from .ltspice_v45_review import validate_ltspice_v45_run
from .ltspice_v46_review import validate_ltspice_v46_run
from .ltspice_v47_review import validate_ltspice_v47_run
from .ltspice_v48_review import validate_ltspice_v48_run
from .ltspice_v49_review import validate_ltspice_v49_run
from .ltspice_v50_review import validate_ltspice_v50_run
from .ltspice_v51_review import validate_ltspice_v51_run
from .ltspice_v52_review import validate_ltspice_v52_run
from .ltspice_v53_review import validate_ltspice_v53_run
from .ltspice_v54_review import validate_ltspice_v54_run
from .ltspice_v55_review import validate_ltspice_v55_run
from .ltspice_v56_review import validate_ltspice_v56_run
from .ltspice_v57_review import validate_ltspice_v57_run
from .ltspice_v58_review import validate_ltspice_v58_run
from .ltspice_v59_review import review_ltspice_raw_provenance, review_ltspice_raw_provenance_json
from .result_contract import (
    artifact_record,
    build_learning_result_contract,
    build_ltspice_run_result,
    detect_solver_version,
)

__all__ = [
    "artifact_record",
    "build_learning_result_contract",
    "build_ltspice_run_result",
    "detect_solver_version",
    "include_library_identity_ok",
    "raw_binary_identity_ok",
    "review_ltspice_raw_provenance",
    "review_ltspice_raw_provenance_json",
    "validate_ltspice_v44_run",
    "validate_ltspice_v45_run",
    "validate_ltspice_v46_run",
    "validate_ltspice_v47_run",
    "validate_ltspice_v48_run",
    "validate_ltspice_v49_run",
    "validate_ltspice_v50_run",
    "validate_ltspice_v51_run",
    "validate_ltspice_v52_run",
    "validate_ltspice_v53_run",
    "validate_ltspice_v54_run",
    "validate_ltspice_v55_run",
    "validate_ltspice_v56_run",
    "validate_ltspice_v57_run",
    "validate_ltspice_v58_run",
    "validate_ltspice_v59_run",
    "validate_ltspice_v60_run",
]
