from __future__ import annotations

import hashlib
import json
import secrets
import time
from urllib.parse import urlsplit

from .kuaishou import InvalidInput, KuaishouClient, UnknownStatus
from .monitor import UID_PATTERN, _invalid_constant, _unique_object, valid_session

LIMITS = {
    "check_interval": (60, 3600),
    "live_confirmations": (1, 10),
    "offline_confirmations": (1, 10),
    "max_channels": (1, 200),
}
BOOLEANS = {"notify_offline", "admin_only"}
MAX_BODY = 20 * 1024


class PanelAPI:
    GET_ROUTES = ("status",)
    POST_ROUTES = (
        "subscribe",
        "subscribe_many",
        "remove",
        "query",
        "settings",
        "account",
        "follows",
    )

    def __init__(self, plugin, web_api=None):
        if web_api is None:
            from astrbot.api import web as web_api
        self.plugin = plugin
        self.web = web_api
        self.tokens: dict[str, str] = {}
        self.last_action = 0.0
        self.busy = False

    def public_settings(self) -> dict:
        service = self.plugin.service
        settings = {
            "check_interval": service.interval,
            "live_confirmations": service.live_checks,
            "offline_confirmations": service.offline_checks,
            "max_channels": service.max_channels,
            "notify_offline": service.notify_offline,
            "admin_only": self.plugin.admin_only,
        }
        revision = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:24]
        return {
            **settings,
            "revision": revision,
            "cookie_configured": bool(service.client.cookie),
            "can_save": callable(getattr(self.plugin.settings, "save_config", None)),
        }

    def account_public(self) -> dict:
        service = self.plugin.service
        account = service.account or {}
        return {
            "configured": bool(service.client.cookie),
            "can_bind": callable(getattr(self.plugin.settings, "save_config", None)),
            "uid": account.get("uid", ""),
            "name": account.get("name", ""),
            "checked_at": account.get("checked_at", 0),
        }

    def response(self, data: dict, status: int = 200):
        return self.web.json_response(
            data,
            status_code=status,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @staticmethod
    def text(data: dict, key: str, limit: int = 4096) -> str:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"{key} 格式不正确")
        return value.strip()

    async def payload(self) -> dict:
        content_type = self.web.request.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type != "application/json":
            raise ValueError("请求必须使用 JSON")
        raw = await self.web.request.body()
        if len(raw) > MAX_BODY:
            raise ValueError("请求内容过大")
        try:
            data = json.loads(
                raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
            )
        except (ValueError, UnicodeError):
            raise ValueError("请求必须是有效 JSON") from None
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    async def dispatch(self, method: str, endpoint: str):
        username = self.web.request.username
        if not isinstance(username, str) or not username.strip():
            return self.response({"error": "请先登录 AstrBot Dashboard"}, 401)
        if self.plugin.service is None:
            return self.response({"error": "快手监控尚未初始化或正在停止"}, 503)
        endpoint = endpoint.strip("/")
        if method == "GET" and endpoint == "status":
            try:
                snapshot = await self.plugin.service.panel_snapshot()
                if username not in self.tokens:
                    if len(self.tokens) >= 32:
                        self.tokens.clear()
                    self.tokens[username] = secrets.token_urlsafe(32)
                return self.response(
                    {
                        **snapshot,
                        "settings": self.public_settings(),
                        "account": self.account_public(),
                        "csrf": self.tokens[username],
                        "version": "0.3.0",
                    }
                )
            except Exception:
                return self.response({"error": "无法读取监控数据，请检查插件日志后重载"}, 503)
        if method != "POST" or endpoint not in self.POST_ROUTES:
            return self.response({"error": "接口不存在"}, 404)
        try:
            # SDK 由宿主发请求；同时拒绝跨站来源和非 JSON 表单。
            origin = self.web.request.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.web.request.headers.get("Host"):
                return self.response({"error": "不允许跨站操作"}, 403)
            data = await self.payload()
            token = data.pop("csrf", None)
            expected = self.tokens.get(username)
            if (
                not isinstance(token, str)
                or not token.isascii()
                or not expected
                or not secrets.compare_digest(token, expected)
            ):
                return self.response({"error": "页面授权已过期，请刷新管理页"}, 403)
            if self.busy or time.monotonic() - self.last_action < 1:
                return self.response({"error": "操作正在处理，请稍后再试"}, 429)
            self.busy = True
            self.last_action = time.monotonic()
            try:
                return await self.action(endpoint, data)
            finally:
                self.busy = False
        except UnknownStatus:
            return self.response({"error": "快手状态未知；接口可能受限，监控状态未被更改"}, 422)
        except (ValueError, InvalidInput):
            return self.response({"error": "参数无效或会话尚未登记，请检查输入和取值范围"}, 400)
        except RuntimeError:
            return self.response({"error": "操作不可用，请检查数据保护状态和插件日志"}, 409)
        except Exception:
            return self.response({"error": "操作失败，请检查插件日志和数据目录权限"}, 503)

    async def action(self, endpoint: str, data: dict):
        service = self.plugin.service
        if endpoint == "subscribe":
            if set(data) != {"target", "session"}:
                raise ValueError
            session = self.text(data, "session", 650)
            if not valid_session(session):
                raise ValueError
            channel, added, problem = await service.panel_subscribe(
                self.text(data, "target"), session
            )
            return self.response(
                {"ok": True, "uid": channel.uid, "added": added, "unknown": bool(problem)}
            )
        if endpoint == "subscribe_many":
            if set(data) != {"uids", "session"}:
                raise ValueError
            session = self.text(data, "session", 650)
            if not valid_session(session):
                raise ValueError
            return self.response(await service.panel_subscribe_many(data["uids"], session))
        if endpoint == "remove":
            if set(data) != {"uid", "session"}:
                raise ValueError
            uid = self.text(data, "uid", 80)
            if not UID_PATTERN.fullmatch(uid):
                raise ValueError
            changed = await service.panel_remove(uid, self.text(data, "session", 650))
            return self.response({"ok": True, "removed": changed})
        if endpoint == "query":
            if set(data) != {"target"}:
                raise ValueError
            snapshot = await service.query(self.text(data, "target"))
            return self.response(
                {
                    "ok": True,
                    "uid": snapshot.uid,
                    "name": snapshot.name,
                    "live": snapshot.live,
                    "title": snapshot.title,
                    "url": snapshot.url,
                }
            )
        if endpoint == "settings":
            return await self.save_settings(data)
        if endpoint == "account":
            return await self.account_action(data)
        if endpoint == "follows":
            if not set(data) <= {"refresh"}:
                raise ValueError
            refresh = data.get("refresh", False)
            if type(refresh) is not bool:
                raise ValueError
            try:
                result = await service.panel_follows(refresh)
            except UnknownStatus:
                message = "无法读取关注列表：Cookie 可能已失效或接口受限，请重新绑定或稍后重试"
                return self.response({"error": message}, 422)
            return self.response({"ok": True, **result})
        raise ValueError

    async def account_action(self, data: dict):
        service = self.plugin.service
        action = data.get("action")
        if action == "bind":
            if set(data) != {"action", "cookie"}:
                raise ValueError
            cookie = self.text(data, "cookie", 16384)
            config = self.plugin.settings
            save = getattr(config, "save_config", None)
            if not callable(save):
                raise RuntimeError("配置存储不可用")
            try:
                probe = KuaishouClient(cookie, timeout=service.client.timeout)
            except InvalidInput:
                return self.response({"error": "Cookie 格式不正确，请粘贴单行网页 Cookie"}, 400)
            try:
                await probe.start()
                info = await probe.account_info()
            except UnknownStatus:
                return self.response(
                    {"error": "快手账号校验失败：Cookie 无效、登录已失效或接口受限，未保存"}, 422
                )
            finally:
                await probe.close()
            async with service.lock:
                service._ready()
                before = config.get("kuaishou_cookie", "")
                try:
                    config.update({"kuaishou_cookie": cookie})
                    save()
                except Exception:
                    config.update({"kuaishou_cookie": before})
                    raise RuntimeError("配置保存失败") from None
                service.apply_cookie(cookie)
                service.account = {"uid": info.uid, "name": info.name, "checked_at": time.time()}
                return self.response({"ok": True, "account": self.account_public()})
        if action == "unbind":
            if set(data) != {"action"}:
                raise ValueError
            config = self.plugin.settings
            save = getattr(config, "save_config", None)
            if not callable(save):
                raise RuntimeError("配置存储不可用")
            async with service.lock:
                service._ready()
                before = config.get("kuaishou_cookie", "")
                try:
                    config.update({"kuaishou_cookie": ""})
                    save()
                except Exception:
                    config.update({"kuaishou_cookie": before})
                    raise RuntimeError("配置保存失败") from None
                service.apply_cookie("")
                return self.response({"ok": True, "account": self.account_public()})
        if action == "refresh":
            if set(data) != {"action"}:
                raise ValueError
            try:
                await service.refresh_account()
            except UnknownStatus:
                return self.response(
                    {"error": "无法校验快手账号：Cookie 可能已失效或接口受限"}, 422
                )
            return self.response({"ok": True, "account": self.account_public()})
        raise ValueError

    async def save_settings(self, data: dict):
        service = self.plugin.service
        if set(data) != set(LIMITS) | BOOLEANS | {"revision"}:
            raise ValueError
        for key, (low, high) in LIMITS.items():
            if type(data[key]) is not int or not low <= data[key] <= high:
                raise ValueError
        if any(type(data[key]) is not bool for key in BOOLEANS):
            raise ValueError
        async with service.lock:
            service._ready()
            if data["revision"] != self.public_settings()["revision"]:
                return self.response({"error": "设置已被修改，请刷新后重新编辑"}, 409)
            if data["max_channels"] < len(service.store.channels):
                raise ValueError
            config = self.plugin.settings
            save = getattr(config, "save_config", None)
            if not callable(save):
                raise RuntimeError("配置存储不可用")
            values = {key: value for key, value in data.items() if key != "revision"}
            before = dict(config)
            try:
                config.update(values)
                save()
            except Exception:
                config.clear()
                config.update(before)
                raise RuntimeError("配置保存失败") from None
            service.interval = values["check_interval"]
            service.live_checks = values["live_confirmations"]
            service.offline_checks = values["offline_confirmations"]
            service.max_channels = values["max_channels"]
            service.notify_offline = values["notify_offline"]
            self.plugin.admin_only = values["admin_only"]
            for channel in service.store.channels.values():
                channel.candidate = None
                channel.confirmations = 0
            if not service.notify_offline:
                service.store.outbox = [n for n in service.store.outbox if n.live]
            try:
                service._save()
            except Exception:
                return self.response(
                    {
                        "ok": True,
                        "settings": self.public_settings(),
                        "paused": True,
                        "warning": (
                            "设置已保存并生效，但监控数据保存失败，监控和通知已暂停。"
                            "请检查数据目录后重载插件。"
                        ),
                    }
                )
            return self.response({"ok": True, "settings": self.public_settings()})
