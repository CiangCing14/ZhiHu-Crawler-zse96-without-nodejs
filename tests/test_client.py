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
    StopRequest,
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


ARTICLES = [
    {
        "id": str(685050998 + i),
        "type": "article",
        "title": f"文章 {i}",
        "excerpt": f"  文章摘要 {i} ",
        "created": str(1709467241 - i * 1000),
        "updated": str(1709467241 - i * 1000),
        "voteup_count": 10 + i,
        "comment_count": i,
        "url": f"http://zhuanlan.zhihu.com/p/{685050998 + i}",
        "author": {"name": "张三"},
    }
    for i in range(3)
]

PINS = [
    {
        "id": str(2109669075743987553 + i),
        "type": "pin",
        "created": str(1795764303 - i * 1000),
        "updated": str(1795764303 - i * 1000),
        "like_count": 2 + i,
        "comment_count": i,
        "content": [{"title": "", "content": f"想法正文 {i} <b>加粗</b>"}],
        "url": f"https://www.zhihu.com/pin/{2109669075743987553 + i}?native=0",
        "author": {"name": "张三"},
    }
    for i in range(3)
]


QUESTIONS = [
    {
        "id": str(647441640 + i),
        "type": "question",
        "question_type": "normal",
        "title": f"问题 {i}",
        "url": f"http://www.zhihu.com/api/v4/questions/{647441640 + i}",
        "created": 1709790260 - i * 1000,
        "updated_time": 1709790391 - i * 1000,
    }
    for i in range(2)
]

ZVIDEOS = [
    {
        "id": str(1430161932943331328 + i),
        "title": f"视频 {i}",
        "url": f"https://www.zhihu.com/api/v4/zvideos/{1430161932943331328 + i}",
        "published_at": 1633757628 - i * 1000,
        "voteup_count": 41 + i,
        "comment_count": i,
        "play_count": 5714 + i,
        "excerpt": f"视频简介 {i}",
    }
    for i in range(2)
]

COLLECTIONS = [
    {
        "id": 186736956 + i,
        "type": "collection",
        "title": f"收藏夹 {i}",
        "url": f"https://api.zhihu.com/collections/{186736956 + i}",
        "description": f"说明 {i}",
        "item_count": 447 + i,
        "follower_count": 3 + i,
        "created_time": 1505650569 - i * 1000,
    }
    for i in range(2)
]

FOLLOWEES = [
    {
        "id": f"u{i}",
        "url_token": f"user-{i}",
        "name": f"关注的人 {i}",
        "headline": f"签名 {i}",
        "url": f"https://www.zhihu.com/api/v4/people/user-{i}",
    }
    for i in range(2)
]

CONTRIBUTIONS = [
    {
        "column": {
            "id": f"c_{1571548056784351232 + i}",
            "type": "column",
            "title": f"专栏 {i}",
            "url": f"http://www.zhihu.com/api/v4/columns/c_{1571548056784351232 + i}",
            "updated": 1667466254 - i * 1000,
        },
        "contributions_count": 3 + i,
    }
    for i in range(2)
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
            "content": f"<p>正文第一段 {i}</p><p>正文第二段 {i}</p>",
            "question": {"title": f"问题C {i}", "id": "1"},
        },
    }
    for i in range(5)
]


class FakeTransport:
    """Answers ``/api/v4/members/<user>/activities`` with paged ITEMS."""

    name = "fake"

    def __init__(self, items=None, me=None, login_error=False, answers=None,
                 moments=None, articles=None, pins=None, questions=None,
                 zvideos=None, collections=None, followees=None, contributions=None,
                 challenge_once=False, force_login=False, hook=None):
        self.items = list(ITEMS if items is None else items)
        self.answers = list(ANSWERS if answers is None else answers)
        self.moments_items = list(MOMENTS if moments is None else moments)
        self.articles = list(ARTICLES if articles is None else articles)
        self.pins = list(PINS if pins is None else pins)
        self.questions = list(QUESTIONS if questions is None else questions)
        self.zvideos = list(ZVIDEOS if zvideos is None else zvideos)
        self.collections = list(COLLECTIONS if collections is None else collections)
        self.followees = list(FOLLOWEES if followees is None else followees)
        self.contributions = list(CONTRIBUTIONS if contributions is None else contributions)
        self.challenge_once = challenge_once
        self.force_login = force_login
        self.hook = hook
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
        if self.hook:
            self.hook(url)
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
        # real server: any x-zse-93 on a v4 member route -> 10003; unsigned works
        if "x-zse-93" in headers and (
            path.path.endswith("/answers")
            or path.path.endswith("/articles")
            or path.path.endswith("/questions")
            or path.path.endswith("/zvideos")
            or path.path.startswith("/api/v4/v2/pins/")
        ):
            return Response(
                403, {},
                json.dumps({"error": {"code": 10003, "message": "请求参数异常，请升级客户端后重试。"}}),
                url,
            )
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
            payload["paging"]["totals"] = len(self.answers)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/members/{USER}/articles":
            payload = self._page(self.articles, offset, limit, base)
            payload["paging"]["totals"] = len(self.articles)
            return Response(200, {}, json.dumps(payload), url)
        if path.path.startswith("/api/v4/answers/"):
            ident = path.path.rsplit("/", 1)[-1]
            body = {
                "id": ident,
                "type": "answer",
                "content": "<p>完整正文第一段</p><p>完整正文第二段</p>",
                "excerpt": "完整摘要",
            }
            return Response(200, {}, json.dumps(body), url)
        if path.path.startswith("/api/v4/articles/"):
            ident = path.path.rsplit("/", 1)[-1]
            body = {"id": ident, "type": "article", "content": "<p>文章完整正文</p>"}
            return Response(200, {}, json.dumps(body), url)
        if path.path == f"/api/v4/members/{USER}/questions":
            payload = self._page(self.questions, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/members/{USER}/zvideos":
            payload = self._page(self.zvideos, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/people/{USER}/collections":
            payload = self._page(self.collections, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/members/{USER}/followees":
            payload = self._page(self.followees, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/members/{USER}/column-contributions":
            payload = self._page(self.contributions, offset, limit, base)
            return Response(200, {}, json.dumps(payload), url)
        if path.path == f"/api/v4/v2/pins/{USER}/moments":
            payload = self._page(self.pins, offset, limit, base)
            payload["paging"]["totals"] = len(self.pins)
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

    def test_state_count_matches_rows_written(self):
        """The计数器 must equal real rows, not re-fetched duplicates from a resumed page."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.jsonl")
            client = self._client(tmp)
            first = client.export_activities(USER, out, page_size=2, limit=3)
            self.assertEqual(first["items"], 3)
            self.assertEqual(first["rows"], 3)

            # resume: the paginator re-reads a page (some ids repeat), so only the
            # genuinely new rows may be counted
            second = self._client(tmp).export_activities(USER, out, page_size=2, limit=2)
            self.assertGreaterEqual(second["items"], 1)
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            # the resumed page re-yields an already-written row; it must be skipped
            self.assertEqual(len(rows), 4)
            self.assertEqual(len({r["id"] for r in rows}), len(rows))
            self.assertEqual(second["rows"], len(rows))

            with open(out + ".state.json", encoding="utf-8") as fh:
                state = json.load(fh)
            self.assertEqual(
                state["count"], len(rows), "state count must match the file, not fetched items"
            )

    def test_missing_output_restarts_instead_of_resuming_midhistory(self):
        """A state file without its JSONL must not resume at a later page."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.jsonl")
            with open(out + ".state.json", "w", encoding="utf-8") as fh:
                json.dump({"mode": "caught_up", "page_num": 3, "count": 5, "newest_seen": 1}, fh)
            summary = self._client(tmp).export_activities(USER, out, page_size=2)
            self.assertTrue(summary["restarted"])
            self.assertEqual(summary["items"], len(MOMENTS))
            with open(out, encoding="utf-8") as fh:
                self.assertEqual(len(fh.readlines()), len(MOMENTS))
            with open(out + ".state.json", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["count"], len(MOMENTS))

    def test_truncated_output_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.jsonl")
            with open(out, "w", encoding="utf-8") as fh:
                for item in MOMENTS[:2]:
                    fh.write(json.dumps({"id": item["id"]}) + "\n")
            with open(out + ".state.json", "w", encoding="utf-8") as fh:
                json.dump({"mode": "caught_up", "page_num": 1, "count": 5}, fh)
            summary = self._client(tmp).export_activities(USER, out, page_size=2)
            self.assertTrue(summary["restarted"])
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertEqual(len(rows), len(MOMENTS))
            self.assertEqual(len({r["id"] for r in rows}), len(MOMENTS))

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


class GracefulStopTests(unittest.TestCase):
    """q + Enter / Ctrl+C must stop *safely*: page finished, file complete, state kept."""

    def _client(self, tmp, **kw):
        return ZhihuClient(
            session_path=os.path.join(tmp, "s.json"),
            transport=kw.pop("transport", FakeTransport()),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
            autosave=False,
            **kw,
        )

    def test_stop_mid_page_keeps_state_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = StopRequest()
            client = self._client(tmp, stop=stop)
            state = os.path.join(tmp, "a.jsonl.state.json")
            stream = client.iter_moments(USER, state_path=state, resume=False)
            taken = []
            for item in stream:
                taken.append(item)
                if len(taken) == 2:
                    stop.request("q")
            self.assertTrue(client.stop_requested)
            self.assertEqual(len(taken), 2)
            with open(state, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["count"], 2)
            # the whole page was consumed, so the next run continues at page 2
            self.assertEqual(data["page_num"], 2)
            self.assertEqual(data["mode"], "full", "history walk is unfinished")

            # a later run picks up where it stopped: no duplicates, nothing lost
            later = self._client(tmp)
            rest = list(later.iter_moments(USER, state_path=state))
            self.assertEqual(len(rest), len(MOMENTS) - 2)

    def test_export_reports_stop_and_still_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = StopRequest()
            stop.request("q")  # already asked to stop before the first page
            client = self._client(tmp, stop=stop)
            out = os.path.join(tmp, "a.jsonl")
            summary = client.export_activities(USER, out)
            self.assertTrue(summary["stopped"])
            self.assertEqual(summary["items"], 0)
            self.assertTrue(os.path.exists(out), "an empty-but-complete file is still written")
            with open(out + ".state.json", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["count"], 0)

    def test_stop_between_kinds_keeps_finished_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = StopRequest()
            hits = {"n": 0}

            def hook(url):
                if "/questions" in url:
                    stop.request("q")

            client = ZhihuClient(
                session_path=os.path.join(tmp, "s.json"),
                transport=FakeTransport(hook=hook),
                session=ZhihuSession.from_cookie_input(COOKIE),
                polite_delay=0,
                autosave=False,
                stop=stop,
            )
            outdir = os.path.join(tmp, "r")
            summary = client.export_member_content(
                USER, kinds=("answers", "questions", "zvideos"), outdir=outdir
            )
            self.assertTrue(summary["stopped"])
            self.assertTrue(os.path.exists(os.path.join(outdir, "answers.jsonl")))
            self.assertFalse(os.path.exists(os.path.join(outdir, "zvideos.jsonl")))

    def test_stop_is_idempotent(self):
        stop = StopRequest()
        self.assertFalse(stop.is_set())
        stop.request("q")
        stop.request("q")
        self.assertTrue(stop.is_set())
        self.assertEqual(stop.reason, "q")
        stop.clear()
        self.assertFalse(stop.is_set())


class ContentFieldTests(unittest.TestCase):
    """Every row must carry the body, not just an excerpt."""

    def test_activity_rows_carry_full_content(self):
        from zhihu_zse96.client import summarize_activity

        row = summarize_activity(MOMENTS[0])
        self.assertIn("content", row)
        self.assertEqual(row["content"], "正文第一段 0\n正文第二段 0")
        self.assertEqual(row["content_html"], "<p>正文第一段 0</p><p>正文第二段 0</p>")

    def test_member_rows_carry_full_content(self):
        from zhihu_zse96.client import summarize_member_item

        item = {
            "id": "1",
            "type": "article",
            "title": "标题",
            "created": 1700000000,
            "content": "<p>甲</p><p>乙 &amp; 丙</p>",
            "excerpt": "甲 乙",
        }
        row = summarize_member_item("articles", item)
        self.assertEqual(row["content"], "甲\n乙 & 丙")
        self.assertEqual(row["content_html"], "<p>甲</p><p>乙 &amp; 丙</p>")

    def test_pin_blocks_become_text(self):
        from zhihu_zse96.client import summarize_member_item

        item = {"id": "9", "type": "pin", "content": [{"content": "第一段"}, {"content": "第二段"}]}
        row = summarize_member_item("pins", item)
        self.assertEqual(row["content"], "第一段\n第二段")
        self.assertNotIn("content_html", row, "blocks have no HTML form")

    def test_missing_content_falls_back_to_excerpt(self):
        from zhihu_zse96.client import summarize_member_item

        row = summarize_member_item(
            "questions", {"id": "1", "title": "q", "created": 1, "excerpt": "只有摘要"}
        )
        self.assertEqual(row["content"], "只有摘要")

    def test_image_only_bodies_still_carry_content(self):
        from zhihu_zse96.client import summarize_member_item

        html = '<p></p><figure><noscript><img src="https://pic1.zhimg.com/a_b.jpg"/></noscript></figure>'
        row = summarize_member_item(
            "articles", {"id": "2", "type": "article", "title": "t", "created": 1, "content": html}
        )
        self.assertEqual(row["images"], ["https://pic1.zhimg.com/a_b.jpg"])
        self.assertTrue(row["content"].strip(), "image-only body must still say something")
        self.assertIn("图片", row["content"])

    def test_every_kind_has_content_and_a_source(self):
        from zhihu_zse96.client import MEMBER_KINDS, summarize_member_item

        fixtures = {
            "answers": ANSWERS[0],
            "articles": ARTICLES[0],
            "pins": PINS[0],
            "questions": QUESTIONS[0],
            "zvideos": ZVIDEOS[0],
            "collections": COLLECTIONS[0],
            "column-contributions": CONTRIBUTIONS[0]["column"],
            "followees": FOLLOWEES[0],
        }
        self.assertEqual(set(fixtures), set(MEMBER_KINDS))
        for kind, item in fixtures.items():
            row = summarize_member_item(kind, item)
            self.assertIn("content", row, kind)
            self.assertIn(
                row["content_source"], {"body", "excerpt", "title", "image", "none"}, kind
            )
            self.assertTrue(row["content"].strip(), f"{kind} 的 content 不应为空")

    def test_title_only_kinds_report_title_as_content(self):
        from zhihu_zse96.client import summarize_member_item

        row = summarize_member_item("questions", QUESTIONS[0])
        self.assertEqual(row["content"], QUESTIONS[0]["title"])
        self.assertEqual(row["content_source"], "title")

    def test_exported_activities_jsonl_has_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = ZhihuClient(
                session_path=os.path.join(tmp, "s.json"),
                transport=FakeTransport(),
                session=ZhihuSession.from_cookie_input(COOKIE),
                polite_delay=0,
                autosave=False,
            )
            out = os.path.join(tmp, "a.jsonl")
            client.export_activities(USER, out, page_size=2, limit=2)
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertTrue(rows)
            for row in rows:
                self.assertTrue(row["content"].strip())
                self.assertNotIn("<p", row["content"])


class ContentSwitchTests(unittest.TestCase):
    """``--no-content`` must drop the body AND stop requesting it."""

    def _client(self, tmp, **kw):
        return ZhihuClient(
            session_path=os.path.join(tmp, "s.json"),
            transport=kw.pop("transport", FakeTransport()),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
            autosave=False,
            **kw,
        )

    def test_summary_without_content_has_no_body_columns(self):
        from zhihu_zse96.client import summarize_activity, summarize_member_item

        item = {"id": "1", "type": "article", "title": "t", "created": 1,
                "content": "<p>正文</p>", "excerpt": "摘要"}
        row = summarize_member_item("articles", item, content=False)
        for key in ("content", "content_html", "content_source", "images"):
            self.assertNotIn(key, row)
        self.assertEqual(row["excerpt"], "摘要")

        act = summarize_activity(MOMENTS[0], content=False)
        self.assertNotIn("content", act)
        self.assertNotIn("content_html", act)
        self.assertTrue(act["excerpt"])

    def test_list_request_omits_content_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            tr = FakeTransport()
            list(self._client(tmp, transport=tr).iter_member_list("articles", USER, limit=1,
                                                                 content=False))
            url = tr.calls[-1]["url"]
            self.assertIn("include=", url)
            self.assertNotIn("content%2Cquestion", url)
            self.assertIn("excerpt", url)

    def test_export_writes_small_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            outdir = os.path.join(tmp, "r")
            summary = self._client(tmp).export_member_content(
                USER, kinds=("articles",), outdir=outdir, content=False
            )
            self.assertEqual(summary["per_kind"]["articles"], len(ARTICLES))
            with open(os.path.join(outdir, "articles.jsonl"), encoding="utf-8") as fh:
                for line in fh:
                    row = json.loads(line)
                    self.assertNotIn("content", row)
                    self.assertNotIn("content_html", row)

    def test_activities_export_without_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.jsonl")
            self._client(tmp).export_activities(USER, out, content=False)
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            self.assertTrue(rows)
            for row in rows:
                self.assertNotIn("content", row)
                self.assertIn("excerpt", row)


class TimeFieldTests(unittest.TestCase):
    """Each kind reads the timestamp field its API actually returns."""

    def test_documented_fields(self):
        from zhihu_zse96.client import TIME_FIELDS, created_ts

        self.assertEqual(TIME_FIELDS["zvideos"], "published_at")
        self.assertEqual(TIME_FIELDS["questions"], "created")
        self.assertEqual(TIME_FIELDS["answers"], "created_time")
        self.assertEqual(TIME_FIELDS["articles"], "created")
        self.assertEqual(TIME_FIELDS["pins"], "created")
        self.assertIsNone(TIME_FIELDS["followees"])

        # a row carrying several timestamps must be read with its own kind's field
        row = {"created": 1000, "published_at": 2000, "created_time": 3000, "updated": 4000}
        self.assertEqual(created_ts(row, "questions"), 1000)
        self.assertEqual(created_ts(row, "zvideos"), 2000)
        self.assertEqual(created_ts(row, "answers"), 3000)
        self.assertEqual(created_ts(row, "column-contributions"), 4000)
        self.assertIsNone(created_ts({"id": "x"}, "followees"))

    def test_no_time_kinds_derived(self):
        from zhihu_zse96.client import NO_TIME_KINDS

        self.assertEqual(set(NO_TIME_KINDS), {"followees"})


class TransportEncodingTests(unittest.TestCase):
    """Never advertise brotli, and recover if the decoder still chokes."""

    def test_requests_transport_asks_gzip_deflate_only(self):
        import zhihu_zse96.transport as T

        if T.requests is None:
            self.skipTest("requests not installed")
        seen = {}

        class FakeSession:
            headers = {}

            def request(self, method, url, headers=None, timeout=None):
                seen["headers"] = dict(headers or {})

                class R:
                    status_code = 200
                    text = "{}"
                    url = "u"
                    cookies = []
                    headers = {"Content-Type": "application/json"}

                return R()

        tr = T.RequestsTransport.__new__(T.RequestsTransport)
        tr.session = FakeSession()
        tr.request("GET", "https://example/", {"Accept": "*/*"})
        self.assertEqual(seen["headers"].get("Accept-Encoding"), T.ACCEPT_ENCODING)
        self.assertNotIn("br", seen["headers"]["Accept-Encoding"])

    def test_retry_with_identity_after_decode_error(self):
        import zhihu_zse96.transport as T

        if T.requests is None:
            self.skipTest("requests not installed")
        calls = []

        class FakeSession:
            headers = {}

            def request(self, method, url, headers=None, timeout=None):
                calls.append(dict(headers or {}))

                class R:
                    status_code = 200
                    text = "{}"
                    url = "u"
                    cookies = []
                    headers = {}

                if headers.get("Accept-Encoding") != "identity":
                    raise T.requests.exceptions.ContentDecodingError(
                        "Received response with content-encoding: br, but failed to decode it."
                    )
                return R()

        tr = T.RequestsTransport.__new__(T.RequestsTransport)
        tr.session = FakeSession()
        resp = tr.request("GET", "https://example/", None)
        self.assertEqual(resp.status, 200)
        self.assertEqual(calls[0]["Accept-Encoding"], T.ACCEPT_ENCODING)
        self.assertEqual(calls[1]["Accept-Encoding"], "identity")

    def test_non_decode_errors_are_not_retried(self):
        import zhihu_zse96.transport as T

        if T.requests is None:
            self.skipTest("requests not installed")
        calls = []

        class FakeSession:
            headers = {}

            def request(self, method, url, headers=None, timeout=None):
                calls.append(1)
                raise T.requests.exceptions.ConnectionError("connection reset")

        tr = T.RequestsTransport.__new__(T.RequestsTransport)
        tr.session = FakeSession()
        with self.assertRaises(T.requests.exceptions.ConnectionError):
            tr.request("GET", "https://example/", None)
        self.assertEqual(len(calls), 1)


class LimitParsingTests(unittest.TestCase):
    def test_infinite_spellings(self):
        from zhihu_zse96.cli import _parse_limit

        for text in ("infinite", "INF", "unlimited", "all", "-1"):
            self.assertEqual(_parse_limit(text), float("inf"))
        self.assertEqual(_parse_limit("50"), 50)
        with self.assertRaises(Exception):
            _parse_limit("abc")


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


class MemberEndpointsTests(unittest.TestCase):
    """The v4 member routes reject x-zse-93 outright; the client must drop it and retry."""

    def _client(self, tmp):
        return ZhihuClient(
            session_path=os.path.join(tmp, "s.json"),
            transport=FakeTransport(),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
            autosave=False,
        )

    def test_answers_falls_back_to_unsigned(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            rows = list(client.iter_member_answers(USER))
            self.assertEqual(len(rows), len(ANSWERS))
            signed = [c for c in client.transport.calls if "x-zse-93" in c["headers"]]
            self.assertEqual(len(signed), 1, "only the first probe should carry the signature")
            self.assertTrue(all("x-zse-93" not in c["headers"] for c in client.transport.calls[1:]))
            self.assertIn(f"/api/v4/members/{USER}/answers", client._unsigned_paths)

    def test_articles_and_pins_paginate(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            arts = list(client.iter_member_articles(USER))
            pins = list(client.iter_member_pins(USER))
            self.assertEqual(len(arts), len(ARTICLES))
            self.assertEqual(len(pins), len(PINS))
            urls = " ".join(c["url"] for c in client.transport.calls)
            self.assertIn(f"/api/v4/members/{USER}/articles", urls)
            self.assertIn(f"/api/v4/v2/pins/{USER}/moments", urls)

    def test_member_content_export_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            out = os.path.join(tmp, "content.jsonl")
            summary = client.export_member_content(
                USER, out, kinds=("answers", "articles", "pins")
            )
            self.assertEqual(summary["items"], len(ANSWERS) + len(ARTICLES) + len(PINS))
            self.assertEqual(
                summary["per_kind"],
                {"answers": len(ANSWERS), "articles": len(ARTICLES), "pins": len(PINS)},
            )
            with open(out, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            by_kind = {}
            for row in rows:
                by_kind.setdefault(row["kind"], row)
            self.assertTrue(by_kind["articles"]["url"].startswith("https://zhuanlan.zhihu.com/p/"))
            self.assertTrue(by_kind["pins"]["url"].startswith("https://www.zhihu.com/pin/"))
            self.assertEqual(by_kind["pins"]["excerpt"], "想法正文 0 加粗")
            self.assertIsInstance(by_kind["articles"]["created_time"], int)
            self.assertTrue(by_kind["articles"]["created_at"].startswith("2024"))


class MemberListsTests(unittest.TestCase):
    """Every profile list kind lands in its own ``<kind>.jsonl``."""

    KINDS = (
        "answers",
        "articles",
        "pins",
        "questions",
        "zvideos",
        "collections",
        "column-contributions",
        "followees",
    )

    def _client(self, tmp):
        return ZhihuClient(
            session_path=os.path.join(tmp, "s.json"),
            transport=FakeTransport(),
            session=ZhihuSession.from_cookie_input(COOKIE),
            polite_delay=0,
            autosave=False,
        )

    def test_each_kind_writes_its_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            outdir = os.path.join(tmp, "result")
            summary = client.export_member_content(USER, kinds=self.KINDS, outdir=outdir)
            self.assertEqual(set(summary["per_kind"]), set(self.KINDS))
            self.assertEqual(summary["files"], {k: os.path.abspath(os.path.join(outdir, f"{k}.jsonl")) for k in self.KINDS})
            for kind in self.KINDS:
                path = summary["files"][kind]
                self.assertTrue(os.path.exists(path), kind)
                with open(path, encoding="utf-8") as fh:
                    rows = [json.loads(line) for line in fh]
                self.assertTrue(rows, kind)
                self.assertTrue(all(row["kind"] == kind for row in rows), kind)
            self.assertEqual(summary["per_kind"]["pins"], len(PINS))
            self.assertEqual(summary["per_kind"]["questions"], len(QUESTIONS))
            self.assertEqual(summary["per_kind"]["zvideos"], len(ZVIDEOS))
            self.assertEqual(summary["per_kind"]["collections"], len(COLLECTIONS))
            self.assertEqual(summary["per_kind"]["followees"], len(FOLLOWEES))
            self.assertEqual(summary["per_kind"]["column-contributions"], len(CONTRIBUTIONS))

    def test_urls_and_fields_per_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            outdir = os.path.join(tmp, "result")
            client.export_member_content(USER, kinds=self.KINDS, outdir=outdir)
            def first(kind):
                with open(os.path.join(outdir, f"{kind}.jsonl"), encoding="utf-8") as fh:
                    return json.loads(fh.readline())

            self.assertEqual(first("questions")["url"], "https://www.zhihu.com/question/647441640")
            self.assertEqual(first("zvideos")["url"], f"https://www.zhihu.com/zvideo/{ZVIDEOS[0]['id']}")
            self.assertEqual(first("collections")["url"], "https://www.zhihu.com/collection/186736956")
            self.assertEqual(first("followees")["url"], "https://www.zhihu.com/people/user-0")
            self.assertEqual(first("followees")["title"], "关注的人 0")
            self.assertTrue(first("zvideos")["url"].startswith("https://www.zhihu.com/zvideo/"))
            contrib = first("column-contributions")
            self.assertEqual(contrib["title"], "专栏 0")
            self.assertTrue(contrib["url"].startswith("https://www.zhihu.com/column/c_"))
            self.assertEqual(contrib["contributions_count"], 3)
            self.assertIsInstance(first("questions")["created_time"], int)
            self.assertIsInstance(first("zvideos")["created_time"], int, "published_at -> created_time")

    def test_no_time_kind_is_capped_at_ten_unless_infinite(self):
        many = [
            {"id": f"u{i}", "url_token": f"user-{i}", "name": f"关注的人 {i}"} for i in range(25)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            def run(**kw):
                client = ZhihuClient(
                    session_path=os.path.join(tmp, "s.json"),
                    transport=FakeTransport(followees=many),
                    session=ZhihuSession.from_cookie_input(COOKIE),
                    polite_delay=0,
                    autosave=False,
                )
                return client.export_member_content(
                    USER, kinds=("followees",), outdir=os.path.join(tmp, "r"), **kw
                )

            default = run()
            self.assertEqual(default["per_kind"]["followees"], 10)
            self.assertEqual(default["capped"], {"followees": 10})

            everything = run(limit=float("inf"))
            self.assertEqual(everything["per_kind"]["followees"], 25)
            self.assertEqual(everything["capped"], {})

            explicit = run(limit=3)
            self.assertEqual(explicit["per_kind"]["followees"], 3)
            self.assertEqual(explicit["capped"], {})

    def test_since_stops_timed_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            outdir = os.path.join(tmp, "r")
            summary = client.export_member_content(
                USER, kinds=("questions", "zvideos"), outdir=outdir, since=1700000000
            )
            # questions are 2024 (keep), zvideos 2021 (cut)
            self.assertEqual(summary["per_kind"], {"questions": len(QUESTIONS), "zvideos": 0})

    def test_full_flag_fetches_complete_body(self):
        from zhihu_zse96.client import summarize_member_item

        with tempfile.TemporaryDirectory() as tmp:
            rows = [
                summarize_member_item("answers", item)
                for item in self._client(tmp).iter_member_list("answers", USER, limit=2, full=True)
            ]
            self.assertTrue(rows)
            for row in rows:
                self.assertIn("完整正文第一段", row["content"])
                self.assertEqual(
                    row["content_html"], "<p>完整正文第一段</p><p>完整正文第二段</p>"
                )

            preview = [
                summarize_member_item("answers", item)
                for item in self._client(tmp).iter_member_list("answers", USER, limit=2)
            ]
            for row in preview:
                self.assertNotIn("完整正文第一段", row["content"])

    def test_unknown_kind_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(tmp)
            with self.assertRaises(ValueError):
                client.export_member_content(USER, kinds=("nope",), outdir=os.path.join(tmp, "r"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
