from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urljoin, urlsplit, urlunsplit

import aiohttp

from .monitor import UID_PATTERN, Snapshot

BASE = "https://live.kuaishou.com"
ALLOWED_DOMAINS = ("kuaishou.com", "gifshow.com", "chenzhongtech.com", "kspkg.com")
ID_PATTERN = UID_PATTERN
MAX_BODY = 2 * 1024 * 1024


class InvalidInput(ValueError):
    pass


class UnknownStatus(RuntimeError):
    pass


@dataclass(frozen=True)
class Target:
    input_url: str
    resolved_url: str
    principal_id: str


def trusted_url(value: str) -> str:
    if len(value) > 4096 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise InvalidInput("链接格式不正确或过长")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("https", "http") or "@" in parsed.netloc:
            raise ValueError
        if parsed.port not in (None, 80, 443):
            raise ValueError
        if not any(host == domain or host.endswith("." + domain) for domain in ALLOWED_DOMAINS):
            raise ValueError
        return urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
    except ValueError as exc:
        raise InvalidInput("仅接受快手官方 HTTP(S) 主页、直播或分享链接") from exc


def input_value(text: str) -> str:
    text = text.strip()
    if ID_PATTERN.fullmatch(text):
        return text
    match = re.search(r"https?://[^\s<>\"'\[\]，。！？；：）》」】]+", text)
    if not match:
        raise InvalidInput("请提供直播分享链接、主页链接或真实 principalId；昵称和快手号不保证可用")
    return trusted_url(match.group().rstrip("，。！？；：）》」】)"))


def principal_from_url(url: str) -> str | None:
    parsed = urlsplit(url)
    path = unquote(parsed.path)
    match = re.match(r"/(?:profile|u|fw/live)/([A-Za-z0-9_-]{3,80})(?:/|$)", path)
    if match and parsed.hostname == "live.kuaishou.com":
        return match.group(1)
    if match and path.startswith("/fw/live/"):
        return match.group(1)
    # 只接受明确标注的用户身份字段，不将 liveStreamId、作品 ID 或 roomId 猜作用户 ID。
    values = parse_qs(parsed.query).get("principalId", [])
    if values and ID_PATTERN.fullmatch(values[0]):
        return values[0]
    return None


def _text(value: object, limit: int = 200) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value)).strip()[:limit]


def parse_detail(payload: object, uid: str) -> Snapshot:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise UnknownStatus("快手接口返回格式变化或请求被拦截")
    data = payload["data"]
    result = data.get("result")
    if type(result) is not int:
        raise UnknownStatus("快手接口缺少有效结果码")
    if result in (22, 671):
        return Snapshot(uid, False)
    if result != 1:
        raise UnknownStatus(f"快手接口未成功（结果码 {result}），可能需要有效网页 Cookie")
    stream = data.get("liveStream")
    if not isinstance(stream, dict) or not stream:
        raise UnknownStatus("快手返回空直播数据，无法确认是否关播")
    if not (stream.get("id") or stream.get("liveStreamId") or stream.get("playUrls")):
        raise UnknownStatus("快手直播字段不完整，无法确认状态")
    author = data.get("author") or data.get("user") or {}
    if not isinstance(author, dict):
        author = {}
    return Snapshot(
        uid,
        True,
        name=_text(author.get("name") or stream.get("userName"), 80),
        title=_text(stream.get("caption") or stream.get("title")),
        live_id=_text(stream.get("id") or stream.get("liveStreamId"), 100),
    )


def parse_userinfo(payload: object, uid: str) -> Snapshot:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise UnknownStatus("快手用户接口返回格式不正确")
    data = payload["data"]
    info = data.get("userInfo")
    if type(data.get("result")) is not int or data["result"] != 1:
        raise UnknownStatus("快手用户接口未成功，无法确认状态")
    if not isinstance(info, dict) or not _text(info.get("name"), 80):
        raise UnknownStatus("快手用户资料为空，无法确认状态")
    if type(info.get("living")) is not bool:
        raise UnknownStatus("快手用户资料缺少有效直播状态")
    return Snapshot(uid, info["living"], name=_text(info["name"], 80))


def parse_profile(page: str, uid: str) -> Snapshot:
    # 先剔除脚本，避免 JS 文案常量中的“尚未开播”造成误判。
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", "", page, flags=re.S | re.I)
    visible = html.unescape(re.sub(r"<[^>]+>", "", visible))
    if any(word in visible for word in ("验证码", "安全验证", "访问过于频繁", "访问受限")):
        raise UnknownStatus("快手页面要求验证或限制访问")
    match = re.search(r"(?:window\.)?__INITIAL_STATE__\s*=\s*", page)
    if match:
        try:
            state, _ = json.JSONDecoder().raw_decode(page[match.end() :])
        except ValueError:
            state = None
        stack = [state]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                author = node.get("author")
                stream = node.get("liveStream")
                if (
                    isinstance(author, dict)
                    and _text(author.get("name"), 80)
                    and isinstance(stream, dict)
                    and (stream.get("id") or stream.get("liveStreamId") or stream.get("playUrls"))
                ):
                    return Snapshot(
                        uid,
                        True,
                        _text(author["name"], 80),
                        _text(stream.get("caption") or stream.get("title")),
                        _text(stream.get("id") or stream.get("liveStreamId"), 100),
                    )
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(node)
    if "错误代码22" in re.sub(r"\s+", "", visible) or "主播尚未开播" in visible:
        return Snapshot(uid, False)
    raise UnknownStatus("网页未提供明确的直播状态，保留上一次检测结果")


class PublicResolver(aiohttp.resolver.ThreadedResolver):
    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET):
        addresses = await super().resolve(host, port, family)
        for record in addresses:
            address = ipaddress.ip_address(record["host"])
            if not address.is_global or getattr(address, "ipv4_mapped", None) is not None:
                raise OSError("快手域名解析到非公网地址，已停止请求")
        return addresses


class KuaishouClient:
    def __init__(self, cookie: str = "", timeout: int = 15):
        if (
            not isinstance(cookie, str)
            or len(cookie) > 16384
            or re.search(r"[\x00-\x1f\x7f]", cookie)
        ):
            raise InvalidInput("Cookie 格式不正确，请仅在插件配置中填写单行请求 Cookie")
        self.cookie = cookie.strip()
        self.timeout = timeout
        self.session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                connector=aiohttp.TCPConnector(resolver=PublicResolver(), limit=4),
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
                },
            )

    async def close(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None
        self.cookie = ""

    async def _get(self, url: str, *, authenticated: bool = False) -> tuple[str, str]:
        await self.start()
        assert self.session is not None
        target = trusted_url(url)
        try:
            for _ in range(6):
                headers = {"Referer": BASE + "/"}
                if authenticated and urlsplit(target).hostname != "live.kuaishou.com":
                    raise UnknownStatus("带凭据的状态请求禁止跳转到其他站点")
                if authenticated and self.cookie:
                    headers["Cookie"] = self.cookie
                async with self.session.get(
                    target, headers=headers, allow_redirects=False
                ) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise UnknownStatus("分享链接跳转缺少目标")
                        if authenticated:
                            raise UnknownStatus("带凭据的状态请求发生跳转，已停止跟随")
                        target = trusted_url(urljoin(target, location))
                        continue
                    if response.status != 200:
                        raise UnknownStatus(f"快手请求返回 HTTP {response.status}")
                    chunks = []
                    size = 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > MAX_BODY:
                            raise UnknownStatus("快手响应过大，已停止读取")
                        chunks.append(chunk)
                    return target, b"".join(chunks).decode("utf-8", errors="replace")
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise UnknownStatus("快手请求超时或网络连接失败") from exc
        raise UnknownStatus("分享链接跳转次数过多")

    async def resolve(self, text: str) -> Target:
        value = input_value(text)
        if ID_PATTERN.fullmatch(value):
            return Target("", f"{BASE}/u/{value}", value)
        uid = principal_from_url(value)
        if uid:
            return Target(value, value, uid)
        resolved, _ = await self._get(value)
        uid = principal_from_url(resolved)
        if not uid:
            raise InvalidInput("链接未跳转到可识别的主播主页或直播间，请复制主播的直播分享链接")
        return Target(value, resolved, uid)

    async def check(self, uid: str) -> Snapshot:
        if not ID_PATTERN.fullmatch(uid):
            raise InvalidInput("无效的主播 principalId")
        api_error: UnknownStatus | None = None
        try:
            _, body = await self._get(
                f"{BASE}/live_api/liveroom/livedetail?principalId={uid}", authenticated=True
            )
            try:
                payload = json.loads(body)
            except ValueError as exc:
                raise UnknownStatus("快手接口返回了非 JSON 页面，可能触发访问验证") from exc
            return parse_detail(payload, uid)
        except (UnknownStatus, InvalidInput) as exc:
            api_error = UnknownStatus(str(exc))
        try:
            _, body = await self._get(
                f"{BASE}/live_api/baseuser/userinfo/byid?caver=2&principalId={uid}",
                authenticated=True,
            )
            try:
                payload = json.loads(body)
            except ValueError as exc:
                raise UnknownStatus("快手用户接口返回了非 JSON 页面") from exc
            return parse_userinfo(payload, uid)
        except (UnknownStatus, InvalidInput):
            pass
        try:
            _, page = await self._get(f"{BASE}/profile/{uid}", authenticated=True)
            return parse_profile(page, uid)
        except (UnknownStatus, InvalidInput):
            raise api_error from None
