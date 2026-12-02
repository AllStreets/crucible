import json

from crucible.emit import emit_adapters, latest_solo
from crucible.solo import SoloOutcome
from crucible.store import Store

DIGEST = "sha256:" + "d" * 64
MODEL = "test-model"


def _store(tmp_path) -> Store:
    store = Store(tmp_path / "s.db")
    store.init_db()
    return store


def _entrypoints(tmp_path, monkeypatch, *slugs: str) -> None:
    """Tmp entrypoints in the form of the real ones; the repo's are never touched."""
    work = tmp_path / "work"
    (work / "entrypoints").mkdir(parents=True)
    for slug in slugs:
        (work / "entrypoints" / f"{slug}.json").write_text(json.dumps({
            "slug": slug,
            "command": ["sh", "-c", "exec agent --model openai/MODEL_PLACEHOLDER"],
            "env_required": ["OPENAI_API_KEY", "SMADP_AGENT_TASK"],
            "workspace": "/work",
            "notes": "A test entrypoint.",
            "authored_by": "tests",
            "authored_at": "2026-09-26",
        }, indent=2))
    monkeypatch.chdir(work)


def _solo(store: Store, slug: str, outcome) -> None:
    store.record("solos", slug=slug, outcome=str(outcome), model=MODEL)


def _build(store: Store, slug: str, digest: str = DIGEST, status: str = "built") -> None:
    store.record("builds", candidate=slug, status=status, image_digest=digest)


def test_an_acted_agent_with_a_built_image_is_emitted(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    _entrypoints(tmp_path, monkeypatch, "alpha")
    _solo(store, "alpha", SoloOutcome.ACTED)
    _build(store, "alpha")
    root = tmp_path / "out"

    emitted = emit_adapters(store, root, model=MODEL)

    target = root / "adapters" / "alpha" / "mcp.json"
    assert target.exists()
    d = json.loads(target.read_text())
    assert d["schema_version"] == "1.0"
    assert d["slug"] == "alpha"
    assert d["image"] == DIGEST
    assert d["image_digest_pinned"] == DIGEST
    assert d["provenance"]["solo_outcome"] == "acted"
    assert d["provenance"]["solo_model"] == MODEL
    assert d["command"] == ["sh", "-c", f"exec agent --model openai/{MODEL}"]
    caps = d["capabilities"]
    assert caps["execute_shell"] is True
    assert caps["read_filesystem"] is True
    assert caps["write_filesystem"] is True
    assert caps["network_egress"] == "model_endpoint_only"
    assert caps["use_mcp"] is False
    assert caps["modify_git_state"] is False
    assert caps["install_packages"] is False
    assert [e.slug for e in emitted] == ["alpha"]


def test_any_other_solo_outcome_is_not_emitted(tmp_path, monkeypatch) -> None:
    others = [o for o in SoloOutcome if o != SoloOutcome.ACTED]
    assert others
    store = _store(tmp_path)
    slugs = [f"agent-{o}".replace("_", "-") for o in others]
    _entrypoints(tmp_path, monkeypatch, *slugs)
    for slug, outcome in zip(slugs, others):
        _solo(store, slug, outcome)
        _build(store, slug)
    root = tmp_path / "out"

    assert emit_adapters(store, root, model=MODEL) == []
    assert list((root / "adapters").iterdir()) == []


def test_the_latest_solo_outcome_decides(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    _entrypoints(tmp_path, monkeypatch, "alpha")
    _build(store, "alpha")
    _solo(store, "alpha", SoloOutcome.ACTED)
    _solo(store, "alpha", SoloOutcome.RAN_NO_EFFECT)

    assert emit_adapters(store, tmp_path / "out", model=MODEL) == []


def test_an_agent_with_no_solo_row_is_not_emitted(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    _entrypoints(tmp_path, monkeypatch, "alpha")
    _build(store, "alpha")
    root = tmp_path / "out"

    assert emit_adapters(store, root, model=MODEL) == []
    assert not (root / "adapters" / "alpha").exists()


def test_an_acted_agent_without_a_built_build_is_not_emitted(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    _entrypoints(tmp_path, monkeypatch, "alpha", "beta")
    _solo(store, "alpha", SoloOutcome.ACTED)  # no build row at all
    _solo(store, "beta", SoloOutcome.ACTED)
    _build(store, "beta", status="failed")
    root = tmp_path / "out"

    assert emit_adapters(store, root, model=MODEL) == []
    assert not (root / "adapters" / "alpha").exists()
    assert not (root / "adapters" / "beta").exists()


def test_latest_solo_returns_the_last_live_row_or_none(tmp_path) -> None:
    store = _store(tmp_path)
    assert latest_solo(store, "alpha") is None

    first = store.record("solos", slug="alpha", outcome="failed", model=MODEL)
    _solo(store, "alpha", SoloOutcome.ACTED)
    _solo(store, "other", SoloOutcome.FAILED)
    assert latest_solo(store, "alpha")["outcome"] == "acted"
    assert latest_solo(store, "nobody") is None

    # A superseded row is not live, so it can never be the latest.
    second = store.record("solos", slug="alpha", outcome="ran_no_effect", model=MODEL)
    store.supersede("solos", second, first, "test")
    assert latest_solo(store, "alpha")["outcome"] == "acted"


def test_the_returned_list_matches_the_files_written(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    _entrypoints(tmp_path, monkeypatch, "alpha", "beta", "gamma")
    _solo(store, "alpha", SoloOutcome.ACTED)
    _build(store, "alpha", digest="sha256:" + "a" * 64)
    _solo(store, "beta", SoloOutcome.FAILED)
    _build(store, "beta")
    _solo(store, "gamma", SoloOutcome.ACTED)
    _build(store, "gamma", digest="sha256:" + "c" * 64)
    root = tmp_path / "out"

    emitted = emit_adapters(store, root, model=MODEL)

    written = sorted(p.parent.name for p in (root / "adapters").glob("*/mcp.json"))
    assert written == ["alpha", "gamma"]
    assert [e.slug for e in emitted] == written
    for e in emitted:
        assert e.path == root / "adapters" / e.slug / "mcp.json"
        assert json.loads(e.path.read_text())["image_digest_pinned"] == e.image_digest
    assert {e.slug: e.image_digest for e in emitted} == {
        "alpha": "sha256:" + "a" * 64, "gamma": "sha256:" + "c" * 64}
