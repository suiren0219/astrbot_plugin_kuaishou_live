from __future__ import annotations

import time
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools

from .kuaishou import InvalidInput, KuaishouClient, UnknownStatus
from .monitor import Store, valid_session
from .panel import PanelAPI
from .service import MonitorService

PLUGIN_NAME = "astrbot_plugin_kuaishou_live"
HELP = """快手直播监控（快手 / 极速版共用）
/快手直播 订阅 <直播分享链接或主页链接>
/快手直播 取消 <链接或列表中的 principalId>
/快手直播 列表
/快手直播 查询 <链接或 principalId>
/快手直播 状态
/快手直播 清空
别名：/kslive
订阅、取消和清空默认仅 AstrBot 管理员可用。
通知发到执行订阅的当前会话；首次成功检测仅记录基线。
极速版分享需跳转到可识别的快手主播页；不支持作品链接订阅。"""


def _integer(config: dict, key: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return min(maximum, max(minimum, value))


def _time_text(value: float) -> str:
    return time.strftime("%m-%d %H:%M:%S", time.localtime(value)) if value else "尚无"


class KuaishouLivePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.settings = config if config is not None else {}
        self.service: MonitorService | None = None
        self.admin_only = self.settings.get("admin_only", True) is not False
        self.panel: PanelAPI | None = None
        register = getattr(context, "register_web_api", None)
        if callable(register):
            for method, endpoints in (("GET", PanelAPI.GET_ROUTES), ("POST", PanelAPI.POST_ROUTES)):
                for endpoint in endpoints:
                    register(
                        f"/{PLUGIN_NAME}/{endpoint}",
                        self._web_handler(method, endpoint),
                        [method],
                        "快手直播监控管理接口",
                    )

    def _web_handler(self, method: str, endpoint: str):
        async def handler(**_kwargs):
            if self.panel is None:
                from astrbot.api.web import json_response

                return json_response(
                    {"error": "快手监控尚未初始化或正在停止"},
                    status_code=503,
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
            return await self.panel.dispatch(method, endpoint)

        return handler

    async def initialize(self) -> None:
        data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        service = MonitorService(
            Store(data_dir / "subscriptions.json"),
            KuaishouClient(
                cookie=self.settings.get("kuaishou_cookie", ""),
                timeout=_integer(self.settings, "request_timeout", 15, 5, 60),
            ),
            self._send,
            logger.warning,
            interval=_integer(self.settings, "check_interval", 120, 60, 3600),
            live_checks=_integer(self.settings, "live_confirmations", 2, 1, 10),
            offline_checks=_integer(self.settings, "offline_confirmations", 3, 1, 10),
            notify_offline=bool(self.settings.get("notify_offline", True)),
            max_channels=_integer(self.settings, "max_channels", 30, 1, 200),
        )
        try:
            await service.start()
        except Exception:
            await service.close()
            raise
        self.service = service
        if callable(getattr(self.context, "register_web_api", None)):
            self.panel = PanelAPI(self)
        logger.info("快手直播监控已启动，首次成功检查仅记录基线")

    async def terminate(self) -> None:
        if self.panel:
            self.panel.tokens.clear()
        self.panel = None
        service, self.service = self.service, None
        if service:
            await service.close()

    async def _send(self, session: str, text: str) -> bool:
        if not valid_session(session):
            return False
        return await self.context.send_message(session, MessageChain().message(text))

    @filter.command("快手直播", alias={"kslive"})
    async def kuaishou_live(self, event: AstrMessageEvent):
        event.stop_event()
        if self.service is None:
            yield event.plain_result("快手直播监控未启动，请管理员检查插件日志。")
            return
        service = self.service
        parts = event.message_str.strip().split(maxsplit=1)
        raw = parts[1].strip() if len(parts) > 1 else "帮助"
        args = raw.split(maxsplit=1)
        action = args[0].lower() if args else "帮助"
        value = args[1].strip() if len(args) > 1 else ""
        session = event.unified_msg_origin
        if action in {"帮助", "help", "?"}:
            yield event.plain_result(HELP)
            return
        if not valid_session(session):
            yield event.plain_result("无法取得有效的群聊或私聊会话标识，操作已停止。")
            return
        if action in {"订阅", "添加", "取消", "删除", "清空", "clear", "subscribe", "unsubscribe"}:
            if self.admin_only and not event.is_admin():
                yield event.plain_result("仅 AstrBot 管理员可以管理直播订阅。")
                return
            if action in {"清空", "clear"}:
                try:
                    count = await service.clear_session(session)
                except Exception as exc:
                    logger.error(f"快手直播数据清理失败（{type(exc).__name__}）")
                    yield event.plain_result("清理失败，请管理员检查数据目录权限和插件日志。")
                else:
                    yield event.plain_result(f"已清空当前会话的 {count} 项订阅及其待发送通知。")
                return
            if not value:
                yield event.plain_result("请在指令后提供主播主页、直播分享链接或 principalId。")
                return
        try:
            if action in {"订阅", "添加", "subscribe"}:
                channel, added, problem = await service.subscribe(value, session)
                lines = [
                    "已订阅当前会话。" if added else "当前会话已经订阅该主播。",
                    f"主播：{channel.name or channel.uid}",
                    f"principalId：{channel.uid}",
                    "首次成功检查只记录当前状态；以后确认开播或关播时通知。",
                ]
                if problem:
                    lines.append(f"当前状态未知：{problem}。已保存订阅，稍后自动重试。")
                yield event.plain_result("\n".join(lines))
            elif action in {"取消", "删除", "unsubscribe"}:
                uid, changed = await service.unsubscribe(value, session)
                yield event.plain_result(
                    f"已取消当前会话对 {uid} 的订阅。" if changed else "当前会话没有订阅该主播。"
                )
            elif action in {"列表", "list"}:
                async with service.lock:
                    channels = [c for c in service.store.channels.values() if session in c.sessions]
                    lines = []
                    for channel in channels:
                        if channel.failures or channel.stable is None:
                            status = "状态未知"
                            if channel.stable is not None:
                                status += (
                                    "（上次：" + ("直播中" if channel.stable else "未开播") + "）"
                                )
                        else:
                            status = "直播中" if channel.stable else "未开播"
                        lines.append(
                            f"{channel.name or channel.uid} | {channel.uid} | {status}\n"
                            f"最近成功：{_time_text(channel.last_success)}"
                        )
                yield event.plain_result("\n".join(lines) if lines else "当前会话尚未订阅主播。")
            elif action in {"查询", "query"}:
                if not value:
                    yield event.plain_result("用法：/快手直播 查询 <主播链接或 principalId>")
                    return
                snapshot = await service.query(value)
                lines = [
                    f"主播：{snapshot.name or snapshot.uid}",
                    "状态：" + ("直播中" if snapshot.live else "未开播"),
                ]
                if snapshot.title:
                    lines.append(f"标题：{snapshot.title}")
                lines.extend([snapshot.url, "查询结果最多缓存 30 秒；查询不改变监控确认次数。"])
                yield event.plain_result("\n".join(lines))
            elif action in {"状态", "status"}:
                async with service.lock:
                    channels = [c for c in service.store.channels.values() if session in c.sessions]
                    unknown = sum(c.failures > 0 or c.stable is None for c in channels)
                    pending = sum(session in n.sessions for n in service.store.outbox)
                running = bool(service.task and not service.task.done() and not service.fatal)
                yield event.plain_result(
                    f"监控：{'运行中' if running else '已暂停，请检查日志'}\n"
                    f"当前会话订阅：{len(channels)} 位；状态未知：{unknown} 位\n"
                    f"待发送通知：{pending} 条\n"
                    f"轮询间隔：{service.interval} 秒\n"
                    f"开播确认：{service.live_checks} 次；关播确认：{service.offline_checks} 次\n"
                    "快手接口访问受限时保留上次状态并退避重试。"
                )
            else:
                yield event.plain_result(HELP)
        except UnknownStatus as exc:
            yield event.plain_result(f"当前状态未知：{exc}。本次不改变监控状态。")
        except (InvalidInput, ValueError, RuntimeError) as exc:
            yield event.plain_result(str(exc))
        except Exception as exc:
            logger.error(f"快手直播指令处理失败（{type(exc).__name__}）")
            yield event.plain_result("操作失败，请管理员检查插件日志和数据目录的写入权限。")
