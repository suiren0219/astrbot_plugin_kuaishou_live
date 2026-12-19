import asyncio
import time
from unittest.mock import AsyncMock

import pytest


def make_service(modules, tmp_path, *, sender=None, notify_offline=True):
    client = AsyncMock()
    client.resolve.side_effect = lambda text: modules.kuaishou.Target("", "", text)
    service = modules.service.MonitorService(
        modules.monitor.Store(tmp_path / "state.json"),
        client,
        sender or AsyncMock(return_value=True),
        lambda _text: None,
        notify_offline=notify_offline,
    )
    service._pace = AsyncMock()
    return service


def test_baseline_change_retry_and_restart(plugin_modules, tmp_path):
    m = plugin_modules.monitor
    ks = plugin_modules.kuaishou

    async def run():
        sender = AsyncMock(side_effect=[False, True, True])
        service = make_service(plugin_modules, tmp_path, sender=sender)
        service.client.check.return_value = m.Snapshot("alice", False, "主播")
        channel, added, error = await service.subscribe("alice", "test:GroupMessage:1")
        assert added and not error and channel.stable is False
        await service.subscribe("alice", "test:GroupMessage:2")
        assert not service.store.outbox
        service.cache.clear()
        service.client.check.return_value = m.Snapshot("alice", True, "主播", "标题")
        await service.check_channel("alice")
        assert not service.store.outbox
        service.cache.clear()
        await service.check_channel("alice")
        assert len(service.store.outbox) == 1
        await service.flush()
        assert service.store.outbox[0].sessions == ["test:GroupMessage:1"]
        assert sender.call_count == 2
        restored = m.Store(service.store.path)
        restored.load()
        assert restored.channels["alice"].stable is True
        assert restored.outbox[0].attempts["test:GroupMessage:1"] == 1
        service.store.outbox[0].retry_at.clear()
        await service.flush()
        assert not service.store.outbox
        service.cache.clear()
        service.client.check.side_effect = ks.UnknownStatus("访问受限")
        await service.check_channel("alice")
        assert channel.stable is True and channel.failures == 1
        assert not service.store.outbox

    asyncio.run(run())


def test_query_never_advances_monitor_confirmation(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        m = plugin_modules.monitor
        service.store.subscribe("alice", "test:GroupMessage:1")
        channel = service.store.channels["alice"]
        channel.stable = False
        service.client.check.return_value = m.Snapshot("alice", True)
        await service.query("alice")
        await service.query("alice")
        assert channel.stable is False and channel.confirmations == 0
        assert service.client.check.await_count == 1

    asyncio.run(run())


def test_unknown_on_subscribe_saved_for_retry(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        service.client.check.side_effect = plugin_modules.kuaishou.UnknownStatus("结果码 2")
        channel, added, error = await service.subscribe("alice", "test:GroupMessage:1")
        assert added and "结果码 2" in error
        assert channel.stable is None and channel.retry_at > time.time()
        restored = plugin_modules.monitor.Store(service.store.path)
        restored.load()
        assert restored.channels["alice"].sessions == ["test:GroupMessage:1"]

    asyncio.run(run())


def test_new_state_replaces_stale_pending_notification(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path, notify_offline=False)
        m = plugin_modules.monitor
        service.store.subscribe("alice", "test:GroupMessage:1")
        service.store.channels["alice"].stable = True
        service.store.outbox.append(
            m.Notice("alice", True, "旧开播", ["test:GroupMessage:1"], time.time())
        )
        service.client.check.return_value = m.Snapshot("alice", False)
        for _ in range(3):
            service.cache.clear()
            await service.check_channel("alice")
        assert service.store.channels["alice"].stable is False
        assert not service.store.outbox

    asyncio.run(run())


def test_unsubscribe_clears_pending_and_corrupt_store_fails_closed(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        m = plugin_modules.monitor
        service.store.subscribe("alice", "test:GroupMessage:1")
        service.store.outbox.append(
            m.Notice("alice", True, "开播", ["test:GroupMessage:1"], time.time())
        )
        _, changed = await service.unsubscribe("alice", "test:GroupMessage:1")
        assert changed and not service.store.outbox and not service.store.channels
        service.store.path.write_text("broken", encoding="utf-8")
        with pytest.raises(ValueError):
            await service.start()
        assert service.task is None

    asyncio.run(run())


def test_failed_persistence_stops_monitor_and_retries_expire(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        m = plugin_modules.monitor
        service.store.subscribe("alice", "test:GroupMessage:1")
        service.store.outbox.append(m.Notice("alice", True, "旧通知", ["test:GroupMessage:1"], 1))
        await service.flush()
        service.send.assert_not_awaited()
        assert not service.store.outbox
        service.store.save = lambda: (_ for _ in ()).throw(OSError("disk full"))
        with pytest.raises(OSError):
            service._save()
        assert service.fatal
        with pytest.raises(RuntimeError):
            await service.query("alice")

    asyncio.run(run())


def test_lifecycle_stops_task_and_closes_client(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        await service.start()
        task = service.task
        await service.start()
        assert service.task is task
        await service.close()
        assert task.done() and service.task is None
        service.client.close.assert_awaited_once()

    asyncio.run(run())


def test_panel_follows_caches_and_marks_monitored(plugin_modules, tmp_path):
    async def run():
        service = make_service(plugin_modules, tmp_path)
        service.client.cookie = "synthetic-cookie"
        service.client.fetch_follows = AsyncMock(
            return_value={
                "account": {"uid": "me01", "name": "我"},
                "items": [
                    {"uid": "alice", "name": "A", "live": True, "title": ""},
                    {"uid": "bob", "name": "B", "live": False, "title": ""},
                ],
                "total": 2,
                "live": 1,
                "partial": False,
                "warning": "",
            }
        )
        service.store.subscribe("alice", "test:GroupMessage:1")
        first = await service.panel_follows()
        assert first["account"]["uid"] == "me01" and first["account"]["name"] == "我"
        assert first["items"][0]["monitored"] is True
        assert first["items"][0]["sessions"] == ["test:GroupMessage:1"]
        assert first["items"][1]["monitored"] is False and first["items"][1]["sessions"] == []
        await service.panel_follows()
        assert service.client.fetch_follows.await_count == 1
        await service.panel_follows(refresh=True)
        assert service.client.fetch_follows.await_count == 2
        service.apply_cookie("")
        assert service.account is None and service.follow_cache is None

    asyncio.run(run())


def test_panel_subscribe_many_adds_and_respects_limits(plugin_modules, tmp_path):
    async def run():
        m = plugin_modules.monitor
        service = make_service(plugin_modules, tmp_path)
        service.client.check.side_effect = lambda uid: m.Snapshot(uid, False, "主播")
        service.store.subscribe("alice", "test:GroupMessage:1")
        result = await service.panel_subscribe_many(["bob", "carol", "bob"], "test:GroupMessage:1")
        assert result["added"] == ["bob", "carol"] and result["existing"] == []
        assert result["errors"] == [] and result["unknown"] == []
        assert "carol" in service.store.channels
        again = await service.panel_subscribe_many(["alice", "bob"], "test:GroupMessage:1")
        assert again["added"] == [] and again["existing"] == ["alice", "bob"]
        with pytest.raises(ValueError):
            await service.panel_subscribe_many(["dave"], "test:GroupMessage:2")
        with pytest.raises(ValueError):
            await service.panel_subscribe_many([], "test:GroupMessage:1")
        with pytest.raises(ValueError):
            await service.panel_subscribe_many(["bad uid"], "test:GroupMessage:1")
        with pytest.raises(ValueError):
            await service.panel_subscribe_many(["a"] * 21, "test:GroupMessage:1")
        service.max_channels = 4
        limited = await service.panel_subscribe_many(["dave", "erin"], "test:GroupMessage:1")
        assert limited["added"] == ["dave"] and limited["errors"][0]["uid"] == "erin"
        service.max_channels = 10
        service.client.check.side_effect = plugin_modules.kuaishou.UnknownStatus("受限")
        service.cache.clear()
        unknown = await service.panel_subscribe_many(["frank"], "test:GroupMessage:1")
        assert unknown["added"] == ["frank"] and unknown["unknown"] == ["frank"]
        loaded = m.Store(service.store.path)
        loaded.load()
        assert loaded.channels["frank"].sessions == ["test:GroupMessage:1"]

    asyncio.run(run())
