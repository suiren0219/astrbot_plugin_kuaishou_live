import asyncio
import importlib.util
import logging
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def main_module(plugin_modules, monkeypatch, tmp_path):
    api = types.ModuleType("astrbot.api")
    api.AstrBotConfig = dict
    api.logger = logging.getLogger("ks-test")
    event_api = types.ModuleType("astrbot.api.event")

    class MessageChain:
        def message(self, text):
            self.text = text
            return self

    event_api.AstrMessageEvent = object
    event_api.MessageChain = MessageChain
    event_api.filter = types.SimpleNamespace(command=lambda *a, **kw: lambda f: f)
    star_api = types.ModuleType("astrbot.api.star")

    class Star:
        def __init__(self, context, config=None):
            self.context = context

    star_api.Star = Star
    star_api.Context = object
    star_api.StarTools = types.SimpleNamespace(get_data_dir=lambda name: tmp_path / name)
    web_api = types.ModuleType("astrbot.api.web")
    web_api.request = types.SimpleNamespace(username="dashboard-user", headers={})
    web_api.json_response = lambda data, status_code=200, headers=None: (data, status_code, headers)
    api.web = web_api
    for name, module in {
        "astrbot": types.ModuleType("astrbot"),
        "astrbot.api": api,
        "astrbot.api.event": event_api,
        "astrbot.api.star": star_api,
        "astrbot.api.web": web_api,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("ks_test_plugin.main", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class Event:
    def __init__(self, text, *, admin=True, session="test:GroupMessage:1"):
        self.message_str = text
        self.unified_msg_origin = session
        self.admin = admin
        self.stopped = False

    def stop_event(self):
        self.stopped = True

    def is_admin(self):
        return self.admin

    def plain_result(self, text):
        return text


async def replies(plugin, event):
    return [text async for text in plugin.kuaishou_live(event)]


def test_commands_enforce_admin_and_session_scope(main_module, plugin_modules, tmp_path):
    async def run():
        context = types.SimpleNamespace(send_message=AsyncMock(return_value=True))
        plugin = main_module.KuaishouLivePlugin(context)
        service = plugin_modules.service.MonitorService(
            plugin_modules.monitor.Store(tmp_path / "state.json"),
            AsyncMock(),
            plugin._send,
            lambda _text: None,
        )
        service._pace = AsyncMock()
        service.client.resolve.side_effect = lambda value: plugin_modules.kuaishou.Target(
            "", "", value
        )
        service.client.check.return_value = plugin_modules.monitor.Snapshot("alice", False)
        plugin.service = service
        denied = Event("/快手直播 订阅 alice", admin=False)
        assert "仅 AstrBot 管理员" in (await replies(plugin, denied))[0]
        assert denied.stopped and not service.store.channels
        added = await replies(plugin, Event("/快手直播 订阅 alice"))
        assert "已订阅当前会话" in added[0]
        own = await replies(plugin, Event("/kslive 列表"))
        other = await replies(plugin, Event("/kslive 列表", session="test:GroupMessage:2"))
        assert "alice" in own[0] and "尚未订阅" in other[0]
        await plugin._send("test:GroupMessage:1", "开播通知")
        assert context.send_message.await_args.args[1].text == "开播通知"
        cancelled = await replies(plugin, Event("/kslive 取消 alice"))
        assert "已取消当前会话" in cancelled[0]

    asyncio.run(run())


def test_lifecycle_and_help_do_not_require_network(main_module):
    async def run():
        plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace())
        await plugin.initialize()
        task = plugin.service.task
        result = await replies(plugin, Event("/kslive"))
        assert "快手直播监控" in result[0]
        await plugin.terminate()
        assert task.done() and plugin.service is None

    asyncio.run(run())


def test_query_unknown_is_reported_without_false_offline(main_module, plugin_modules):
    async def run():
        plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace())
        plugin.service = types.SimpleNamespace(
            query=AsyncMock(side_effect=plugin_modules.kuaishou.UnknownStatus("接口结果码 2"))
        )
        result = await replies(plugin, Event("/kslive 查询 alice"))
        assert "状态未知" in result[0]
        assert "未开播" not in result[0]

    asyncio.run(run())


def test_clear_is_admin_only_and_bound_to_current_session(main_module, plugin_modules, tmp_path):
    async def run():
        plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace())
        store = plugin_modules.monitor.Store(tmp_path / "state.json")
        store.subscribe("alice", "test:GroupMessage:1")
        store.subscribe("alice", "test:GroupMessage:2")
        store.save()
        plugin.service = plugin_modules.service.MonitorService(
            store, AsyncMock(), AsyncMock(), lambda _: None
        )
        denied = await replies(plugin, Event("/kslive 清空", admin=False))
        assert "管理员" in denied[0]
        assert len(store.channels["alice"].sessions) == 2
        cleared = await replies(plugin, Event("/kslive 清空"))
        assert "1 项订阅" in cleared[0]
        assert store.channels["alice"].sessions == ["test:GroupMessage:2"]
        invalid = await replies(plugin, Event("/kslive 列表", session="bare-group-id"))
        assert "操作已停止" in invalid[0]

    asyncio.run(run())


def test_invalid_admin_setting_does_not_disable_permission_check(main_module):
    for value in (None, 0, "false", ""):
        plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace(), {"admin_only": value})
        assert plugin.admin_only is True
    plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace(), {"admin_only": False})
    assert plugin.admin_only is False


def test_web_api_registration_and_shutdown_responses(main_module):
    async def run():
        routes = {}

        def register(path, handler, methods, description):
            assert description
            routes[path, methods[0]] = handler

        plugin = main_module.KuaishouLivePlugin(types.SimpleNamespace(register_web_api=register))
        prefix = f"/{main_module.PLUGIN_NAME}/"
        assert set(routes) == {
            (prefix + "status", "GET"),
            *(
                (prefix + name, "POST")
                for name in (
                    "subscribe",
                    "subscribe_many",
                    "remove",
                    "query",
                    "settings",
                    "account",
                    "follows",
                )
            ),
        }
        for handler in routes.values():
            data, code, headers = await handler()
            assert code == 503 and "error" in data
            assert headers["Cache-Control"] == "no-store"
        await plugin.initialize()
        panel, service = plugin.panel, plugin.service
        try:
            data, code, headers = await routes[prefix + "status", "GET"]()
            assert code == 200 and data["csrf"]
            assert headers["Cache-Control"] == "no-store"
            assert panel.tokens
        finally:
            await plugin.terminate()
        assert plugin.panel is None and plugin.service is None
        assert not panel.tokens and service.stopping
        for handler in routes.values():
            data, code, headers = await handler()
            assert code == 503 and "error" in data
            assert headers["Cache-Control"] == "no-store"

    asyncio.run(run())
