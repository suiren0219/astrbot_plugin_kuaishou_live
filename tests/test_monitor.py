import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def monitor():
    path = Path(__file__).resolve().parents[1] / "monitor.py"
    spec = importlib.util.spec_from_file_location("ks_test_monitor", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_first_observation_is_silent_baseline(monitor):
    for live in (True, False):
        channel = monitor.Channel("alice")
        assert not monitor.observe(channel, monitor.Snapshot("alice", live), 100)
        assert channel.stable is live
        assert channel.live_since == 0


def test_confirmed_transitions_are_emitted_once(monitor):
    channel = monitor.Channel("alice", stable=False)
    live = monitor.Snapshot("alice", True, "主播", "直播标题")
    assert not monitor.observe(channel, live, 100)
    assert monitor.observe(channel, live, 200)
    text = monitor.notice_text(channel, live, 200)
    assert "开播" in text and "直播标题" in text
    assert not monitor.observe(channel, live, 300)
    offline = monitor.Snapshot("alice", False)
    assert not monitor.observe(channel, offline, 400)
    assert not monitor.observe(channel, offline, 500)
    assert monitor.observe(channel, offline, 600)
    assert "约 6 分钟" in monitor.notice_text(channel, offline, 600)
    assert channel.live_since == 0


def test_failures_preserve_state_and_reset_confirmation(monitor):
    channel = monitor.Channel("alice", stable=True)
    offline = monitor.Snapshot("alice", False)
    monitor.observe(channel, offline, 100)
    monitor.mark_failure(channel, 200, 120)
    assert channel.stable is True
    assert channel.confirmations == 0
    assert channel.retry_at == 440
    for _ in range(100):
        monitor.mark_failure(channel, 200, 120)
    assert channel.retry_at == 2000
    assert not monitor.observe(channel, offline, 300)


def test_bounce_cancels_pending_change(monitor):
    channel = monitor.Channel("alice", stable=False)
    monitor.observe(channel, monitor.Snapshot("alice", True), 100)
    monitor.observe(channel, monitor.Snapshot("alice", False), 200)
    assert channel.confirmations == 0
    assert not monitor.observe(channel, monitor.Snapshot("alice", True), 300)


def test_mismatched_uid_cannot_change_state(monitor):
    channel = monitor.Channel("alice", stable=True)
    with pytest.raises(ValueError):
        monitor.observe(channel, monitor.Snapshot("bob", False), 100)
    assert channel.stable is True


def test_store_restart_and_per_session_unsubscribe(monitor, tmp_path):
    store = monitor.Store(tmp_path / "state.json")
    assert store.subscribe("alice", "test:GroupMessage:1")
    assert store.subscribe("alice", "test:GroupMessage:2")
    assert not store.subscribe("alice", "test:GroupMessage:1")
    channel = store.channels["alice"]
    channel.stable = True
    channel.candidate = False
    channel.confirmations = 2
    store.outbox.append(
        monitor.Notice("alice", False, "关播", ["test:GroupMessage:1", "test:GroupMessage:2"], 1)
    )
    store.save()
    restored = monitor.Store(store.path)
    restored.load()
    assert restored.channels["alice"].stable is True
    assert restored.channels["alice"].candidate is None
    assert restored.unsubscribe("alice", "test:GroupMessage:1")
    assert restored.channels["alice"].sessions == ["test:GroupMessage:2"]
    assert restored.outbox[0].sessions == ["test:GroupMessage:2"]
    assert restored.unsubscribe("alice", "test:GroupMessage:2")
    assert not restored.channels and not restored.outbox


def test_corrupt_store_is_not_overwritten(monitor, tmp_path):
    path = tmp_path / "state.json"
    path.write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        monitor.Store(path).load()
    assert path.read_text(encoding="utf-8") == "broken"
