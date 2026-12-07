"""Connect project-scoped MCP tools to the Atlas core and the local viewer."""

from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import CalledProcessError
from threading import RLock

from atlas_core.behavior import BehaviorLedger
from atlas_core.boundaries import is_excluded, open_source, project_root
from atlas_core.engine import Snapshot, _source_text
from atlas_core.ts_extractor import TypeScriptExtractionError


class ServiceError(ValueError):
    """A request could not be completed within the configured project."""


@dataclass
class Run:
    ledger: BehaviorLedger
    base: Snapshot | None = None
    head: Snapshot | None = None
    frames: list[dict] = field(default_factory=list)


class AtlasService:
    """Bind one server to one project, with separate evidence per run."""

    def __init__(self, engine, *, git=None, receipts=None):
        self.engine = engine
        self.git = git
        self.receipts = project_root(receipts) if receipts is not None else None
        if self.receipts is not None and (
            self.receipts.is_relative_to(engine.root) or self.receipts.is_relative_to(engine.cache_root)
        ):
            raise ServiceError("The trusted receipt directory must be outside the project and Atlas cache.")
        self.lock = RLock()
        self.runs = {}
        self.current = None
        self.viewer = None
        self.tools = {
            "atlas_scan_delta": self.scan,
            "atlas_record_binding": self.record_binding,
            "atlas_record_behavior": self.record_behavior,
            "atlas_attach_receipt": self.attach_receipt,
            "atlas_check_consistency": self.check,
            "atlas_open_view": self.open_view,
        }

    def call(self, name, arguments):
        with self.lock:
            try:
                return self.tools[name](**arguments)
            except CalledProcessError as error:
                raise ServiceError("Git could not read the requested base tree.") from error
            except (OSError, SyntaxError, TypeScriptExtractionError) as error:
                detail = error.strerror if isinstance(error, OSError) else str(error)
                raise ServiceError(detail or type(error).__name__) from error

    def _run(self, run_id, *, create=False):
        run = self.runs.get(run_id)
        if run is None and create:
            run = Run(BehaviorLedger(
                self.engine.root, self.engine.cache_root, run_id,
                receipt_lookup=self._receipt if self.receipts is not None else None,
            ))
            self.runs[run_id] = run
        if run is None or (run.head is None and not create):
            raise ServiceError("Scan this run before recording evidence or opening its view.")
        return run

    def _scan(self, changed_paths=None):
        self.current = self.engine.scan(changed_paths)
        return self.current

    def _frame(self, run, label):
        document = run.ledger.project(run.base, run.head)
        frame = {"id": str(len(run.frames) + 1), "label": label, "document": document}
        run.frames.append(frame)
        return {
            "headRevision": run.head.revision, "baseRevision": run.base.revision,
            "frameId": frame["id"], "document": document,
        }

    def scan(self, runId, baseRevision=None, changedPaths=None):
        run = self._run(runId, create=True)
        base = run.head
        if baseRevision is not None and (base is None or baseRevision != base.revision):
            if not self.git:
                raise ServiceError("Configure Git to compare with a Git base revision.")
            base = self.engine.git_snapshot(baseRevision, self.git)
        if changedPaths is not None and run.head is None:
            raise ServiceError("Scan this run once without changedPaths before requesting an incremental scan.")
        previous = run.head
        incremental = changedPaths is not None and self.current is previous
        head = self._scan(changedPaths if incremental else None)
        run.base = base if base is not None else self.engine.snapshot_sources({})
        run.head = head
        result = self._frame(run, "增量扫描" if incremental else "项目扫描")
        graph = result["document"]["codeGraph"]
        return dict(result, incremental=incremental, filesRead=list(self.engine.files_read),
                    impactedSymbols=[item["symbolId"] for item in graph["blastRadius"]])

    def record_binding(self, runId, binding):
        run = self._run(runId)
        revision = run.ledger.record_binding(dict(binding, provenance="ai_report"))
        return dict(self._frame(run, "记录语义绑定"), revision=revision)

    def record_behavior(self, runId, step):
        run = self._run(runId)
        revision = run.ledger.record_step(dict(step, provenance="ai_report", status="planned"))
        return dict(self._frame(run, "记录业务步骤"), revision=revision)

    def _receipt(self, evidence_ref):
        # The host supplies only an opaque reference through MCP. The evidence
        # itself must come from the operator's separately configured exporter.
        if re.fullmatch(r"[A-Za-z0-9_-]+", evidence_ref) is None:
            raise ServiceError("Evidence references contain only letters, numbers, '_' or '-'.")
        try:
            with open_source(self.receipts, evidence_ref + ".json") as handle:
                data = json.load(handle)
        except FileNotFoundError as error:
            raise ServiceError("The trusted receipt exporter has no record for this evidence reference.") from error
        return data

    def attach_receipt(self, runId, stepId, evidenceRef):
        run = self._run(runId)
        # Recheck the real workspace so a receipt cannot verify a revision that
        # was edited on disk after the client's last Atlas scan.
        previous = run.head
        head = self._scan()
        run.head = head
        if previous.revision != head.revision:
            self._frame(run, "复查当前版本")
        revision = run.ledger.attach_receipt(stepId, evidenceRef, head, require_step_revision=True)
        return dict(self._frame(run, "挂载运行回执"), revision=revision)

    def check(self, runId):
        run = self._run(runId)
        run.head = self._scan()
        frame = self._frame(run, "一致性体检")
        return dict(frame, alerts=frame["document"]["consistencyAlerts"])

    def open_view(self, runId):
        self._run(runId)
        if self.viewer is None:
            raise ServiceError("The local viewer is unavailable.")
        self.viewer.start()
        return {"url": self.viewer.view_url(runId)}

    def view_data(self, run_id):
        with self.lock:
            run = self._run(run_id)
            return {"runId": run_id, "projectName": self.engine.root.name,
                    "timeline": run.frames.copy(), "activeId": run.frames[-1]["id"]}

    def source_data(self, run_id, frame_id, symbol_id):
        with self.lock:
            run = self._run(run_id)
            frame = next((item for item in run.frames if item["id"] == frame_id), None)
            if frame is None:
                raise LookupError("This timeline frame is unavailable.")
            graph = frame["document"]["codeGraph"]
            node = next((item for item in graph["nodes"] if item["id"] == symbol_id), None)
            if node is None:
                raise LookupError("This symbol is unavailable in this frame.")
            path = node["path"]
            if node["change"] == "removed" or is_excluded(path):
                raise LookupError("This source is unavailable for the selected revision.")
            fingerprint = next(item["fingerprint"] for item in graph["files"] if item["path"] == path)
            try:
                with open_source(self.engine.root, path) as handle:
                    data = handle.read(self.engine.limits.max_file_bytes + 1)
            except (OSError, ValueError) as error:
                raise LookupError("The selected source is no longer readable.") from error
            if len(data) > self.engine.limits.max_file_bytes or sha256(data).hexdigest() != fingerprint:
                raise LookupError("The working copy has changed since this frame.")
            suffix = Path(path).suffix.casefold()
            text = _source_text(data, suffix)
            # Python and TypeScript count different Unicode separators as line breaks.
            line_breaks = r"\r\n?|\n" if suffix == ".py" else r"\r\n?|[\n\u2028\u2029]"
            lines = re.split(line_breaks, text)
            start, end = node["startLine"], node["endLine"]
            return {"path": path, "startLine": start, "endLine": end,
                    "text": "\n".join(lines[start - 1:end])}
