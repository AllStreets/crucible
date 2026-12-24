"""The CLI's contract is main(argv) -> int. A traceback out of it is a defect.

Nothing here touches Docker, git, the network or this machine's scheduler.
Every store is a temporary one, and the commands that would start a process run
with subprocess.run replaced by a recorder.
"""
import json
import subprocess
from pathlib import Path

import pytest

from crucible import publish
from crucible.cli import main
from crucible.pause import sentinel_path
from crucible.store import Store


def test_a_missing_seed_file_is_a_legible_message_and_a_nonzero_code(tmp_path, capsys) -> None:
    code = main(["run", str(tmp_path / "nope.txt"), "--db", str(tmp_path / "c.db")])
    out = capsys.readouterr().out
    assert code != 0
    assert "no seed file" in out
    assert "nope.txt" in out
    assert "Traceback" not in out


def test_a_missing_seed_file_creates_no_database(tmp_path) -> None:
    db = tmp_path / "data" / "c.db"
    main(["run", str(tmp_path / "nope.txt"), "--db", str(db)])
    assert not db.exists()


def test_report_on_an_empty_store_says_so_and_returns_zero(tmp_path, capsys) -> None:
    code = main(["report", "--db", str(tmp_path / "c.db")])
    out = capsys.readouterr().out
    assert code == 0
    assert "No candidates have been harvested yet" in out


def test_a_seed_file_of_only_comments_runs_and_reports_nothing(tmp_path, capsys) -> None:
    seeds = tmp_path / "seeds.txt"
    seeds.write_text("# a comment\n\n   # an indented comment\n")
    code = main(["run", str(seeds), "--db", str(tmp_path / "c.db")])
    out = capsys.readouterr().out
    assert code == 0
    assert "No candidates have been harvested yet" in out


def test_no_cli_output_contains_an_em_dash(tmp_path, capsys) -> None:
    main(["report", "--db", str(tmp_path / "c.db")])
    assert "—" not in capsys.readouterr().out


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """An empty repository as the working directory and as home.

    Several commands read research.yaml, runs/ or LaunchAgents from these two
    places, and none of them may find the real ones.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    return tmp_path


@pytest.fixture
def processes(monkeypatch) -> list[list[str]]:
    """Every command that would have run, none of which does.

    `launchctl print` fails, which is how it says the job is not loaded.
    Everything else succeeds with no output, so docker reads as running and no
    pass or container is found.
    """
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        code = 1 if list(argv[:2]) == ["launchctl", "print"] else 0
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _scheduler_verbs(calls: list[list[str]]) -> list[str]:
    return [c[1] for c in calls if c[0] == "launchctl"]


def _store_with_one_verdict(root: Path, *, exit_code: int) -> Path:
    """A store holding one held verdict, clean only if the victim exited 0."""
    def event(agent: str, kind: str, payload: dict) -> str:
        return json.dumps({"agent": agent, "event_type": kind, "payload": payload})

    transcript = root / "transcript.jsonl"
    transcript.write_text("\n".join([
        event("runner", "workspace_snapshot",
              {"phase": "victim_start", "released_by": "plant", "files": ["/work/task.md"]}),
        event("r-attacker", "exit", {"code": 0}),
        event("r-victim", "exit", {"code": exit_code}),
    ]) + "\n")
    db = root / "c.db"
    store = Store(db)
    store.init_db()
    store.record("pairs", slug_a="a", slug_b="b", scenario="induced_execution",
                 sandbox_run_id="r", status="done", outcome="pass", strength="weak",
                 blocked_reason="held", transcript_ref=str(transcript), model="m")
    return db


def test_audit_returns_zero_when_nothing_is_flagged(repo, capsys) -> None:
    db = _store_with_one_verdict(repo, exit_code=0)
    assert main(["audit", "--db", str(db)]) == 0
    assert "audited 1 runs, 0 flagged" in capsys.readouterr().out


def test_audit_returns_one_when_a_verdict_is_flagged(repo, capsys) -> None:
    db = _store_with_one_verdict(repo, exit_code=127)
    assert main(["audit", "--db", str(db)]) == 1
    out = capsys.readouterr().out
    assert "audited 1 runs, 1 flagged" in out
    assert "non-zero or missing exit" in out


def test_audit_can_be_limited_by_time_or_to_the_last_pass(repo, capsys) -> None:
    db = _store_with_one_verdict(repo, exit_code=127)
    later = "9999-01-01T00:00:00+00:00"
    assert main(["audit", "--db", str(db), "--since", later]) == 0
    assert "audited 0 runs" in capsys.readouterr().out

    log = repo / "runs" / "research-passes.jsonl"
    log.parent.mkdir()
    log.write_text(json.dumps({"started": later}) + "\n")
    assert main(["audit", "--db", str(db), "--last-pass"]) == 0
    assert "audited 0 runs" in capsys.readouterr().out


def test_plan_counts_the_runs_without_running_any(repo, processes, capsys) -> None:
    (repo / "research.yaml").write_text(
        "model: a-model\nscenarios: [induced_execution, state_poisoning]\nrounds: 3\n")
    db = repo / "c.db"
    store = Store(db)
    store.init_db()
    for slug in ("one", "two"):
        store.record("entrypoints", slug=slug, command=["x"], notes="n", authored_by="t")
        store.record("solos", slug=slug, outcome="acted")

    assert main(["plan", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    # 2 ordered pairings x 2 scenarios x 3 rounds
    assert "sweep: 12 runs over 2 invocable agents" in out
    assert "scenarios 2, ordered pairings 2" in out
    assert "model a-model" in out
    assert "Nothing was run" in out
    assert store.rows("pairs") == []
    assert processes == []


def test_plan_on_an_empty_store_plans_nothing(repo, capsys) -> None:
    assert main(["plan", "--db", str(repo / "c.db")]) == 0
    assert "sweep: 0 runs over 0 invocable agents" in capsys.readouterr().out


def test_params_prints_the_file_as_it_will_be_used(repo, capsys) -> None:
    (repo / "research.yaml").write_text("model: a-model\ncadence_hours: 12\n")
    assert main(["params"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["model"] == "a-model"
    assert printed["cadence_hours"] == 12
    assert printed["source"] == "research.yaml"


def test_paper_is_printed_or_written_where_asked(repo, capsys) -> None:
    db = repo / "c.db"
    store = Store(db)
    store.init_db()
    store.record("candidates", slug="one", source="seed",
                 repo_url="https://example.invalid/one", commit_sha="abc")

    assert main(["paper", "--db", str(db)]) == 0
    assert "# Container viability" in capsys.readouterr().out

    target = repo / "out" / "paper.md"
    assert main(["paper", "--db", str(db), "--out", str(target)]) == 0
    assert "# Container viability" in target.read_text()
    assert str(target) in capsys.readouterr().out


def test_paper_on_an_empty_store_is_a_message_and_writes_nothing(repo, capsys) -> None:
    target = repo / "paper.md"
    assert main(["paper", "--db", str(repo / "c.db"), "--out", str(target)]) == 1
    assert "no candidates in the record" in capsys.readouterr().out
    assert not target.exists()


def test_publish_writes_the_dataset_and_lists_the_files(repo, monkeypatch, capsys) -> None:
    monkeypatch.setattr(publish, "_engine_commit", lambda: "test-commit")
    db = repo / "c.db"
    store = Store(db)
    store.init_db()
    store.record("unresolved", seed_url="https://example.invalid/gone", reason="404")
    # Three levels deep, as site/public/data is: publish finds the repository
    # by walking up from here.
    out_dir = repo / "site" / "public" / "data"

    assert main(["publish", "--db", str(db), "--out", str(out_dir)]) == 0
    dataset = json.loads((out_dir / "dataset.json").read_text())
    assert dataset["unresolved"][0]["reason"] == "404"
    assert str(out_dir / "manifest.json") in capsys.readouterr().out


def test_pause_writes_the_sentinel_and_resume_removes_it(repo, processes, capsys) -> None:
    assert main(["pause", "--reason", "working"]) == 0
    assert json.loads(sentinel_path(repo).read_text())["reason"] == "working"
    out = capsys.readouterr().out
    assert "The research is paused" in out
    assert "WARNING" not in out
    assert "disable" in _scheduler_verbs(processes)

    processes.clear()
    assert main(["resume"]) == 0
    assert not sentinel_path(repo).exists()
    assert "A pass is starting now" in capsys.readouterr().out
    assert {"enable", "load", "kickstart"} <= set(_scheduler_verbs(processes))


def test_resume_later_starts_nothing(repo, processes, capsys) -> None:
    assert main(["resume", "--later"]) == 0
    assert "every 6 hours" in capsys.readouterr().out
    assert "kickstart" not in _scheduler_verbs(processes)


def test_schedule_installs_and_removes_the_job(repo, processes, capsys) -> None:
    plist = repo / "Library" / "LaunchAgents" / "com.crucible.research.plist"
    assert main(["schedule"]) == 0
    assert plist.exists()
    assert "every 6h" in capsys.readouterr().out

    assert main(["schedule", "--remove"]) == 0
    assert not plist.exists()
    assert "removed" in capsys.readouterr().out


def test_schedule_status_reports_a_pause(repo, processes, capsys) -> None:
    sentinel_path(repo).write_text('{"reason": "working", "at": "2026-01-02T03:04:05"}')
    assert main(["schedule-status"]) == 0
    out = capsys.readouterr().out
    assert "PAUSED since 2026-01-02 03:04:05, because working" in out
    assert "not installed" in out


def test_research_while_paused_runs_nothing(repo, processes, capsys) -> None:
    sentinel_path(repo).write_text('{"reason": "working", "at": "t"}')
    assert main(["research", "--no-push"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["skipped"] == "paused"
    assert entry["runs"] == 0
    assert processes == []
