from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from .kuaishou import KuaishouClient, UnknownStatus
from .monitor import (
    UID_PATTERN,
    Channel,
    Notice,
    Snapshot,
    Store,
    mark_failure,
    notice_text,
    observe,
    valid_session,
)


class MonitorService:
    def __init__(
        self,
        store: Store,
        client: KuaishouClient,
        send: Callable[[str, str], Awaitable[bool]],
        log: Callable[[str], None],
        *,
        interval: int = 120,
        live_checks: int = 2,
        offline_checks: int = 3,
        notify_offline: bool = True,
        max_channels: int = 30,
    ):
        self.store = store
        self.client = client
        self.send = send
        self.log = log
        self.interval = max(60, interval)
        self.live_checks = max(1, live_checks)
        self.offline_checks = max(1, offline_checks)
        self.notify_offline = notify_offline
        self.max_channels = max(1, max_channels)
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.fatal = False
        self.stopping = False
        self.last_request = 0.0
        self.cache: dict[str, tuple[float, Snapshot]] = {}
        self.query_errors: dict[str, tuple[float, str]] = {}
        self.account: dict | None = None
        self.follow_cache: tuple[float, dict] | None = None

    def apply_cookie(self, cookie: str) -> None:
        self.client.cookie = cookie
        self.account = None
        self.follow_cache = None

    def _save(self) -> None:
        try:
            self.store.save()
        except Exception:
            self.fatal = True
            self.log("快手监控数据保存失败，已暂停监控与订阅修改；请检查磁盘后重新加载插件")
            raise

    def _ready(self) -> None:
        if self.stopping:
            raise RuntimeError("插件正在停止，操作已取消")
        if self.fatal:
            raise RuntimeError("订阅数据保存失败，监控已暂停，请管理员检查磁盘并重新加载插件")
        try:
            self.store.check_unchanged()
        except Exception:
            self.fatal = True
            self.log("快手订阅文件被外部修改或无法读取，已暂停监控与通知，请检查后重载")
            raise

    async def start(self) -> None:
        if self.task and not self.task.done():
            return
        self.store.acquire()
        self.stopping = False
        try:
            self.store.load()
            await self.client.start()
            self.task = asyncio.create_task(self._run(), name="kuaishou-live-monitor")
        except BaseException:
            self.store.release()
            raise

    async def close(self) -> None:
        self.stopping = True
        task, self.task = self.task, None
        try:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        finally:
            # 等待已进入服务的指令结束，再释放文件锁和客户端。
            async with self.lock:
                try:
                    await self.client.close()
                finally:
                    self.store.release()
                    self.cache.clear()
                    self.query_errors.clear()
                    self.account = None
                    self.follow_cache = None

    async def _pace(self) -> None:
        delay = self.last_request + 1 - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self.last_request = time.monotonic()

    async def _request(self, uid: str) -> Snapshot:
        now = time.time()
        cached = self.cache.get(uid)
        if cached and now - cached[0] < 30:
            return cached[1]
        failed = self.query_errors.get(uid)
        if failed and now - failed[0] < 30:
            raise UnknownStatus(failed[1])
        await self._pace()
        try:
            snapshot = await self.client.check(uid)
        except UnknownStatus as exc:
            self.query_errors[uid] = (time.time(), str(exc))
            while len(self.query_errors) > 200:
                del self.query_errors[next(iter(self.query_errors))]
            raise
        self.query_errors.pop(uid, None)
        self.cache[uid] = (time.time(), snapshot)
        # 查询未订阅的主播也会缓存，限制其占用。
        for mapping in (self.cache, self.query_errors):
            while len(mapping) > 200:
                del mapping[next(iter(mapping))]
        return snapshot

    async def refresh_account(self) -> dict:
        async with self.lock:
            self._ready()
            if not self.client.cookie:
                raise UnknownStatus("尚未配置快手 Cookie")
            await self._pace()
            info = await self.client.account_info()
            self.account = {"uid": info.uid, "name": info.name, "checked_at": time.time()}
            return dict(self.account)

    async def panel_follows(self, refresh: bool = False) -> dict:
        async with self.lock:
            self._ready()
            if not self.client.cookie:
                raise UnknownStatus("尚未配置快手 Cookie")
            now = time.time()
            cached = self.follow_cache
            if refresh or not cached or now - cached[0] >= 60:
                await self._pace()
                result = await self.client.fetch_follows()
                account = result.get("account") if isinstance(result.get("account"), dict) else {}
                self.account = {
                    "uid": str(account.get("uid") or ""),
                    "name": str(account.get("name") or ""),
                    "checked_at": time.time(),
                }
                self.follow_cache = (
                    time.time(),
                    {key: value for key, value in result.items() if key != "account"},
                )
            data = self.follow_cache[1]
            items = []
            for item in data.get("items", []):
                channel = self.store.channels.get(item["uid"])
                items.append(
                    {
                        **item,
                        "monitored": channel is not None,
                        "sessions": list(channel.sessions) if channel else [],
                    }
                )
            return {**data, "items": items, "account": dict(self.account or {})}

    async def panel_subscribe_many(self, uids: object, session: str) -> dict:
        if not isinstance(uids, list) or not 1 <= len(uids) <= 20:
            raise ValueError("请选择 1–20 位主播")
        if not valid_session(session):
            raise ValueError("会话标识无效")
        unique: list[str] = []
        for uid in uids:
            if not isinstance(uid, str) or not UID_PATTERN.fullmatch(uid):
                raise ValueError("主播标识无效")
            if uid not in unique:
                unique.append(uid)
        async with self.lock:
            self._ready()
            if not any(session in c.sessions for c in self.store.channels.values()):
                raise ValueError("请先在目标会话用聊天指令订阅一位主播，再从管理页选择该会话")
            added: list[str] = []
            existing: list[str] = []
            unknown: list[str] = []
            errors: list[dict] = []
            for uid in unique:
                channel = self.store.channels.get(uid)
                if channel is not None and session in channel.sessions:
                    existing.append(uid)
                    continue
                if channel is None and len(self.store.channels) >= self.max_channels:
                    errors.append({"uid": uid, "error": f"已达监控上限 {self.max_channels}"})
                    continue
                self.store.subscribe(uid, session)
                channel = self.store.channels[uid]
                added.append(uid)
                if channel.stable is None:
                    try:
                        snapshot = await self._request(uid)
                        observe(
                            channel, snapshot, time.time(), self.live_checks, self.offline_checks
                        )
                    except UnknownStatus:
                        unknown.append(uid)
                        mark_failure(channel, time.time(), self.interval)
            if added:
                self._save()
            return {
                "ok": True,
                "added": added,
                "existing": existing,
                "unknown": unknown,
                "errors": errors,
            }

    async def panel_snapshot(self) -> dict:
        async with self.lock:
            if not self.fatal and not self.stopping:
                try:
                    self._ready()
                except (OSError, ValueError):
                    if not self.fatal:
                        raise
            channels = list(self.store.channels.values())
            sessions = sorted({s for channel in channels for s in channel.sessions})
            now = time.time()
            return {
                "running": bool(self.task and not self.task.done() and not self.stopping),
                "paused": self.fatal,
                "counts": {
                    "channels": len(channels),
                    "live": sum(c.stable is True and not c.failures for c in channels),
                    "unknown": sum(c.stable is None or c.failures > 0 for c in channels),
                    "pending": sum(len(n.sessions) for n in self.store.outbox),
                },
                "sessions": sessions,
                "channels": [
                    {
                        "uid": c.uid,
                        "name": c.name or c.uid,
                        "live": c.stable,
                        "unknown": c.stable is None or c.failures > 0,
                        "sessions": list(c.sessions),
                        "last_success": c.last_success,
                        "last_checked": c.last_checked,
                        "failures": c.failures,
                        "retry_at": c.retry_at,
                        "confirmations": c.confirmations,
                        "pending": sum(
                            len(n.sessions) for n in self.store.outbox if n.uid == c.uid
                        ),
                        "url": f"https://live.kuaishou.com/u/{c.uid}",
                    }
                    for c in channels
                ],
                "queue": [
                    {
                        "uid": n.uid,
                        "live": n.live,
                        "remaining": len(n.sessions),
                        "age": max(0, int(now - n.created_at)),
                    }
                    for n in self.store.outbox
                ],
            }

    async def panel_subscribe(self, text: str, session: str) -> tuple[Channel, bool, str]:
        return await self.subscribe(text, session, registered_only=True)

    async def panel_remove(self, uid: str, session: str) -> bool:
        if not isinstance(uid, str) or not UID_PATTERN.fullmatch(uid) or not valid_session(session):
            raise ValueError("主播或会话标识无效")
        async with self.lock:
            self._ready()
            changed = self.store.unsubscribe(uid, session)
            if changed:
                if uid not in self.store.channels:
                    self.cache.pop(uid, None)
                    self.query_errors.pop(uid, None)
                self._save()
            return changed

    async def subscribe(
        self, text: str, session: str, *, registered_only: bool = False
    ) -> tuple[Channel, bool, str]:
        async with self.lock:
            self._ready()
            if registered_only and not any(
                session in c.sessions for c in self.store.channels.values()
            ):
                raise ValueError("请先在目标会话用聊天指令订阅一位主播，再从管理页选择该会话")
            await self._pace()
            target = await self.client.resolve(text)
            uid = target.principal_id
            if uid not in self.store.channels and len(self.store.channels) >= self.max_channels:
                raise ValueError(f"监控主播数已达到上限 {self.max_channels}")
            added = self.store.subscribe(uid, session)
            channel = self.store.channels[uid]
            problem = ""
            if channel.stable is None:
                try:
                    snapshot = await self._request(uid)
                    observe(channel, snapshot, time.time(), self.live_checks, self.offline_checks)
                except UnknownStatus as exc:
                    problem = str(exc)
                    mark_failure(channel, time.time(), self.interval)
            self._save()
            return channel, added, problem

    async def unsubscribe(self, text: str, session: str) -> tuple[str, bool]:
        async with self.lock:
            self._ready()
            await self._pace()
            target = await self.client.resolve(text)
            changed = self.store.unsubscribe(target.principal_id, session)
            if changed:
                if target.principal_id not in self.store.channels:
                    self.cache.pop(target.principal_id, None)
                    self.query_errors.pop(target.principal_id, None)
                self._save()
            return target.principal_id, changed

    async def clear_session(self, session: str) -> int:
        if not valid_session(session):
            raise ValueError("当前会话标识无效")
        async with self.lock:
            self._ready()
            uids = [uid for uid, ch in self.store.channels.items() if session in ch.sessions]
            for uid in uids:
                self.store.unsubscribe(uid, session)
                if uid not in self.store.channels:
                    self.cache.pop(uid, None)
                    self.query_errors.pop(uid, None)
            if uids:
                self._save()
            return len(uids)

    async def query(self, text: str) -> Snapshot:
        async with self.lock:
            self._ready()
            await self._pace()
            target = await self.client.resolve(text)
            return await self._request(target.principal_id)

    async def check_channel(self, uid: str) -> None:
        async with self.lock:
            self._ready()
            channel = self.store.channels.get(uid)
            if channel is None:
                return
            try:
                snapshot = await self._request(uid)
            except UnknownStatus as exc:
                mark_failure(channel, time.time(), self.interval)
                if channel.failures == 1 or channel.failures % 10 == 0:
                    self.log(f"快手主播 {uid} 状态未知，已退避重试：{exc}")
            else:
                now = time.time()
                if observe(channel, snapshot, now, self.live_checks, self.offline_checks):
                    text = notice_text(channel, snapshot, now)
                    # 以最新状态替换该主播尚未发出的旧通知。
                    self.store.outbox = [n for n in self.store.outbox if n.uid != uid]
                    if snapshot.live or self.notify_offline:
                        self.store.outbox.append(
                            Notice(uid, snapshot.live, text, list(channel.sessions), now)
                        )
            self._save()

    async def flush(self) -> None:
        async with self.lock:
            self._ready()
            for notice in list(self.store.outbox):
                now = time.time()
                if now - notice.created_at > 3600:
                    self.store.outbox.remove(notice)
                    self.log(f"快手主播 {notice.uid} 的未发送通知已超过一小时，停止重试")
                    self._save()
                    continue
                for session in list(notice.sessions):
                    channel = self.store.channels.get(notice.uid)
                    if (
                        not valid_session(session)
                        or channel is None
                        or session not in channel.sessions
                    ):
                        notice.sessions.remove(session)
                        if not notice.sessions:
                            self.store.outbox.remove(notice)
                        self._save()
                        continue
                    if now < notice.retry_at.get(session, 0):
                        continue
                    self._ready()
                    try:
                        accepted = await asyncio.wait_for(
                            self.send(session, notice.text), timeout=20
                        )
                        if not accepted:
                            raise RuntimeError("未找到可用消息平台")
                    except Exception as exc:
                        attempts = notice.attempts.get(session, 0) + 1
                        notice.attempts[session] = attempts
                        notice.retry_at[session] = time.time() + min(600, 30 * 2**attempts)
                        if attempts >= 6:
                            notice.sessions.remove(session)
                        self.log(
                            f"快手通知发送失败（第 {attempts} 次，{type(exc).__name__}），"
                            + ("已停止重试" if attempts >= 6 else "稍后重试")
                        )
                    else:
                        notice.sessions.remove(session)
                    if not notice.sessions:
                        self.store.outbox.remove(notice)
                    self._save()

    async def _run(self) -> None:
        while not self.fatal:
            try:
                for uid in list(self.store.channels):
                    channel = self.store.channels.get(uid)
                    if channel is None:
                        continue
                    due = max(channel.last_checked + self.interval, channel.retry_at)
                    if time.time() >= due:
                        await self.check_channel(uid)
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log(f"快手监控本轮发生异常（{type(exc).__name__}），稍后重试")
            await asyncio.sleep(5)
