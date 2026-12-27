"""Успешная прошлая сборка не делает новую неудачную попытку зелёной."""
import pytest

from portal.config import StandConfig
from portal.stands import _health


@pytest.mark.parametrize("state,expected", [
    ("ready", "ok"), ("failed", "broken"), ("waiting", "unknown"),
    ("building", "unknown"), ("checking", "unknown"), ("stopped", "unknown"),
])
def test_old_successful_build_checks_do_not_hide_current_stand_state(state, expected):
    info = {"build_id": "previous-successful-build", "health": [{"name": "smoke", "ok": True}]}
    stand = StandConfig(name="stable-id", title="Feature", source="database", state=state, build_info=info)
    health = _health(stand, info)
    assert health.state == expected
    if state == "failed":
        assert health.reasons == ["последняя сборка завершилась ошибкой или была отменена"]


def test_one_module_down_does_not_hide_available_services():
    stand = StandConfig(name="dev", title="Development")
    info = {"components": [{"name": "orders"}, {"name": "users"}], "health": [
        {"name": "контейнер orders", "ok": False, "detail": "stopped"},
        {"name": "orders: API", "ok": False, "detail": "HTTP 503"},
        {"name": "users: API", "ok": True},
        {"name": "Открытие формы", "component": "web", "ok": True},
    ]}
    result = _health(stand, info)
    assert result.state == "limited"
    assert result.reasons == ["контейнер orders: stopped", "orders: API: HTTP 503"]
    assert [c.component for c in result.checks] == ["orders", "orders", "users", "web"]
    info["health"].append({"name": "storage", "ok": False})
    assert _health(stand, info).state == "broken"
    info["health"] = info["health"][:2]
    assert _health(stand, info).state == "broken"


@pytest.mark.parametrize("ok", [True, False])
def test_only_current_deployment_checks_count(ok):
    stand = StandConfig(name="dev", title="Development")
    info = {"deployed": "2026-11-02T12:00:00Z", "checked": "2026-11-02T11:59:00Z",
            "health": [{"name": "API", "ok": ok}]}
    assert _health(stand, info).state == "unknown"
    assert not _health(stand, info).checks
