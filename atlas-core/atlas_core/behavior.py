"""Persist planned steps and trusted execution evidence for one run."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .boundaries import BoundaryError, is_excluded, is_link, project_root
from .consistency import consistency_alerts, reachable_symbols
from .contracts import ContractError, validate_atlas, validate_behavior_record
from .engine import anchor_for, cache_directory, graph_delta


_SCHEMA = """
CREATE TABLE IF NOT EXISTS behavior_events (
    revision INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    record TEXT NOT NULL,
    fingerprints TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS behavior_run_entities
ON behavior_events(run_id, kind, entity_id, revision);
"""
_CODE = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _rows(connection, run_id):
    return connection.execute(
        """SELECT last.revision, last.kind, last.record, last.fingerprints
           FROM behavior_events AS last
           JOIN (
             SELECT MAX(revision) AS latest, MIN(revision) AS first
             FROM behavior_events WHERE run_id=? GROUP BY kind, entity_id
           ) AS timeline ON last.revision=timeline.latest
           ORDER BY last.kind, timeline.first""",
        (run_id,),
    )


class BehaviorLedger:
    """Separate user/AI reporting from the host's trusted receipt lookup.

    The lookup receives an evidence reference. It supplies its runId,
    headRevision, verifiedAnchors, and the remaining run receipt fields.
    """

    def __init__(self, root, cache_root, run_id, *, receipt_lookup=None):
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("A run identifier is required.")
        self.root = project_root(root)
        self.run_id = run_id
        self.receipt_lookup = receipt_lookup
        self.db_path = cache_directory(self.root, cache_root) / "behavior.sqlite3"
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self, *, write=False):
        try:
            stat = self.db_path.lstat()
        except FileNotFoundError:
            pass
        else:
            if is_link(stat):
                raise BoundaryError("The Atlas behavior store cannot be a linked file.")
        connection = sqlite3.connect(self.db_path)
        try:
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    def _write(self, db, kind, record, fingerprints=None):
        validate_behavior_record(kind, record)
        return db.execute(
            """INSERT INTO behavior_events(run_id,kind,entity_id,record,fingerprints)
               VALUES(?,?,?,?,?)""",
            (self.run_id, kind, record["id"], _dump(record), _dump(fingerprints or {})),
        ).lastrowid

    def _scope(self, snapshot):
        if snapshot.project_root != str(self.root):
            raise BoundaryError("Behavior evidence and source snapshot belong to different projects.")

    def record_binding(self, binding):
        with self._db(write=True) as db:
            return self._write(db, "binding", binding)

    def record_step(self, step):
        validate_behavior_record("step", step)
        if step["status"] != "planned":
            raise ContractError("Behavior reports can only record planned steps.")
        if any(is_excluded(anchor["path"]) for anchor in step["codeAnchors"]):
            raise BoundaryError("A planned step cannot anchor excluded files.")
        with self._db(write=True) as db:
            return self._write(db, "step", step)

    def attach_receipt(self, step_id, evidence_ref, snapshot, *, require_step_revision=False):
        """Attach only a receipt obtained from a trusted host for this checked revision."""
        self._scope(snapshot)
        if not self.receipt_lookup:
            raise ContractError("A trusted runtime receipt lookup is required.")
        evidence = self.receipt_lookup(evidence_ref)
        if (not isinstance(evidence, dict) or evidence.get("evidenceRef") != evidence_ref
                or evidence.get("runId") != self.run_id
                or evidence.get("headRevision") != snapshot.revision):
            raise ContractError("Runtime receipt does not identify this run and snapshot.")
        if require_step_revision:
            if evidence.get("projectRoot") != snapshot.project_root:
                raise ContractError("Runtime receipt does not identify this project.")
            if evidence.get("stepId") != step_id or type(evidence.get("stepRevision")) is not int:
                raise ContractError("Runtime receipt does not identify this step and plan revision.")
        receipt = {key: evidence[key] for key in ("id", "evidenceRef", "outcome", "verifiedAnchors", "provenance")
                   if key in evidence}
        validate_behavior_record("receipt", receipt)

        with self._db(write=True) as db:
            result = db.execute(
                """SELECT record FROM behavior_events WHERE run_id=? AND kind='step' AND entity_id=?
                   ORDER BY revision DESC LIMIT 1""",
                (self.run_id, step_id),
            ).fetchone()
            if result is None:
                raise ContractError("The behavior step does not exist.")
            if require_step_revision:
                plan = db.execute(
                    """SELECT revision FROM behavior_events
                       WHERE run_id=? AND kind='step' AND entity_id=? AND json_extract(record, '$.status')='planned'
                       ORDER BY revision DESC LIMIT 1""",
                    (self.run_id, step_id),
                ).fetchone()
                if plan is None or plan[0] != evidence["stepRevision"]:
                    raise ContractError("Runtime receipt does not verify the current step plan.")
            step = json.loads(result[0])
            nodes = {node["id"]: node for node in snapshot.nodes}
            planned = step["codeAnchors"]
            selected = [nodes.get(anchor["symbolId"]) for anchor in planned]
            if not selected or any(node is None or node["path"] != anchor["path"]
                                   for node, anchor in zip(selected, planned)):
                raise ContractError("Runtime evidence requires matching live paths and symbols.")
            current = [anchor_for(node, snapshot) for node in selected]
            if any(anchor not in receipt["verifiedAnchors"] for anchor in current):
                raise ContractError("Runtime receipt does not verify all planned anchors at this revision.")
            fingerprints = _fingerprints(snapshot, current)
            status = "verified" if receipt["outcome"] == "passed" else "failed"
            updated = dict(step, codeAnchors=current, status=status, receipt=receipt)
            revision = self._write(db, "step", updated, fingerprints)
            for deliverable in evidence.get("deliverables", ()):
                record = dict(deliverable, provenance="run_receipt", evidenceRef=evidence_ref)
                validate_behavior_record("deliverable", record)
                if is_excluded(record["path"]):
                    raise BoundaryError("Excluded files cannot be recorded as deliverables.")
                self._write(db, "deliverable", record)
            return revision

    def _refresh(self, snapshot):
        self._scope(snapshot)
        plane = {"bindings": [], "steps": [], "deliverables": []}
        with self._db(write=True) as db:
            rows = list(_rows(db, self.run_id))
            for _, kind, raw, witnesses in rows:
                row = json.loads(raw)
                if kind == "step" and row["status"] in {"verified", "failed"}:
                    recorded = json.loads(witnesses)
                    if recorded != _fingerprints(snapshot, row["codeAnchors"]):
                        row["status"] = "stale"
                        self._write(db, kind, row, recorded)
                plane[kind + "s"].append(row)
        return plane

    def project(self, before, after):
        """Build a versioned report and automatically invalidate old receipts."""
        self._scope(before)
        self._scope(after)
        return project_behavior(before, after, self.run_id, self._refresh(after))

    def history(self):
        with self._db() as db:
            return [
                {"revision": revision, "kind": kind, "record": json.loads(record)}
                for revision, kind, record in db.execute(
                    """SELECT revision, kind, record FROM behavior_events
                       WHERE run_id=? ORDER BY revision""", (self.run_id,),
                )
            ]


def project_behavior(before, after, run_id, plane):
    """Combine measured structure with one host's already scoped behavior records."""
    delta = graph_delta(before, after, run_id=run_id)
    plane = dict(plane, entrypoints=delta["behaviorPlane"]["entrypoints"],
                 deliverables=list(plane["deliverables"]))
    runtime_paths = {row["path"] for row in plane["deliverables"]}
    for row in delta["codeGraph"].get("files", ()):
        path = row["path"]
        if (row["change"] in {"added", "modified"} and path not in runtime_paths
                and Path(path).suffix.casefold() not in _CODE):
            plane["deliverables"].append({
                "id": "file:" + path, "kind": Path(path).suffix.lstrip(".") or "file",
                "path": path, "provenance": "structure",
            })
    delta["behaviorPlane"] = plane
    alerts = consistency_alerts(delta, after, plane["steps"])
    delta["consistencyAlerts"] = alerts
    delta["codeGraph"]["orphanSymbols"] = sorted({
        anchor["symbolId"] for alert in alerts if alert["code"] == "orphan_export"
        for anchor in alert["anchors"]
    })
    return validate_atlas(delta)


def _fingerprints(snapshot, anchors):
    source_ids = [anchor["symbolId"] for anchor in anchors]
    symbols = {node["id"]: node for node in snapshot.nodes}
    paths = {symbols[symbol]["path"] for symbol in reachable_symbols(snapshot, source_ids, include_imports=True)
             if symbol in symbols}
    return {path: snapshot.files[path] for path in sorted(paths)}
