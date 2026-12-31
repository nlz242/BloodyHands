"""A pull request is checked by the port's own workflow, so FreeHand's checks must never start for one."""
from pathlib import Path
import re

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def source(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def triggers(name):
    """The events a workflow starts on, read from its `on:` block."""
    header = source(name).split("\njobs:", 1)[0]
    block = re.search(r"(?ms)^on:\n(.*?)(?=^[^\s#]|\Z)", header)
    assert block, f"{name} does not say when it runs"
    return [line.strip()[:-1] for line in block.group(1).splitlines() if re.match(r"^  \S+:$", line)]


def test_freehands_checks_start_only_when_someone_asks_for_them():
    assert triggers("ci.yml") == ["workflow_dispatch", "workflow_call"]
    for name in ("release.yml", "desktop-release.yml"):
        assert "workflows/ci.yml" not in source(name), name


def test_every_pull_request_is_checked_by_the_port():
    assert {"push", "pull_request"} <= set(triggers("bloodyhands.yml"))
    assert "branches: [blood]" in source("bloodyhands.yml")


def test_both_platforms_build_the_app_test_it_and_compare_it_with_python():
    workflow = source("bloodyhands.yml")
    for job in ("linux", "windows"):
        section = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \S+:\n|\Z)", workflow).group(1)
        for command in ("blood check", "blood test", "blood build bloodyhands.main", "compare/compare.py",
                        "app/turn_test.py"):
            assert command in section, (job, command)
