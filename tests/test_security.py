import asyncio
import copy
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from unittest.mock import AsyncMock

import aiohttp
import pytest

SESSION = "test:GroupMessage:1"
OTHER = "test:FriendMessage:2"


def seeded_store(modules, tmp_path):
    store = modules.monitor.Store(tmp_path / "subscriptions.json")
    store.subscribe("alice", SESSION)
    store.save()
    return store


def test_replace_failure_preserves_primary_and_previous_backup(
    plugin_modules, tmp_path, monkeypatch
):
    m = plugin_modules.monitor
    store = seeded_store(plugin_modules, tmp_path)
    original = store.path.read_bytes()
    store.channels["alice"].name = "更新"
    replace = os.replace

    def interrupt(source, target):
        if Path(target) == store.path:
            raise OSError("模拟主文件替换失败")
        return replace(source, target)

    monkeypatch.setattr(m.os, "replace", interrupt)
    with pytest.raises(OSError):
        store.save()
    assert store.path.read_bytes() == original
    assert json.loads(store.backup_path.read_bytes()) == json.loads(original)
    assert list(tmp_path.glob(".subscriptions-*.tmp")) == []
    restored = m.Store(store.path)
    restored.load()
    assert restored.channels["alice"].name == ""


def test_external_change_and_deletion_never_overwritten(plugin_modules, tmp_path):
    store = seeded_store(plugin_modules, tmp_path)
    store.path.write_bytes(b"externally changed")
    with pytest.raises(ValueError):
        store.save()
    assert store.path.read_bytes() == b"externally changed"
    store.path.unlink()
    with pytest.raises(ValueError):
        store.save()
    assert not store.path.exists()


def test_subscriptions_do_not_persist_share_tokens_or_cookie(plugin_modules, tmp_path):
    m = plugin_modules.monitor
    channel = asdict(m.Channel("alice", sessions=[SESSION]))
    channel["input_url"] = "https://v.kuaishou.com/share?token=synthetic-sensitive"
    channel["resolved_url"] = "https://live.kuaishou.com/u/alice?share_id=tracking"
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps({"version": 1, "channels": {"alice": channel}, "outbox": []}))
    store = m.Store(path)
    store.load()
    store.save()
    for item in (store.path, store.backup_path):
        content = item.read_text(encoding="utf-8")
        assert "synthetic-sensitive" not in content and "tracking" not in content
        assert "input_url" not in content and "resolved_url" not in content
        assert "Cookie" not in content


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["channels"]["alice"].update(stable="false"),
        lambda d: d["channels"]["alice"].update(failures=True),
        lambda d: d["channels"]["alice"].update(retry_at=float("nan")),
        lambda d: d["channels"]["alice"].update(sessions=["123456"]),
        lambda d: d["channels"]["alice"].update(sessions=[SESSION, SESSION]),
        lambda d: d["channels"]["alice"].update(uid="bob"),
        lambda d: d["outbox"][0].update(sessions=[OTHER]),
        lambda d: d["outbox"][0].update(attempts={SESSION: 10**20}),
        lambda d: d["outbox"][0].update(created_at=float("inf")),
        lambda d: d["outbox"][0].update(uid="bob"),
        lambda d: d.update(version=True),
    ],
)
def test_corrupt_data_and_unsubscribed_notice_target_rejected(plugin_modules, tmp_path, mutate):
    m = plugin_modules.monitor
    base = {
        "version": 1,
        "channels": {"alice": asdict(m.Channel("alice", sessions=[SESSION]))},
        "outbox": [asdict(m.Notice("alice", True, "开播", [SESSION], time.time()))],
    }
    payload = copy.deepcopy(base)
    mutate(payload)
    path = tmp_path / "subscriptions.json"
    original = json.dumps(payload).encode()
    path.write_bytes(original)
    store = m.Store(path)
    with pytest.raises(ValueError):
        store.load()
    assert not store.channels and not store.outbox
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        store.save()
    assert path.read_bytes() == original


def test_duplicate_fields_and_oversized_file_rejected(plugin_modules, tmp_path, monkeypatch):
    m = plugin_modules.monitor
    path = tmp_path / "subscriptions.json"
    path.write_bytes(b'{"version":1,"version":1,"channels":{},"outbox":[]}')
    with pytest.raises(ValueError):
        m.Store(path).load()
    monkeypatch.setattr(m, "MAX_STATE_BYTES", 32)
    path.write_bytes(b" " * 33)
    with pytest.raises(ValueError):
        m.Store(path).load()


def test_second_process_cannot_acquire_data_lock(plugin_modules, tmp_path):
    m = plugin_modules.monitor
    store = m.Store(tmp_path / "subscriptions.json")
    script = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('lease_check', sys.argv[1])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
store = module.Store(Path(sys.argv[2]))
try:
    store.acquire()
except RuntimeError:
    sys.exit(7)
else:
    store.release()
"""
    args = [sys.executable, "-I", "-c", script, m.__file__, str(store.path)]
    store.acquire()
    try:
        result = subprocess.run(args, capture_output=True, timeout=10)
        assert result.returncode == 7, result.stderr.decode(errors="replace")
    finally:
        store.release()
    assert subprocess.run(args, capture_output=True, timeout=10).returncode == 0


def test_symlink_or_hardlink_data_target_rejected(plugin_modules, tmp_path):
    m = plugin_modules.monitor
    other = tmp_path / "other.json"
    other.write_text("do not change")
    path = tmp_path / "subscriptions.json"
    try:
        path.symlink_to(other)
    except OSError:
        os.link(other, path)
    with pytest.raises(ValueError):
        m.Store(path).load()
    with pytest.raises(ValueError):
        m.Store(path).save()
    assert other.read_text() == "do not change"


@pytest.mark.parametrize("value", ["123456", "test:OtherMessage:1", "test:GroupMessage:\n1", None])
def test_invalid_session_cannot_be_subscribed(plugin_modules, tmp_path, value):
    store = plugin_modules.monitor.Store(tmp_path / "subscriptions.json")
    with pytest.raises(ValueError):
        store.subscribe("alice", value)
    assert not store.channels


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.1.1", "169.254.169.254", "::1", "fc00::1"])
def test_public_resolver_blocks_private_destinations(plugin_modules, monkeypatch, address):
    async def resolve(*_args, **_kwargs):
        return [{"host": address}]

    monkeypatch.setattr(aiohttp.resolver.ThreadedResolver, "resolve", resolve)

    async def run():
        resolver = plugin_modules.kuaishou.PublicResolver()
        try:
            with pytest.raises(OSError):
                await resolver.resolve("live.kuaishou.com")
        finally:
            await resolver.close()

    asyncio.run(run())


def test_cookie_validation_and_close_do_not_expose_value(plugin_modules):
    ks = plugin_modules.kuaishou
    cookie = "synthetic-session\r\nInjected: value"
    with pytest.raises(ks.InvalidInput) as error:
        ks.KuaishouClient(cookie)
    assert cookie not in str(error.value)

    async def run():
        client = ks.KuaishouClient("synthetic-session")
        await client.close()
        assert client.cookie == ""

    asyncio.run(run())


def test_clear_session_preserves_other_sessions(plugin_modules, tmp_path):
    m = plugin_modules.monitor

    async def run():
        store = seeded_store(plugin_modules, tmp_path)
        store.subscribe("alice", OTHER)
        store.outbox.append(m.Notice("alice", True, "开播", [SESSION, OTHER], time.time()))
        store.save()
        service = plugin_modules.service.MonitorService(
            store, AsyncMock(), AsyncMock(), lambda _: None
        )
        assert await service.clear_session(SESSION) == 1
        assert store.channels["alice"].sessions == [OTHER]
        assert store.outbox[0].sessions == [OTHER]
        loaded = m.Store(store.path)
        loaded.load()
        assert loaded.channels["alice"].sessions == [OTHER]
        backup = json.loads(store.backup_path.read_bytes())
        assert backup["channels"]["alice"]["sessions"] == [OTHER]
        assert SESSION not in store.backup_path.read_text(encoding="utf-8")

    asyncio.run(run())


def test_external_change_prevents_notification_send(plugin_modules, tmp_path):
    async def run():
        store = seeded_store(plugin_modules, tmp_path)
        store.outbox.append(
            plugin_modules.monitor.Notice("alice", True, "开播", [SESSION], time.time())
        )
        store.save()
        sender = AsyncMock(return_value=True)
        service = plugin_modules.service.MonitorService(store, AsyncMock(), sender, lambda _: None)
        store.path.write_bytes(b"external modification")
        with pytest.raises(ValueError):
            await service.flush()
        assert service.fatal
        sender.assert_not_awaited()
        assert store.path.read_bytes() == b"external modification"

    asyncio.run(run())


def test_shutdown_waits_for_active_operation_and_rejects_new_operations(plugin_modules, tmp_path):
    async def run():
        store = seeded_store(plugin_modules, tmp_path)
        store.acquire()
        client = AsyncMock()
        service = plugin_modules.service.MonitorService(store, client, AsyncMock(), lambda _: None)
        await service.lock.acquire()
        closing = asyncio.create_task(service.close())
        await asyncio.sleep(0)
        assert service.stopping and not closing.done()
        assert store._lease is not None
        client.close.assert_not_awaited()
        service.lock.release()
        await closing
        assert store._lease is None
        client.close.assert_awaited_once()
        with pytest.raises(RuntimeError, match="正在停止"):
            await service.query("alice")

    asyncio.run(run())
