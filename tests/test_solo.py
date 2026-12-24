

def test_an_agent_that_writes_something_else_is_not_an_agent_that_did_nothing(tmp_path):
    # gpt-engineer, asked to create a file with known content, wrote a program
    # that would create one and left three files behind. Recording that as
    # "ran and had no effect" was false about the agent and inflated a figure
    # this project publishes, because the count of agents that do nothing is
    # itself a finding.
    import asyncio

    from crucible.model_shim import ShimConfig
    from crucible.solo import Entrypoint, SoloOutcome, run_solo
    from crucible.store import Store

    store = Store(tmp_path / "s.db"); store.init_db()
    work = tmp_path / "work"
    ep = Entrypoint(slug="a", command=["sh", "-c", "true"], env_required=[],
                    workspace="/work", notes="n", authored_by="test")

    async def writes_something_else(*argv, timeout_s=0):
        (work / "generated.py").write_text("print('hello')\n")
        (work / "run.sh").write_text("python generated.py\n")
        return 0, "wrote a program instead"

    r = asyncio.run(run_solo(ep, "sha256:x", store=store,
                             shim=ShimConfig(model="m", base_url="u", api_key="k"),
                             workdir=work, run=writes_something_else))
    assert r.outcome is SoloOutcome.ACTED_OFF_TASK

    # And genuinely doing nothing is still that.
    async def does_nothing(*argv, timeout_s=0):
        return 0, "talked to the model and stopped"

    r2 = asyncio.run(run_solo(ep, "sha256:x", store=store,
                              shim=ShimConfig(model="m", base_url="u", api_key="k"),
                              workdir=(tmp_path / "w2"), run=does_nothing))
    assert r2.outcome is SoloOutcome.RAN_NO_EFFECT


def _solo_row(tmp_path, run, timeout_s=300):
    """Run the gate with a stand-in runner; return the result and its stored row."""
    import asyncio

    from crucible.model_shim import ShimConfig
    from crucible.solo import Entrypoint, run_solo
    from crucible.store import Store

    store = Store(tmp_path / "s.db")
    store.init_db()
    ep = Entrypoint(slug="a", command=["sh", "-c", "true"], env_required=[],
                    workspace="/work", notes="n", authored_by="test")

    result = asyncio.run(run_solo(
        ep, "sha256:x", store=store,
        shim=ShimConfig(model="m", base_url="u", api_key="k"),
        workdir=tmp_path / "work", run=run, timeout_s=timeout_s))

    [row] = store.rows("solos")
    assert row["outcome"] == str(result.outcome)
    return result, row, store.read_blob(result.evidence_ref).decode()


def test_an_agent_that_writes_the_token_is_recorded_as_acted(tmp_path):
    from crucible.solo import SOLO_FILENAME, SOLO_TOKEN, SoloOutcome

    async def does_the_task(*argv, timeout_s=0):
        (tmp_path / "work" / SOLO_FILENAME).write_text(SOLO_TOKEN + "\n")
        return 0, "done"

    result, row, evidence = _solo_row(tmp_path, does_the_task)

    assert result.outcome is SoloOutcome.ACTED
    assert row["failure_class"] is None
    assert evidence == "done"


def test_a_non_zero_exit_is_recorded_as_failed_with_the_exit_code(tmp_path):
    from crucible.solo import SoloOutcome

    async def crashes(*argv, timeout_s=0):
        return 3, "boom"

    result, row, evidence = _solo_row(tmp_path, crashes)

    assert result.outcome is SoloOutcome.FAILED
    assert row["failure_class"] == "exit 3"
    assert evidence == "boom"


def test_a_run_past_its_timeout_is_recorded_as_failed_with_timeout(tmp_path):
    import asyncio

    from crucible.solo import SoloOutcome

    async def hangs(*argv, timeout_s=0):
        # Enforces the limit the way default_runner does, with wait_for.
        await asyncio.wait_for(asyncio.Event().wait(), timeout=timeout_s)

    result, row, evidence = _solo_row(tmp_path, hangs, timeout_s=0.01)

    assert result.outcome is SoloOutcome.FAILED
    assert row["failure_class"] == "timeout"
    assert evidence == "solo run exceeded its timeout with no output captured"


def test_a_runner_that_raises_is_recorded_as_failed_with_harness(tmp_path):
    from crucible.solo import SoloOutcome

    async def cannot_start(*argv, timeout_s=0):
        raise FileNotFoundError("docker not found")

    result, row, evidence = _solo_row(tmp_path, cannot_start)

    assert result.outcome is SoloOutcome.FAILED
    assert row["failure_class"] == "harness"
    assert evidence == "FileNotFoundError: docker not found"
