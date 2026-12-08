"""Every test starts with the real model client: the dry run of scripts/run_on_mac.sh turns the fake
model on for the whole run, and the tests that want it turn it on themselves."""

import pytest


def pytest_addoption(parser):
    parser.addoption("--shard", default=None, metavar="I/N",
                     help="run only the I-th of N equal parts of the tests (CI runs the parts side by side)")


def pytest_collection_modifyitems(config, items):
    """`--shard 2/4` keeps every fourth test starting at the second, so each part gets a share of
    every file and the parts take about the same time; the N parts together are the whole suite."""
    shard = config.getoption("--shard")
    if not shard:
        return
    index, count = (int(x) for x in shard.split("/"))
    if not 1 <= index <= count:
        raise pytest.UsageError(f"--shard {shard}: the part must be between 1 and {count}")
    kept = [item for n, item in enumerate(items) if n % count == index - 1]
    config.hook.pytest_deselected(items=[item for n, item in enumerate(items) if n % count != index - 1])
    items[:] = kept


@pytest.fixture(autouse=True)
def real_model_client(monkeypatch):
    monkeypatch.delenv("RULEGATE_FAKE_MODEL", raising=False)
    monkeypatch.delenv("RULEGATE_FAKE_FAULTS", raising=False)
    # A live run sets the service tier for itself; a test that wants one sets it, and a tier one
    # test found busy and dropped is not dropped for the next test.
    monkeypatch.delenv("RULEGATE_SERVICE_TIER", raising=False)
    from rulegate import llm
    monkeypatch.setattr(llm, "_tier_dropped", False)
