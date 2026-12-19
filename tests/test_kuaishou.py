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


def test_account_info_and_follow_parsing(plugin_modules):
    ks = plugin_modules.kuaishou
    info = ks.parse_account_info(
        {"data": {"ownerInfo": {"id": "3xme", "name": "我的快手", "kwaiId": "demo"}}}
    )
    assert info.uid == "3xme" and info.name == "我的快手"
    for payload in (
        {},
        {"data": {}},
        {"data": {"ownerInfo": {"id": "", "name": "空"}}},
        {"data": {"ownerInfo": {"id": "bad id!", "name": "非法"}}},
    ):
        with pytest.raises(ks.UnknownStatus):
            ks.parse_account_info(payload)
    items, cursor = ks.parse_follow_page(
        {
            "data": {
                "list": [
                    {
                        "author": {"id": "alice", "name": "主播A", "description": "简介"},
                        "liveStream": {"id": "s1", "poster": "poster", "caption": "直播标题"},
                    },
                    {"author": {"id": "bad id!", "name": "无效"}},
                    {"author": {"id": "bob", "name": "主播B", "description": "简介B"}},
                    {"author": {"id": "alice", "name": "重复"}},
                    {"id": "carol", "name": "主播C"},
                ],
                "pcursor": "next-page",
            }
        }
    )
    assert [item["uid"] for item in items] == ["alice", "bob", "carol"]
    assert items[0]["live"] is True and items[0]["title"] == "直播标题"
    assert items[1]["live"] is False and items[1]["title"] == "简介B"
    assert items[2]["uid"] == "carol" and items[2]["name"] == "主播C"
    assert cursor == "next-page"
    empty, cursor = ks.parse_follow_page({"data": {"list": [], "pcursor": 123}})
    assert empty == [] and cursor == "no_more"
    with pytest.raises(ks.UnknownStatus):
        ks.parse_follow_page({"data": {"pcursor": "no_more"}})


def test_fetch_follows_merges_living_and_paginates(plugin_modules):
    ks = plugin_modules.kuaishou

    async def run():
        client = ks.KuaishouClient("synthetic-cookie")
        calls = []

        async def post(url, payload):
            calls.append((url, payload, client.cookie))
            assert payload == {}
            return url, json.dumps({"data": {"ownerInfo": {"id": "me01", "name": "我的账号"}}})

        async def get(url, *, authenticated=False):
            assert authenticated is True and client.cookie == "synthetic-cookie"
            if url.endswith("/live_api/follow/living"):
                return url, json.dumps(
                    {
                        "data": {
                            "list": [
                                {
                                    "author": {"id": "bob", "name": "B"},
                                    "liveStream": {
                                        "id": "live1",
                                        "poster": "p",
                                        "caption": "正在直播",
                                    },
                                }
                            ]
                        }
                    }
                )
            calls.append((url, None, client.cookie))
            if url.endswith("pcursor="):
                return url, json.dumps(
                    {
                        "data": {
                            "list": [
                                {"author": {"id": "alice", "name": "A"}},
                                {"author": {"id": "bob", "name": "B"}},
                            ],
                            "pcursor": "page2",
                        }
                    }
                )
            assert url.endswith("pcursor=page2")
            return url, json.dumps(
                {
                    "data": {
                        "list": [
                            {"author": {"id": "carol", "name": "C"}},
                            {"author": {"id": "bob", "name": "重复"}},
                        ],
                        "pcursor": "no_more",
                    }
                }
            )

        client._post_json = post
        client._get = get
        info = await client.account_info()
        assert info.uid == "me01" and info.name == "我的账号"
        assert calls[0][0].endswith("/live_api/baseuser/userinfo")
        result = await client.fetch_follows()
        assert result["total"] == 3 and result["live"] == 1
        assert result["partial"] is False and result["warning"] == ""
        assert result["account"] == {"uid": "me01", "name": "我的账号"}
        by_uid = {item["uid"]: item for item in result["items"]}
        assert by_uid["bob"]["live"] is True and by_uid["bob"]["title"] == "正在直播"
        assert by_uid["alice"]["live"] is False and by_uid["carol"]["live"] is False
        assert result["items"][0]["uid"] == "bob"

    asyncio.run(run())


def test_fetch_follows_rejects_expired_cookie_and_partial_fallback(plugin_modules):
    ks = plugin_modules.kuaishou

    async def run():
        client = ks.KuaishouClient("synthetic-cookie")

        async def post(url, _payload):
            return url, json.dumps(
                {
                    "data": {
                        "ownerInfo": {},
                        "kshellBalance": {"error_msg": "当前登录失效，请重新登录"},
                    }
                }
            )

        client._post_json = post
        with pytest.raises(ks.UnknownStatus):
            await client.fetch_follows()

        async def ok_post(url, _payload):
            return url, json.dumps({"data": {"ownerInfo": {"id": "me01", "name": "我"}}})

        async def get(url, *, authenticated=False):
            assert authenticated is True
            if "follow/living" in url:
                raise ks.UnknownStatus("直播关注接口受限")
            return url, json.dumps(
                {
                    "data": {
                        "list": [
                            {"author": {"id": "alice", "name": "A"}},
                            {
                                "author": {"id": "bob", "name": "B"},
                                "liveStream": {"id": "s1", "poster": "p"},
                            },
                        ],
                        "pcursor": "no_more",
                    }
                }
            )

        client._post_json = ok_post
        client._get = get
        result = await client.fetch_follows()
        assert result["total"] == 2
        assert "直播中的关注读取失败" in result["warning"]
        by_uid = {item["uid"]: item for item in result["items"]}
        assert by_uid["bob"]["live"] is True and by_uid["alice"]["live"] is False

        async def fail_get(_url, *, authenticated=False):
            raise ks.UnknownStatus("受限")

        client._get = fail_get
        with pytest.raises(ks.UnknownStatus):
            await client.fetch_follows()

    asyncio.run(run())


def test_post_json_refuses_non_live_host_with_cookie(plugin_modules):
    ks = plugin_modules.kuaishou

    async def run():
        client = ks.KuaishouClient("synthetic-cookie")
        try:
            with pytest.raises(ks.UnknownStatus):
                await client._post_json("https://www.kuaishou.com/live_api/baseuser/userinfo", {})
            with pytest.raises(ks.InvalidInput):
                await client._post_json("https://evil.example/collect", {})
            assert client.cookie == "synthetic-cookie"
        finally:
            await client.close()

    asyncio.run(run())
