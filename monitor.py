from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_CHANNELS = 200
MAX_SESSIONS = 500
UID_PATTERN = re.compile(r"[A-Za-z0-9_-]{3,80}\Z")
SESSION_PATTERN = re.compile(
    r"[^:\s\x00-\x1f\x7f]{1,128}:(?:GroupMessage|FriendMessage):"
    r"[^\s\x00-\x1f\x7f]{1,512}\Z"
)


def valid_session(value: object) -> bool:
    return isinstance(value, str) and SESSION_PATTERN.fullmatch(value) is not None


def _string(value: object, limit: int, *, multiline: bool = False) -> bool:
    controls = r"[\x00-\x08\x0b-\x1f\x7f]" if multiline else r"[\x00-\x1f\x7f]"
    return isinstance(value, str) and len(value) <= limit and not re.search(controls, value)


def _number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 10**12


def _sessions(values: object) -> bool:
    return (
        isinstance(values, list)
        and len(values) <= MAX_SESSIONS
        and all(valid_session(value) for value in values)
        and len(values) == len(set(values))
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("订阅数据包含重复字段")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise ValueError("订阅数据包含无效数值")


@dataclass(frozen=True)
class Snapshot:
    uid: str
    live: bool
    name: str = ""
    title: str = ""
    live_id: str = ""

    @property
    def url(self) -> str:
        return f"https://live.kuaishou.com/u/{self.uid}"


@dataclass
class Channel:
    uid: str
    name: str = ""
    sessions: list[str] = field(default_factory=list)
    stable: bool | None = None
    candidate: bool | None = None
    confirmations: int = 0
    last_checked: float = 0
    last_success: float = 0
    live_since: float = 0
    failures: int = 0
    retry_at: float = 0


@dataclass
class Notice:
    uid: str
    live: bool
    text: str
    sessions: list[str]
    created_at: float
    attempts: dict[str, int] = field(default_factory=dict)
    retry_at: dict[str, float] = field(default_factory=dict)


def observe(
    channel: Channel,
    snapshot: Snapshot,
    now: float,
    live_checks: int = 2,
    offline_checks: int = 3,
) -> bool:
    if channel.uid != snapshot.uid:
        raise ValueError("直播状态与订阅用户不匹配")
    channel.name = snapshot.name or channel.name
    channel.last_checked = channel.last_success = now
    channel.failures = 0
    channel.retry_at = 0
    if channel.stable is None:
        channel.stable = snapshot.live
        channel.candidate = None
        channel.confirmations = 0
        return False
    if snapshot.live == channel.stable:
        channel.candidate = None
        channel.confirmations = 0
        return False
    if channel.candidate == snapshot.live:
        channel.confirmations += 1
    else:
        channel.candidate = snapshot.live
        channel.confirmations = 1
    required = live_checks if snapshot.live else offline_checks
    if channel.confirmations < max(1, required):
        return False
    channel.stable = snapshot.live
    channel.candidate = None
    channel.confirmations = 0
    return True


def mark_failure(channel: Channel, now: float, interval: float) -> None:
    channel.last_checked = now
    channel.failures += 1
    channel.candidate = None
    channel.confirmations = 0
    channel.retry_at = now + min(1800, interval * 2 ** min(channel.failures, 5))


def notice_text(channel: Channel, snapshot: Snapshot, now: float) -> str:
    name = snapshot.name or channel.name or channel.uid
    if snapshot.live:
        channel.live_since = now
        lines = [f"【快手开播】{name}"]
        if snapshot.title:
            lines.append(snapshot.title[:200])
    else:
        lines = [f"【快手关播】{name}"]
        if channel.live_since:
            minutes = max(1, int((now - channel.live_since) / 60))
            lines.append(f"本插件观测直播时长：约 {minutes} 分钟")
        channel.live_since = 0
    lines.append(snapshot.url)
    return "\n".join(lines)


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.backup_path = path.with_suffix(path.suffix + ".bak")
        self.channels: dict[str, Channel] = {}
        self.outbox: list[Notice] = []
        self._lease: BinaryIO | None = None
        self._loaded = False
        self._previous: bytes | None = None

    @staticmethod
    def _guard(path: Path) -> None:
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("数据路径不能是符号链接")
        if path.exists():
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("数据文件必须是独立的普通文件")

    def acquire(self) -> None:
        if self._lease is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self.path.with_suffix(".lock")
        self._guard(lock_path)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        handle = os.fdopen(fd, "r+b", buffering=0)
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    handle.write(b"0")
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RuntimeError("已有实例持有快手订阅数据，请先停止旧实例") from None
        self._lease = handle

    def release(self) -> None:
        if self._lease is not None:
            self._lease.close()
            self._lease = None

    @classmethod
    def _read(cls, path: Path) -> bytes:
        cls._guard(path)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            body = handle.read(MAX_STATE_BYTES + 1)
        if len(body) > MAX_STATE_BYTES:
            raise ValueError("订阅数据超过大小限制，已停止加载")
        return body

    @staticmethod
    def _decode(body: bytes) -> tuple[dict[str, Channel], list[Notice]]:
        try:
            data = json.loads(
                body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
            )
            if not isinstance(data, dict) or set(data) != {"version", "channels", "outbox"}:
                raise ValueError
            if type(data["version"]) is not int or data["version"] != 1:
                raise ValueError
            channels, outbox = data["channels"], data["outbox"]
            if not isinstance(channels, dict) or len(channels) > MAX_CHANNELS:
                raise ValueError
            if not isinstance(outbox, list) or len(outbox) > MAX_CHANNELS:
                raise ValueError
            loaded: dict[str, Channel] = {}
            for uid, raw in channels.items():
                if not UID_PATTERN.fullmatch(uid) or not isinstance(raw, dict):
                    raise ValueError
                raw = dict(raw)
                # 兼容旧版记录，但不再保存含跟踪参数的原始分享链接。
                for key in ("input_url", "resolved_url"):
                    value = raw.pop(key, "")
                    if not _string(value, 4096):
                        raise ValueError
                channel = Channel(**raw)
                if channel.uid != uid or not _string(channel.name, 80):
                    raise ValueError
                if not _sessions(channel.sessions) or not channel.sessions:
                    raise ValueError
                if any(
                    value is not None and type(value) is not bool
                    for value in (channel.stable, channel.candidate)
                ):
                    raise ValueError
                if any(
                    type(value) is not int or not 0 <= value <= 10**9
                    for value in (channel.confirmations, channel.failures)
                ):
                    raise ValueError
                if not all(
                    _number(value)
                    for value in (
                        channel.last_checked,
                        channel.last_success,
                        channel.live_since,
                        channel.retry_at,
                    )
                ):
                    raise ValueError
                loaded[uid] = channel
            notices: list[Notice] = []
            seen: set[str] = set()
            for raw in outbox:
                if not isinstance(raw, dict):
                    raise ValueError
                notice = Notice(**raw)
                if (
                    not isinstance(notice.uid, str)
                    or notice.uid not in loaded
                    or notice.uid in seen
                ):
                    raise ValueError
                if type(notice.live) is not bool or not _string(notice.text, 600, multiline=True):
                    raise ValueError
                if (
                    not _sessions(notice.sessions)
                    or not notice.sessions
                    or not _number(notice.created_at)
                ):
                    raise ValueError
                allowed = loaded[notice.uid].sessions
                if any(session not in allowed for session in notice.sessions):
                    raise ValueError
                if not isinstance(notice.attempts, dict) or not isinstance(notice.retry_at, dict):
                    raise ValueError
                if any(
                    key not in allowed or type(value) is not int or not 0 <= value <= 6
                    for key, value in notice.attempts.items()
                ):
                    raise ValueError
                if any(
                    key not in allowed or not _number(value)
                    for key, value in notice.retry_at.items()
                ):
                    raise ValueError
                seen.add(notice.uid)
                notices.append(notice)
            return loaded, notices
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise ValueError("订阅数据格式或关联校验失败，已保留原文件并停止加载") from None

    def load(self) -> None:
        self._guard(self.path)
        if not self.path.exists():
            if self.backup_path.exists():
                raise ValueError("订阅主文件缺失但存在备份，请管理员检查后恢复")
            self.channels, self.outbox = {}, []
            self._previous = None
        else:
            body = self._read(self.path)
            channels, notices = self._decode(body)
            for channel in channels.values():
                channel.candidate = None
                channel.confirmations = 0
            self.channels, self.outbox = channels, notices
            self._previous = body
        self._loaded = True

    @classmethod
    def _atomic_write(cls, path: Path, body: bytes) -> None:
        cls._guard(path)
        fd, name = tempfile.mkstemp(prefix=".subscriptions-", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def check_unchanged(self) -> bytes | None:
        self._guard(self.path)
        current = self._read(self.path) if self.path.exists() else None
        if (current is not None and not self._loaded) or current != self._previous:
            raise ValueError("订阅文件被外部修改或删除，已停止覆盖，请检查后重载")
        return current

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        current = self.check_unchanged()
        data: dict[str, Any] = {
            "version": 1,
            "channels": {uid: asdict(ch) for uid, ch in self.channels.items()},
            "outbox": [asdict(notice) for notice in self.outbox],
        }
        body = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        if len(body) > MAX_STATE_BYTES:
            raise ValueError("订阅数据超过大小限制，已停止保存")
        self._decode(body)
        if current is not None:
            channels, notices = self._decode(current)
            # 撤销的会话不进入备份，防止恢复备份时重新订阅。
            for uid, channel in list(channels.items()):
                active = self.channels.get(uid)
                channel.sessions = [
                    session
                    for session in channel.sessions
                    if active is not None and session in active.sessions
                ]
                if not channel.sessions:
                    del channels[uid]
            retained = []
            for notice in notices:
                if notice.uid not in channels:
                    continue
                allowed = channels[notice.uid].sessions
                notice.sessions = [session for session in notice.sessions if session in allowed]
                notice.attempts = {k: v for k, v in notice.attempts.items() if k in allowed}
                notice.retry_at = {k: v for k, v in notice.retry_at.items() if k in allowed}
                if notice.sessions:
                    retained.append(notice)
            notices = retained
            # 备份也只保存最小数据，避免继续保留旧版分享 URL 参数。
            backup = json.dumps(
                {
                    "version": 1,
                    "channels": {uid: asdict(ch) for uid, ch in channels.items()},
                    "outbox": [asdict(notice) for notice in notices],
                },
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            self._atomic_write(self.backup_path, backup)
        self._atomic_write(self.path, body)
        self._previous = body
        self._loaded = True

    def subscribe(self, uid: str, session: str) -> bool:
        if not isinstance(uid, str) or not UID_PATTERN.fullmatch(uid) or not valid_session(session):
            raise ValueError("主播或会话标识无效")
        if uid not in self.channels and len(self.channels) >= MAX_CHANNELS:
            raise ValueError("订阅主播数超过限制")
        channel = self.channels.setdefault(uid, Channel(uid=uid))
        if session in channel.sessions:
            return False
        if len(channel.sessions) >= MAX_SESSIONS:
            raise ValueError("该主播的订阅会话数超过限制")
        channel.sessions.append(session)
        return True

    def unsubscribe(self, uid: str, session: str) -> bool:
        channel = self.channels.get(uid)
        if channel is None or session not in channel.sessions:
            return False
        channel.sessions.remove(session)
        if not channel.sessions:
            del self.channels[uid]
        for notice in self.outbox:
            if notice.uid == uid:
                if session in notice.sessions:
                    notice.sessions.remove(session)
                notice.attempts.pop(session, None)
                notice.retry_at.pop(session, None)
        self.outbox = [notice for notice in self.outbox if notice.sessions]
        return True
