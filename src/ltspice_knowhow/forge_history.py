"""Persistent results for completed offline forge trials."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3
from typing import Any


_SCHEMA_VERSION = 1


def _json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    )


def _without_nonfinite(value: Any) -> Any:
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _without_nonfinite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_nonfinite(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_without_nonfinite(item) for item in value)
    return value


class ForgeTrialHistory:
    """Store completed results in a caller-selected SQLite file.

    Hash the exact simulated text, including whitespace and line endings.
    Include simulator build, model digests,
    analysis settings and seed in the conditions when they affect results.
    Artifact references are caller-supplied identifiers and are never opened.
    """

    def __init__(self, database: str | Path):
        self._database = Path(database).absolute()
        with closing(sqlite3.connect(self._database)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, _SCHEMA_VERSION):
                raise ValueError(f"unsupported forge history schema version: {version}")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS forge_trials (
                    trial_key TEXT PRIMARY KEY,
                    circuit_sha256 TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    conditions TEXT NOT NULL,
                    measurements TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    artifacts TEXT NOT NULL,
                    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if version == 0:
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @staticmethod
    def _identity(
        netlist: str, parameters: dict[str, Any], conditions: dict[str, Any],
    ) -> tuple[str, str, str, str]:
        if not netlist.strip():
            raise ValueError("trial netlist must not be empty")
        circuit_sha256 = sha256(netlist.encode("utf-8")).hexdigest()
        params = _json(parameters)
        settings = _json(conditions)
        key = sha256(_json([circuit_sha256, params, settings]).encode("utf-8")).hexdigest()
        return key, circuit_sha256, params, settings

    @staticmethod
    def _read(connection: sqlite3.Connection, trial_key: str) -> dict[str, Any] | None:
        row = connection.execute(
            "SELECT * FROM forge_trials WHERE trial_key = ?", (trial_key,),
        ).fetchone()
        if row is None:
            return None
        record = dict(row)
        for field in ("parameters", "conditions", "measurements", "verdict", "artifacts"):
            record[field] = json.loads(record[field])
        return record

    def lookup(
        self, netlist: str, parameters: dict[str, Any], conditions: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Return the stored trial, including failed results for inspection."""
        key, _, _, _ = self._identity(netlist, parameters, conditions)
        with closing(sqlite3.connect(self._database)) as connection:
            connection.row_factory = sqlite3.Row
            return self._read(connection, key)

    def record(
        self,
        netlist: str,
        parameters: dict[str, Any],
        conditions: dict[str, Any],
        *,
        measurements: dict[str, Any],
        verdict: dict[str, Any],
        artifacts: dict[str, str],
    ) -> dict[str, Any]:
        """Store a trial. A newer result replaces a stored failure; a stored pass is kept.

        The returned record is what the database now holds for this key.
        """
        identity = self._identity(netlist, parameters, conditions)
        safe_measurements = _without_nonfinite(measurements)
        safe_verdict = _without_nonfinite(verdict)
        if safe_measurements != measurements or safe_verdict != verdict:
            safe_verdict = {**safe_verdict, "ok": False, "nonfinite_measurements": True}
        values = (*identity, _json(safe_measurements), _json(safe_verdict), _json(artifacts))
        with closing(sqlite3.connect(self._database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("""
                INSERT INTO forge_trials
                    (trial_key, circuit_sha256, parameters, conditions, measurements, verdict, artifacts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (trial_key) DO UPDATE SET
                    measurements = excluded.measurements,
                    verdict = excluded.verdict,
                    artifacts = excluded.artifacts,
                    recorded_at = excluded.recorded_at
                WHERE json_type(forge_trials.verdict, '$.ok') IS NOT 'true'
            """, values)
            record = self._read(connection, identity[0])
            assert record is not None
            return record
