import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

SESSION = "test:GroupMessage:1"
OTHER = "test:GroupMessage:2"


class Config(dict):
    def __init__(self):
        super().__init__(kuaishou_cookie="synthetic-cookie-do-not-return", request_timeout=15)
        self.saved = []
        self.fail = False

    def save_config(self):
        if self.fail:
            raise OSError("synthetic disk failure")
        self.saved.append(dict(self))


@pytest.fixture
def panel_fixture(plugin_modules, tmp_path):
    path = Path(__file__).resolve().parents[1] / "panel.py"
    spec = importlib.util.spec_from_file_location("ks_test_plugin.panel", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    store = plugin_modules.monitor.Store(tmp_path / "state.json")
    store.subscribe("alice", SESSION)
    store.channels["alice"].stable = False
    store.save()
    client = AsyncMock()
    client.cookie = "synthetic-cookie-do-not-return"
    client.resolve.side_effect = lambda text: plugin_modules.kuaishou.Target("", "", text)
    client.check.return_value = plugin_modules.monitor.Snapshot("bob", True, "主播", "标题")
    sender = AsyncMock(return_value=True)
    service = plugin_modules.service.MonitorService(store, client, sender, lambda _: None)
    service._pace = AsyncMock()
    plugin = types.SimpleNamespace(service=service, settings=Config(), admin_only=True)
    request = types.SimpleNamespace(
        username="dashboard-user",
        headers={"Content-Type": "application/json", "Host": "localhost:6185"},
        body=AsyncMock(return_value=b"{}"),
    )
    response_headers = []

    def json_response(data, status_code=200, headers=None):
        response_headers.append(headers)
        return data, status_code

    web = types.SimpleNamespace(request=request, json_response=json_response)
    panel = module.PanelAPI(plugin, web)
    return types.SimpleNamespace(
        panel=panel,
        module=module,
        plugin=plugin,
        service=service,
        request=request,
        sender=sender,
        response_headers=response_headers,
    )


async def post(f, endpoint, data, *, token=True):
    if token:
        response, status = await f.panel.dispatch("GET", "status")
        assert status == 200
        data = {**data, "csrf": response["csrf"]}
    f.request.body.return_value = json.dumps(data).encode()
    f.panel.last_action = 0
    return await f.panel.dispatch("POST", endpoint)


def test_status_masks_credentials_and_does_not_send(panel_fixture):
    async def run():
        f = panel_fixture
        data, code = await f.panel.dispatch("GET", "status")
        assert code == 200 and data["counts"]["channels"] == 1
        assert data["settings"]["cookie_configured"] is True
        assert "synthetic-cookie" not in json.dumps(data)
        assert "input_url" not in json.dumps(data) and "resolved_url" not in json.dumps(data)
        assert data["sessions"] == [SESSION]
        f.sender.assert_not_awaited()
        f.service.client.check.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("username", [None, "", 0])
def test_anonymous_denied_before_data_or_mutation(panel_fixture, username):
    async def run():
        f = panel_fixture
        f.request.username = username
        for method, endpoint in [("GET", "status"), ("POST", "subscribe"), ("POST", "settings")]:
            _, code = await f.panel.dispatch(method, endpoint)
            assert code == 401
        f.request.body.assert_not_awaited()
        assert set(f.service.store.channels) == {"alice"}

    asyncio.run(run())


def test_csrf_bound_to_user_and_cross_origin_rejected(panel_fixture):
    async def run():
        f = panel_fixture
        data, _ = await f.panel.dispatch("GET", "status")
        f.request.username = "other-user"
        _, code = await post(
            f, "remove", {"uid": "alice", "session": SESSION, "csrf": data["csrf"]}, token=False
        )
        assert code == 403
        f.request.username = "dashboard-user"
        f.request.headers["Origin"] = "https://untrusted.example"
        _, code = await post(f, "remove", {"uid": "alice", "session": SESSION})
        assert code == 403 and "alice" in f.service.store.channels
        f.request.headers["Origin"] = "http://localhost:6185"
        _, code = await post(f, "remove", {"uid": "alice", "session": SESSION})
        assert code == 200

    asyncio.run(run())


def test_subscribe_requires_registered_session_and_remove_is_scoped(panel_fixture):
    async def run():
        f = panel_fixture
        _, code = await post(f, "subscribe", {"target": "bob", "session": OTHER})
        assert code == 400
        f.service.client.resolve.assert_not_awaited()
        data, code = await post(f, "subscribe", {"target": "bob", "session": SESSION})
        assert code == 200 and data["added"] and "bob" in f.service.store.channels
        data, code = await post(f, "remove", {"uid": "bob", "session": OTHER})
        assert code == 200 and not data["removed"]
        assert f.service.store.channels["bob"].sessions == [SESSION]
        data, code = await post(f, "remove", {"uid": "bob", "session": SESSION})
        assert code == 200 and data["removed"]
        f.sender.assert_not_awaited()

    asyncio.run(run())


def test_settings_persist_keep_cookie_and_apply_runtime(panel_fixture):
    async def run():
        f = panel_fixture
        settings = f.panel.public_settings()
        body = {key: settings[key] for key in [*f.module.LIMITS, *f.module.BOOLEANS, "revision"]}
        body.update(check_interval=180, live_confirmations=3, notify_offline=False)
        data, code = await post(f, "settings", body)
        assert code == 200 and data["settings"]["check_interval"] == 180
        assert f.service.interval == 180 and f.service.live_checks == 3
        assert f.plugin.settings.saved[-1]["kuaishou_cookie"] == "synthetic-cookie-do-not-return"
        assert f.plugin.settings.saved[-1]["request_timeout"] == 15
        assert "synthetic-cookie" not in json.dumps(data)
        _, code = await post(f, "settings", body)
        assert code == 409
        assert len(f.plugin.settings.saved) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "changes",
    [
        {"check_interval": True},
        {"check_interval": 30},
        {"live_confirmations": 11},
        {"admin_only": "false"},
        {"max_channels": 0},
        {"kuaishou_cookie": "injected"},
    ],
)
def test_settings_reject_invalid_or_secret_fields(panel_fixture, changes):
    async def run():
        f = panel_fixture
        settings = f.panel.public_settings()
        body = {key: settings[key] for key in [*f.module.LIMITS, *f.module.BOOLEANS, "revision"]}
        _, code = await post(f, "settings", {**body, **changes})
        assert code == 400 and not f.plugin.settings.saved
        assert f.service.interval == 120

    asyncio.run(run())


def test_config_failure_does_not_change_live_settings(panel_fixture):
    async def run():
        f = panel_fixture
        settings = f.panel.public_settings()
        body = {key: settings[key] for key in [*f.module.LIMITS, *f.module.BOOLEANS, "revision"]}
        body["check_interval"] = 180
        f.plugin.settings.fail = True
        before = dict(f.plugin.settings)
        _, code = await post(f, "settings", body)
        assert code == 409 and f.service.interval == 120
        assert dict(f.plugin.settings) == before

    asyncio.run(run())


def test_state_save_failure_reports_committed_settings_and_paused_monitor(
    panel_fixture, plugin_modules, monkeypatch
):
    async def run():
        f = panel_fixture
        service = f.service
        service.store.outbox.append(
            plugin_modules.monitor.Notice("alice", False, "关播", [SESSION], 1)
        )
        service.store.save()
        original = service.store.path.read_bytes()
        settings = f.panel.public_settings()
        body = {key: settings[key] for key in [*f.module.LIMITS, *f.module.BOOLEANS, "revision"]}
        body.update(check_interval=180, notify_offline=False)

        def fail():
            raise OSError("disk failure with private details")

        monkeypatch.setattr(service.store, "save", fail)
        data, code = await post(f, "settings", body)
        assert code == 200 and data["ok"] is True
        assert data["paused"] is True and "已暂停" in data["warning"]
        assert data["settings"]["check_interval"] == service.interval == 180
        assert f.plugin.settings.saved[-1]["check_interval"] == 180
        assert service.fatal and not service.store.outbox
        assert service.store.path.read_bytes() == original
        assert "private details" not in json.dumps(data)
        f.sender.assert_not_awaited()

    asyncio.run(run())


def test_query_does_not_advance_confirmation_and_errors_are_generic(panel_fixture, plugin_modules):
    async def run():
        f = panel_fixture
        f.service.client.check.return_value = plugin_modules.monitor.Snapshot("alice", True)
        data, code = await post(f, "query", {"target": "alice"})
        assert code == 200 and data["live"] is True
        channel = f.service.store.channels["alice"]
        assert channel.stable is False and channel.confirmations == 0
        f.service.cache.clear()
        f.service.client.check.side_effect = plugin_modules.kuaishou.UnknownStatus(
            "synthetic-cookie-do-not-return"
        )
        data, code = await post(f, "query", {"target": "alice"})
        assert code == 422 and "synthetic-cookie" not in json.dumps(data)
        f.sender.assert_not_awaited()

    asyncio.run(run())


def test_bad_json_size_and_content_type_rejected(panel_fixture):
    async def run():
        f = panel_fixture
        await f.panel.dispatch("GET", "status")
        for raw in (b"[]", b"broken", b" " * (f.module.MAX_BODY + 1)):
            f.request.body.return_value = raw
            _, code = await f.panel.dispatch("POST", "query")
            assert code == 400
        f.request.headers["Content-Type"] = "text/plain"
        _, code = await post(f, "query", {"target": "alice"})
        assert code == 400

    asyncio.run(run())


def test_busy_and_stopped_protected(panel_fixture):
    async def run():
        f = panel_fixture
        f.panel.busy = True
        _, code = await post(f, "query", {"target": "alice"})
        assert code == 429
        f.plugin.service = None
        _, code = await f.panel.dispatch("GET", "status")
        assert code == 503

    asyncio.run(run())


def test_success_and_error_responses_disable_caching(panel_fixture):
    async def run():
        f = panel_fixture
        _, code = await f.panel.dispatch("GET", "status")
        assert code == 200
        f.request.username = None
        _, code = await f.panel.dispatch("GET", "status")
        assert code == 401
        f.request.username = "dashboard-user"
        _, code = await f.panel.dispatch("GET", "missing")
        assert code == 404
        _, code = await post(f, "query", {"target": "alice"}, token=False)
        assert code == 403
        f.panel.busy = True
        _, code = await post(f, "query", {"target": "alice"})
        assert code == 429
        f.plugin.service = None
        _, code = await f.panel.dispatch("GET", "status")
        assert code == 503
        assert all(headers["Cache-Control"] == "no-store" for headers in f.response_headers)
        assert all(headers["X-Content-Type-Options"] == "nosniff" for headers in f.response_headers)

    asyncio.run(run())
