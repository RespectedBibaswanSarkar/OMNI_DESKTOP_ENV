from __future__ import annotations

import time

from omni.desktop.apps import AppEntry, AppIndex
from omni.orchestrator.appmap import AppMapper, AppOutcomeStore


def _fake_index(entries: list[AppEntry]) -> AppIndex:
    idx = AppIndex.__new__(AppIndex)
    idx._entries = entries
    idx._loaded_at = time.monotonic()
    idx.ttl = 3600.0
    idx.mime_default = None
    idx.embedder = None
    idx.desktop_dirs = []
    return idx


def test_explicit_app_type_uses_app_index_resolve(tmp_path):
    entries = [
        AppEntry("firefox.desktop", "Firefox", "firefox %u", categories=("WebBrowser",)),
        AppEntry("code.desktop", "VS Code", "code %F", categories=("IDE",)),
    ]
    mapper = AppMapper(_fake_index(entries), store=AppOutcomeStore(tmp_path / "app.db"))
    res = mapper.map_task("open my browser", task_kind="web")
    assert res.desktop_id == "firefox.desktop"
    assert res.needs_user is False
    assert res.confidence >= 0.9


def test_scoring_and_outcome_persistence(tmp_path):
    entries = [
        AppEntry("obsidian.desktop", "Obsidian", "obsidian", keywords=("notes", "markdown")),
        AppEntry("writer.desktop", "LibreOffice Writer", "libreoffice --writer", keywords=("document", "notes")),
    ]
    db = tmp_path / "app.db"
    store = AppOutcomeStore(db)
    mapper = AppMapper(_fake_index(entries), store=store)

    # Record successes for obsidian and failures for writer
    for _ in range(5):
        mapper.record_outcome("gen", "obsidian.desktop", True)
        mapper.record_outcome("gen", "writer.desktop", False)

    # Re-open store from disk to verify persistence
    mapper2 = AppMapper(_fake_index(entries), store=AppOutcomeStore(db))
    res = mapper2.map_task("take markdown notes", task_kind="gen", running_apps=["obsidian"])
    assert res.desktop_id == "obsidian.desktop"
    assert res.needs_user is False


def test_close_margin_triggers_needs_user_and_thompson_when_reversible(tmp_path):
    entries = [
        AppEntry("appA.desktop", "Alpha Notes", "alpha"),
        AppEntry("appB.desktop", "Beta Notes", "beta"),
    ]
    mapper = AppMapper(_fake_index(entries), store=AppOutcomeStore(tmp_path / "app.db"))
    res = mapper.map_task("write notes", task_kind="ui", reversible=True)
    assert res.needs_user is True
    assert res.desktop_id in {"appA.desktop", "appB.desktop"}

    res_irrev = mapper.map_task("write notes", task_kind="ui", reversible=False)
    assert res_irrev.needs_user is True
    assert "needs user choice" in res_irrev.reason


def test_uses_multimodel_embed_when_available(tmp_path):
    class FakeMM:
        def embed(self, texts):
            # Query + 2 apps: app2 aligns with query
            return [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]]

    entries = [
        AppEntry("a.desktop", "App A", "a"),
        AppEntry("b.desktop", "App B", "b"),
    ]
    mapper = AppMapper(_fake_index(entries), multimodel=FakeMM(), store=AppOutcomeStore(tmp_path / "app.db"))
    res = mapper.map_task("do custom thing", task_kind="ui")
    assert res.desktop_id == "b.desktop"
