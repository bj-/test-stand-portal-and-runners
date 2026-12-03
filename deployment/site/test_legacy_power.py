import json

import pytest

import legacy_power as power


PROJECT = "legacy-one"
DB, APP, INIT = "1" * 64, "2" * 64, "3" * 64


def test_pause_and_resume_scope_to_existing_compose_services(monkeypatch, tmp_path):
    statuses = {DB: "running", APP: "running", INIT: "exited"}
    calls = []

    def run(_, *args):
        calls.append(args)
        if args[0] == "ps":
            assert args[-1] == f"label=com.docker.compose.project={PROJECT}"
            return "\n".join(statuses)
        if args[1] == "inspect":
            return "\n".join(f"{ident} {PROJECT} {str(ident == INIT).lower()} {statuses[ident]}" for ident in args[4:])
        assert args[0] == "container" and set(args[2:]) == {DB, APP}
        for ident in args[2:]:
            statuses[ident] = {"pause": "paused", "unpause": "running"}[args[1]]

    monkeypatch.setattr(power, "_run", run)
    file = tmp_path / "power.json"
    assert power.publish(file, ["docker"], PROJECT) == "ready"
    power.change(["docker"], PROJECT, "pause")
    assert power.publish(file, ["docker"], PROJECT) == "paused"
    assert json.loads(file.read_text())["state"] == "paused"
    power.change(["docker"], PROJECT, "pause")  # No second pause for already paused containers.
    power.change(["docker"], PROJECT, "resume")
    assert power.publish(file, ["docker"], PROJECT) == "ready"
    assert [args[1] for args in calls if args[0] == "container" and args[1] != "inspect"] == ["pause", "unpause"]


def test_wrong_project_or_partial_inspection_is_not_controllable(monkeypatch, tmp_path):
    monkeypatch.setattr(power, "_run", lambda _, *args: DB if args[0] == "ps" else f"{DB} wrong false running")
    file = tmp_path / "power.json"
    assert power.publish(file, ["docker"], PROJECT) is None
    with pytest.raises(power.PowerError, match="принадлежность"):
        power.change(["docker"], PROJECT, "pause")


@pytest.mark.parametrize("items,expected", [
    ({}, None), ({APP: "exited", DB: "created"}, "stopped"), ({APP: "running", DB: "exited"}, None),
])
def test_missing_or_mixed_is_not_mistaken_for_stopped(items, expected):
    assert power.state(items) == expected
