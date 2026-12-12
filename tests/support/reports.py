"""Shared snapshot owners, alarm events and PDF readback for report tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtPdf import QPdfDocument

from capsule_vision.application import ProductionApplication
from capsule_vision.application.account_maintenance import initialize_administrator
from capsule_vision.application.alarm_records import AlarmEvent, AlarmQuery
from capsule_vision.application.history import ProductionHistory
from capsule_vision.application.identity import LocalIdentity
from capsule_vision.application.identity_models import Role
from tests.support.application import WAIT, FakeSession, close
from tests.support.startup import TEST_PASSWORD

STAMP = 1_800_000_000


@pytest.fixture
def owners(
    tmp_path: Path,
) -> Iterator[tuple[ProductionApplication, LocalIdentity, ProductionHistory]]:
    initialize_administrator(tmp_path / "security.sqlite3", "Admin", TEST_PASSWORD)
    identity = LocalIdentity(tmp_path / "security.sqlite3")
    identity.login("Admin", TEST_PASSWORD).result(WAIT)

    def authorize(revision: int | None) -> int:
        with identity.admission(Role.OPERATOR, revision) as actor:
            return actor.revision

    history = ProductionHistory(
        tmp_path / "history.sqlite3", clock=lambda: STAMP, alarm_access=authorize
    )
    app = ProductionApplication(
        lambda _p, _g: FakeSession(), identity=identity, history=history
    )
    try:
        yield app, identity, history
    finally:
        close(app)


def event(n: int = 0) -> AlarmEvent:
    return AlarmEvent(
        STAMP + n,
        f"signal-{n}",
        "activated",
        "equipment",
        "气压低",
        "Low air pressure",
        "fins_tcp://127.0.0.1:9600",
        1,
        18,
        5,
        "definition/1 " + "a" * 64,
        None,
        None,
    )


def offer(history: ProductionHistory, events: list[AlarmEvent]) -> None:
    for i in range(0, len(events), 16):
        history.offer_alarms(tuple(events[i : i + 16]))
        history.alarm_page(AlarmQuery()).result(WAIT)


def pdf_text(path: Path) -> str:
    document = QPdfDocument()
    assert document.load(str(path)) == QPdfDocument.Error.None_
    assert document.pageCount() > 0
    try:
        return "\n".join(
            document.getAllText(i).text() for i in range(document.pageCount())
        )
    finally:
        document.close()
