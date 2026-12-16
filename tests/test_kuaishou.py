import asyncio
import json

import pytest


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://live.kuaishou.com/profile/alice", "alice"),
        ("https://live.kuaishou.com/u/alice?x=1", "alice"),
        ("https://v3.m.chenzhongtech.com/fw/live/alice", "alice"),
        ("https://www.kuaishou.com/profile/some-handle", None),
        ("https://www.kuaishou.com/short-video/photo-id", None),
        ("https://live.kuaishou.com/?liveStreamId=wrong", None),
    ],
)
def test_principal_is_not_a_photo_or_display_handle(plugin_modules, url, expected):
    assert plugin_modules.kuaishou.principal_from_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://kuaishou.com.evil.example/u/alice",
        "https://evil.example/fw/live/alice",
        "http://127.0.0.1/u/alice",
        "https://live.kuaishou.com:8443/u/alice",
        "https://user@live.kuaishou.com/u/alice",
        "file:///tmp/test",
    ],
)
def test_untrusted_urls_rejected(plugin_modules, url):
    with pytest.raises(plugin_modules.kuaishou.InvalidInput):
        plugin_modules.kuaishou.trusted_url(url)


def test_risk_and_empty_stream_are_unknown(plugin_modules):
    ks = plugin_modules.kuaishou
    for payload in (
        {},
        {"data": {"result": 2, "liveStream": {}}},
        {"data": {"result": 1, "liveStream": None}},
        {"data": {"result": 1, "liveStream": {"caption": "unknown"}}},
        {"data": {"result": True, "liveStream": {"id": "abc"}}},
    ):
        with pytest.raises(ks.UnknownStatus):
            ks.parse_detail(payload, "alice")
    assert ks.parse_detail({"data": {"result": 22}}, "alice").live is False
    assert ks.parse_detail({"data": {"result": 671}}, "alice").live is False
    snapshot = ks.parse_detail(
        {"data": {"result": 1, "liveStream": {"id": "stream", "caption": "标题"}}}, "alice"
    )
    assert snapshot.live is True and snapshot.title == "标题"


def test_userinfo_requires_success_and_real_author(plugin_modules):
    ks = plugin_modules.kuaishou
    for result, info in (
        (2, {"name": "主播", "living": False}),
        (1, {"name": "", "living": False}),
        (1, {"name": "主播", "living": "false"}),
    ):
        with pytest.raises(ks.UnknownStatus):
            ks.parse_userinfo({"data": {"result": result, "userInfo": info}}, "alice")
    assert not ks.parse_userinfo(
        {"data": {"result": 1, "userInfo": {"name": "主播", "living": False}}}, "alice"
    ).live


def test_profile_does_not_treat_placeholder_as_offline(plugin_modules):
    ks = plugin_modules.kuaishou
    state = {"authorInfoById": {"userInfo": {"name": "", "living": False}}}
    page = "<script>window.__INITIAL_STATE__=" + json.dumps(state) + ";</script>"
    with pytest.raises(ks.UnknownStatus):
        ks.parse_profile(page, "alice")
    with pytest.raises(ks.UnknownStatus):
        ks.parse_profile('<script>const hint="主播尚未开播";</script>', "alice")
    with pytest.raises(ks.UnknownStatus):
        ks.parse_profile("<p>安全验证</p><p>主播尚未开播</p>", "alice")
    assert not ks.parse_profile("<p>主播尚未开播</p>", "alice").live
    state = {"room": {"author": {"name": "主播"}, "liveStream": {"id": "stream"}}}
    page = "<script>window.__INITIAL_STATE__=" + json.dumps(state) + ";</script>"
    assert ks.parse_profile(page, "alice").live


def test_lite_short_share_and_query_fallback(plugin_modules):
    ks = plugin_modules.kuaishou

    async def run():
        client = ks.KuaishouClient()

        async def get(url, **_kwargs):
            if "v.kuaishou.com" in url:
                assert url == "https://v.kuaishou.com/abcd"
                return "https://v3.m.chenzhongtech.com/fw/live/alice", ""
            if "livedetail" in url:
                return url, '{"data":{"result":2}}'
            if "userinfo" in url:
                return url, json.dumps(
                    {"data": {"result": 1, "userInfo": {"name": "主播", "living": True}}}
                )
            raise AssertionError("unexpected page fallback")

        client._get = get
        target = await client.resolve("主播正在直播 https://v.kuaishou.com/abcd，快来")
        assert target.principal_id == "alice"
        assert target.resolved_url.startswith("https://v3.m.")
        assert (await client.check("alice")).live

    asyncio.run(run())


def test_http_redirect_does_not_leak_cookie_and_blocks_external_host(plugin_modules):
    ks = plugin_modules.kuaishou

    class Body:
        async def iter_chunked(self, _size):
            yield b"{}"

    class Response:
        def __init__(self, status, location=None):
            self.status = status
            self.headers = {"Location": location} if location else {}
            self.content = Body()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        closed = False

        def __init__(self, responses):
            self.responses = iter(responses)
            self.calls = []

        def get(self, url, *, headers, allow_redirects):
            self.calls.append((url, headers, allow_redirects))
            return next(self.responses)

    async def run():
        client = ks.KuaishouClient(cookie="test-session")
        session = Session([Response(302, "https://v.kuaishou.com/share"), Response(200)])
        client.session = session
        await client._get("https://live.kuaishou.com/u/alice")
        assert all("Cookie" not in call[1] for call in session.calls)
        assert all(call[2] is False for call in session.calls)
        session = Session([Response(200)])
        client.session = session
        await client._get("https://live.kuaishou.com/profile/alice", authenticated=True)
        assert session.calls[0][1]["Cookie"] == "test-session"
        session = Session([Response(302, "https://v.kuaishou.com/share")])
        client.session = session
        with pytest.raises(ks.UnknownStatus):
            await client._get("https://live.kuaishou.com/profile/alice", authenticated=True)
        assert len(session.calls) == 1
        session = Session([Response(302, "http://127.0.0.1/internal")])
        client.session = session
        with pytest.raises(ks.InvalidInput):
            await client._get("https://v.kuaishou.com/share")
        assert len(session.calls) == 1

    asyncio.run(run())


def test_check_untrusted_redirect_is_unknown_not_offline(plugin_modules):
    ks = plugin_modules.kuaishou

    async def run():
        client = ks.KuaishouClient()

        async def get(_url, **_kwargs):
            raise ks.InvalidInput("跳转目标不受支持")

        client._get = get
        with pytest.raises(ks.UnknownStatus):
            await client.check("alice")

    asyncio.run(run())
