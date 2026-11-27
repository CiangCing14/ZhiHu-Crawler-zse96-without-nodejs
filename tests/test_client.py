"""Offline tests for cookie login, session persistence and the activity crawl.

A fake transport stands in for the network: every call is answered by a tiny
in-memory Zhihu, and every outgoing request is checked to carry a signature that
actually verifies against the URL that was requested.
"""

import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zhihu_zse96 import signature  # noqa: E402
from zhihu_zse96.client import (  # noqa: E402
    SessionExpired,
    ZhihuClient,
    summarize_activity,
)
from zhihu_zse96.session import (  # noqa: E402
    ZhihuSession,
    parse_cookie_input,
    parse_cookie_json,
    parse_cookie_string,
)
from zhihu_zse96.transport import Response  # noqa: E402

USER = "zhihuadmin"
D_C0 = "ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128"
COOKIE = f"z_c0=2|1:0|10:1667|4:z_c0|abc; d_c0={D_C0}; _xsrf=xyz"

ITEMS = [
    {
        "id": f"act{i}",
        "verb": "MEMBER_VOTEUP_ANSWER" if i % 2 else "MEMBER_CREATE_ARTICLE",
        "created_time": 1700000000 - i * 86400,
        "actor": {"name": "张三"},
        "target": {
            "type": "answer",
            "id": 1000 + i,
            "title": "",
            "excerpt": f"  第 {i} 条   动态 ",
            "url": f"https://www.zhihu.com/question/1/answer/{1000 + i}",
            "question": {"title": f"问题 {i}", "url": "https://www.zhihu.com/question/1"},
            "voteup_count": i,
            "comment_count": i * 2,
        },
    }
    for i in range(5)
]


ANSWERS = [
    {
        "id": 9000 + i,
        "created_time": 1690000000 - i * 86400,
        "updated_time": 1690000000 - i * 86400,
        "excerpt": f"回答 {i}",
        "title": "",
        "url": f"https://www.zhihu.com/question/2/answer/{9000 + i}",
        "question": {"title": f"问题B {i}", "url": "https://www.zhihu.com/question/2"},
        "voteup_count": 10 - i,
        "comment_count": i,
    }
    for i in range(3)
]


MOMENTS = [
    {
        "id": str(1795776362453 - i * 100000),
        "type": "feed",
        "verb": "MEMBER_VOTEUP_ANSWER",
        "action_text": "赞同了回答",
        "created_time": 1795776362 - i * 600,
        "actor": {"name": "龚格晟"},
        "target": {
            "id": str(1923762838909985800 + i),
            "type": "answer",
            "url": f"https://api.zhihu.com/answers/{1923762838909985800 + i}",
            "voteup_count": 100 - i,
            "comment_count": i,
            "excerpt": f"  卡片 {i} 的摘要 ",
            "question": {"title": f"问题C {i}", "id": "1"},
        },
    }
    for i in range(5)
]


class FakeTransport:
    """Answers ``/api/v4/members/<user>/activities`` with paged ITEMS."""

    name = "fake"

    def __init__(self, items=None, me=None, login_error=False, answers=None,
                 moments=None, challenge_once=False, force_login=False):
        self.items = list(ITEMS if items is None else items)
        self.answers = list(ANSWERS if answers is None else answers)
        self.moments_items = list(MOMENTS if moments is None else moments)
        self.challenge_once = challenge_once
        self.force_login = force_login
        self.me = me or {"name": "张三", "url_token": USER, "id": "u1"}
        self.login_error = login_error
        self.calls = []

    @staticmethod
    def _page(items, offset, limit, base):
        chunk = items[offset : offset + limit]
        end = offset + limit >= len(items)
        nxt = "" if end else f"{base}?limit={limit}&offset={offset + limit}"
        return {"data": chunk, "paging": {"is_end": end, "next": nxt}}

    def request(self, method, url, headers=None, timeout=15):
        headers = dict(headers or {})
        self.calls.append({"url": url, "headers": headers})
        if self.challenge_once:
            self.challenge_once = False
            return Response(
                403, {"Content-Type": "text/html"},
                '<html><head><meta id="zh-zse-ck" content="abc123"></head>'
                "<body>zse_ck</body></html>",
                url,
            )
        if self.login_error:
            return Response(
                403,
                {},
                json.dumps({"error": {"code": 40353, "need_login": True,
                                      "message": "请您登录后查看更多专业优质内容。"}}),
                url,
            )
        path = urllib.parse.urlparse(url)
        if path.path == "/api/v4/me":
            return Response(200, {}, json.dumps(self.me), url)
        base = f"https://www.zhihu.com{path.path}"
        qs = urllib.parse.parse_qs(path.query)
        offset = int(qs.get("offset", ["0"])[0])
        limit = int(qs.get("limit", ["20"])[0])
        if path.path == f"/api/v4/members/{USER}/activities":
            payload = self._page(self.items, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v3/moments/{USER}/activities":
            if self.force_login:
                return Response(200, {}, json.dumps({"data": [], "paging": {"need_force_login": True, "is_end": True}}), url)
            page = int(qs.get("page_num", ["1"])[0])
            chunk = self.moments_items[(page - 1) * 2 : page * 2]
            end = page * 2 >= len(self.moments_items)
            nxt = (
                ""
                if end
                else f"{base}?offset={chunk[-1]['created_time'] if chunk else 0}&page_num={page + 1}"
            )
            return Response(200, {}, json.dumps({"data": chunk, "paging": {"is_end": end, "next": nxt}}), url)
        if path.path == f"/api/v4/members/{USER}/answers":
            payload = self._page(self.answers, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        return Response(404, {}, json.dumps({"error": {"code": 404, "message": "nope"}}), url)


class CookieParsingTests(unittest.TestCase):
    def test_browser_header(self):
        self.assertEqual(
            parse_cookie_string("a=1; b=2=3; Path=/; Secure"),
            {"a": "1", "b": "2=3"},
        )

    def test_json_export(self):
        payload = [{"name": "z_c0", "value": "t"}, {"name": "d_c0", "value": "d"}]
        self.assertEqual(parse_cookie_json(payload), {"z_c0": "t", "d_c0": "d"})
        self.assertEqual(parse_cookie_json({"cookies": payload})["d_c0"], "d")

    def test_file_input(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("z_c0=t; d_c0=d|1")
            path = fh.name
        try:
            self.assertEqual(parse_cookie_input(path), {"z_c0": "t", "d_c0": "d|1"})
        finally:
            os.remove(path)


class SessionStoreTests(unittest.TestCase):
    def test_roundtrip_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s", "session.json")
            s = ZhihuSession.from_cookie_input(COOKIE)
            self.assertTrue(s.logged_in)
            s.meta["url_token"] = USER
            s.save(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            again = ZhihuSession.load(path)
            self.assertIsNotNone(again)
            self.assertEqual(again.z_c0, s.z_c0)
            self.assertEqual(again.d_c0, s.d_c0)
            self.assertEqual(again.meta["url_token"], USER)

    def test_set_cookie_rotation(self):
        s = ZhihuSession(cookies={"d_c0": "old"})
        changed = s.merge_set_cookie(
            ["d_c0=new|1699999999; Max-Age=3600; Path=/", "BEC=abc; Path=/"]
        )
        self.assertTrue(changed)
        self.assertEqual(s.d_c0, "new|1699999999")
        self.assertIn("BEC", s.cookies)
        self.assertNotIn("Max-Age", s.cookies)


class ClientLoginTests(unittest.TestCase):
    def test_login_saves_and_reloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "session.json")
            transport = FakeTransport()
            client = ZhihuClient(session_path=path, transport=transport)
            me = client.login_with_cookie(COOKIE)
            self.assertEqual(me["url_token"], USER)
            self.assertTrue(os.path.exists(path))
            self.assertTrue(client.status()["logged_in"])

            # a brand-new client picks the cookie up from disk
            again = ZhihuClient(session_path=path, transport=FakeTransport())
            self.assertTrue(again.logged_in)
            self.assertEqual(again.session.meta.get("url_token"), USER)

    def test_login_rejects_cookie_without_ticket(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = ZhihuClient(
                session_path=os.path.join(tmp, "session.json"), transport=FakeTransport()
            )
            with self.assertRaises(ValueError):
                client.login_with_cookie(f"d_c0={D_C0}; _xsrf=1")

    def test_dead_cookie_raises_session_expired(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = ZhihuClient(
                session_path=os.path.join(tmp, "s.json"),
                transport=FakeTransport(login_error=True),
            )
            with self.assertRaises(SessionExpired):
                client.login_with_cookie(COOKIE)

    def test_logout_removes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "session.json")
            client = ZhihuClient(session_path=path, transport=FakeTransport())
            client.login_with_cookie(COOKIE)
            self.assertTrue(os.path.exists(path))
            client.logout()
            self.assertFalse(os.path.exists(path))
            self.assertFalse(client.logged_in)


class ActivityCrawlTests(unittest.TestCase):
    def _client(self, tmp, **kw):
        transport = FakeTransport(**kw)
        return ZhihuClient(
            session_path=os.path.join(tmp, "session.json"),
            transport=transport,
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
        )

    def test_every_request_is_correctly_signed(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            list(client.iter_activities(USER, page_size=2))
            self.assertGreaterEqual(len(client.transport.calls), 3)
            for call in client.transport.calls:
                path = urllib.parse.urlparse(call["url"]).path
                query = urllib.parse.urlparse(call["url"]).query
                full = f"{path}?{query}" if query else path
                self.assertTrue(
                    signature.verify_signature(
                        call["headers"]["x-zse-96"], full, D_C0
                    ),
                    f"bad signature for {full}",
                )
                self.assertIn("z_c0=", call["headers"]["Cookie"])

    def test_pagination_collects_all_items_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            got = list(client.iter_activities(USER, page_size=2))
            self.assertEqual([i["id"] for i in got], [i["id"] for i in ITEMS])

    def test_resume_from_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "crawl.state.json")
            client = self._client(tmp)
            first = list(client.iter_activities(USER, page_size=2, limit=2, state_path=state))
            self.assertEqual(len(first), 2)
            self.assertTrue(os.path.exists(state))
            # second run continues instead of restarting
            client2 = self._client(tmp)
            rest = list(client2.iter_activities(USER, page_size=2, state_path=state))
            self.assertEqual([i["id"] for i in rest][0], ITEMS[2]["id"])

    def test_since_stops_crawl(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            cutoff = ITEMS[3]["created_time"]  # keep items 0..3
            got = list(client.iter_activities(USER, page_size=2, since=cutoff))
            self.assertEqual([i["id"] for i in got], [i["id"] for i in ITEMS[:4]])

    def test_export_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            out = os.path.join(tmp, "out", "activities.jsonl")
            summary = client.export_activities(USER, out, page_size=2)
            self.assertEqual(summary["items"], len(MOMENTS))
            self.assertEqual(summary["newest"], MOMENTS[0]["created_time"])
            self.assertEqual(summary["oldest"], MOMENTS[-1]["created_time"])
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertEqual(len(rows), len(MOMENTS))
            self.assertEqual(rows[0]["id"], MOMENTS[0]["id"])
            self.assertEqual(rows[0]["title"], "问题C 0")
            self.assertEqual(rows[0]["excerpt"], "卡片 0 的摘要")
            self.assertTrue(rows[0]["url"].startswith("https://www.zhihu.com/answer/"))
            self.assertEqual(rows[0]["verb"], "MEMBER_VOTEUP_ANSWER")
            self.assertEqual(rows[0]["created_at"][:4], "2026")

    def test_export_appends_instead_of_overwriting(self):
        """A second (incremental) export must not wipe the history already written."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.jsonl")
            client = self._client(tmp)
            first = client.export_activities(USER, out, page_size=2)
            self.assertEqual(first["items"], len(MOMENTS))
            self.assertFalse(first["appended"])

            fresh = dict(MOMENTS[0])
            fresh = json.loads(json.dumps(fresh))
            fresh["id"] = "1795776999999"
            fresh["created_time"] = MOMENTS[0]["created_time"] + 7200
            second = self._client(tmp, moments=[fresh] + MOMENTS).export_activities(
                USER, out, page_size=2
            )
            self.assertEqual(second["items"], 1)
            self.assertTrue(second["appended"])
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertEqual(len(rows), len(MOMENTS) + 1)
            self.assertEqual(rows[-1]["id"], "1795776999999")
            # a third run has nothing new (caught up) and must not duplicate rows
            third = self._client(tmp, moments=[fresh] + MOMENTS).export_activities(
                USER, out, page_size=2
            )
            self.assertEqual(third["items"], 0)
            with open(out, encoding="utf-8") as fh:
                self.assertEqual(len(fh.readlines()), len(MOMENTS) + 1)

    def test_summarize_strips_whitespace(self):
        row = summarize_activity(ITEMS[0])
        self.assertEqual(row["excerpt"], "第 0 条 动态")
        self.assertEqual(row["title"], "问题 0")
        self.assertEqual(row["author"], "张三")


class MemberContentTests(unittest.TestCase):
    def _client(self, tmp, **kw):
        return ZhihuClient(
            session_path=os.path.join(tmp, "session.json"),
            transport=FakeTransport(**kw),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
        )

    def test_answers_pagination(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            got = list(client.iter_member_answers(USER, page_size=2))
            self.assertEqual([a["id"] for a in got], [a["id"] for a in ANSWERS])
            # the signed path must be the answers endpoint, not activities
            self.assertTrue(
                all("/answers" in c["url"] for c in client.transport.calls)
            )

    def test_export_member_content_merges_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            out = os.path.join(tmp, "content.jsonl")
            summary = client.export_member_content(
                USER, out, kinds=("answers",), page_size=2
            )
            self.assertEqual(summary["items"], len(ANSWERS))
            self.assertEqual(summary["per_kind"], {"answers": len(ANSWERS)})
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertEqual(rows[0]["kind"], "answers")
            self.assertEqual(rows[0]["title"], "问题B 0")

    def test_unknown_kind_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            with self.assertRaises(ValueError):
                client.export_member_content(USER, os.path.join(tmp, "x.jsonl"), kinds=("videos",))

    def test_incremental_after_caught_up(self):
        """After a full walk the state is 'caught_up': later runs only fetch newer items."""
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "crawl.state.json")
            client = self._client(tmp)
            self.assertEqual(len(list(client.iter_activities(USER, page_size=2, state_path=state))), len(ITEMS))
            self.assertEqual(list(client.iter_activities(USER, page_size=2, state_path=state)), [])

            fresh = {
                "id": "act_new",
                "verb": "MEMBER_ANSWER_QUESTION",
                "created_time": ITEMS[0]["created_time"] + 3600,
                "actor": {"name": "张三"},
                "target": {"type": "answer", "id": 4242, "excerpt": "新动态",
                           "url": "https://www.zhihu.com/question/9/answer/4242"},
            }
            client2 = self._client(tmp, items=[fresh] + ITEMS)
            got = list(client2.iter_activities(USER, page_size=2, state_path=state))
            self.assertEqual([i["id"] for i in got], ["act_new"])

    def test_empty_feed_without_login_raises(self):
        """An unauthenticated feed answers 200 + {'data': []}; treat it as 'need login'."""
        with tempfile.TemporaryDirectory() as tmp:
            client = ZhihuClient(
                session_path=os.path.join(tmp, "s.json"),
                transport=FakeTransport(items=[]),
                session=ZhihuSession(cookies={"d_c0": D_C0}),
                polite_delay=0,
            )
            with self.assertRaises(SessionExpired):
                list(client.iter_activities(USER, page_size=2))


class MomentsTests(unittest.TestCase):
    def _client(self, tmp, **kw):
        return ZhihuClient(
            session_path=os.path.join(tmp, "session.json"),
            transport=FakeTransport(**kw),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
        )

    def test_follows_page_num_and_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            got = list(client.iter_moments(USER))
            self.assertEqual([m["id"] for m in got], [m["id"] for m in MOMENTS])
            urls = [c["url"] for c in client.transport.calls]
            self.assertTrue(all("/api/v3/moments/" in u for u in urls))
            self.assertIn("page_num=1", urls[0])
            self.assertIn("page_num=2", urls[1])
            self.assertIn("offset=", urls[1])

    def test_every_moments_request_is_signed(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            list(client.iter_moments(USER))
            for call in client.transport.calls:
                parsed = urllib.parse.urlparse(call["url"])
                full = f"{parsed.path}?{parsed.query}"
                self.assertTrue(
                    signature.verify_signature(call["headers"]["x-zse-96"], full, D_C0),
                    f"bad signature for {full}",
                )

    def test_force_login_raises_session_expired(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp, force_login=True)
            with self.assertRaises(SessionExpired):
                list(client.iter_moments(USER))

    def test_canonical_url_rewrite(self):
        from zhihu_zse96.client import canonical_url

        self.assertEqual(
            canonical_url({"type": "answer", "id": "1", "url": "https://api.zhihu.com/answers/1"}),
            "https://www.zhihu.com/answer/1",
        )
        self.assertEqual(
            canonical_url({"type": "article", "id": "9"}), "https://zhuanlan.zhihu.com/p/9"
        )
        self.assertEqual(
            canonical_url({"type": "unknown", "url": "https://api.zhihu.com/x/2"}),
            "https://www.zhihu.com/x/2",
        )


class SessionDefaultsTests(unittest.TestCase):
    def test_session_path_defaults_instead_of_none(self):
        from zhihu_zse96.session import DEFAULT_PATH

        client = ZhihuClient(transport=FakeTransport(), autosave=False)
        self.assertEqual(client.session_path, DEFAULT_PATH)
        self.assertIsNotNone(client.session_path)

    def test_explicit_none_loads_the_default_session(self):
        """``--session`` omitted passes None; that must load the default file, not skip it."""
        from zhihu_zse96 import client as cmod

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "session.json")
            ZhihuSession(cookies={"z_c0": "ticket", "d_c0": D_C0}).save(path)
            old = cmod.DEFAULT_SESSION_PATH
            cmod.DEFAULT_SESSION_PATH = path
            try:
                client = ZhihuClient(session_path=None, transport=FakeTransport(), autosave=False)
                self.assertEqual(client.session_path, path)
                self.assertTrue(client.logged_in)
                self.assertEqual(client.d_c0, D_C0)
            finally:
                cmod.DEFAULT_SESSION_PATH = old

    def test_anonymous_jar_cannot_clobber_stored_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "session.json")
            ZhihuSession(cookies={"z_c0": "ticket", "d_c0": D_C0}).save(path)
            client = ZhihuClient(
                session_path=path, session=ZhihuSession(cookies={}), transport=FakeTransport()
            )
            client.session.update({"d_c0": "anon"})  # bootstrap-like anonymous mutation
            client._save()
            with open(path, encoding="utf-8") as fh:
                self.assertIn("z_c0", json.load(fh)["cookies"])

    def test_stale_zse_ck_is_dropped_and_retried(self):
        """A stale __zse_ck makes Zhihu answer 403 + a challenge page; drop it and retry."""
        with tempfile.TemporaryDirectory() as tmp:
            transport = FakeTransport(challenge_once=True)
            client = ZhihuClient(
                session_path=os.path.join(tmp, "s.json"),
                transport=transport,
                session=ZhihuSession(cookies={"z_c0": "ticket", "d_c0": D_C0, "__zse_ck": "005_stale"}),
            )
            me = client.me()
            self.assertEqual(me["url_token"], USER)
            self.assertNotIn("__zse_ck", client.session.cookies)
            self.assertEqual(len(transport.calls), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
