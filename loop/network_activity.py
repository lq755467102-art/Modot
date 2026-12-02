"""Publish transport observations from Agent tools, alongside their action receipts."""

from contextlib import contextmanager
from urllib.error import HTTPError

from . import workbench as W
from .session import Session
from .tools import current_call


@contextmanager
def observe(kind, host, operation):
    """Only a concrete transport entry point calls this, after its policy checks."""
    source = current_call() or {}
    session = None
    if source.get('sessionId') and source.get('runId') and source.get('actionId'):
        directory = W.P.data_root() / 'runs' / source['sessionId']
        if directory.is_dir():
            try:
                session = Session(directory)
            except (OSError, RuntimeError):
                pass
    facts = dict(networkKind=kind, networkHost=host, networkOperation=operation)

    def record(state, **fields):
        if session is not None:
            facts.update(fields)
            try:
                session.emit('network_activity', action_id=source['actionId'], tool=source.get('tool'),
                             run_id=source['runId'], role=source.get('role', 'executor'),
                             networkState=state, **facts)
            except (OSError, RuntimeError):
                pass

    record('connecting')
    try:
        yield record
    except GeneratorExit:
        record('interrupted')
        raise
    except Exception as error:
        fields = dict(networkCode=error.code if isinstance(error, W.Problem) else type(error).__name__)
        if isinstance(error, HTTPError):
            fields['httpStatus'] = error.code
        record('failed', **fields)
        raise
