"""Signed Zhihu API client: cookie login, session persistence, activity crawl.

Everything goes through :meth:`ZhihuClient.request`, which

1. builds the exact ``path?query`` string,
2. signs it with the pure-Python ``x-zse-96`` implementation,
3. attaches the persisted cookie jar,
4. stores any ``Set-Cookie`` the server rotates back into the session file,
5. turns Zhihu's error envelopes into typed exceptions
   (:class:`SessionExpired` when the login ticket is gone).

Login on zhihu.com *is* a cookie (``z_c0``), so "logging in" means importing a
cookie string copied from a logged-in browser -- see
:meth:`ZhihuClient.login_with_cookie`.
"""

import html as html_module
import json
import os
import threading
import random
import re
import time
import urllib.parse

from .session import DEFAULT_PATH as DEFAULT_SESSION_PATH
from .session import ZhihuSession, parse_cookie_input
from .signature import x_zse_96
from .transport import default_transport

API_HOST = "https://www.zhihu.com"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

#: ``include`` blob used for the activity feed (small payloads, useful fields).
ACTIVITY_INCLUDE = "data[*].actor,verb,created_time,target"

#: ``include`` blob for answers / articles / pins (their own fields, no ``target``).
#: kind -> (path template, extra query params, profile tab used as referer)
MEMBER_LISTS = {
    "answers": ("/api/v4/members/{t}/answers", {"include": None}, "answers"),
    "articles": ("/api/v4/members/{t}/articles", {"include": None}, "posts"),
    "pins": ("/api/v4/v2/pins/{t}/moments", None, "pins"),
    "questions": ("/api/v4/members/{t}/questions", None, "questions"),
    "zvideos": ("/api/v4/members/{t}/zvideos", None, "zvideo"),
    "collections": ("/api/v4/people/{t}/collections", None, "collections"),
    "column-contributions": ("/api/v4/members/{t}/column-contributions", None, "columns"),
    "followees": ("/api/v4/members/{t}/followees", None, "following"),
}

#: list routes return a *preview* of long answers; these detail routes return the body
DETAIL_PATHS = {
    "answers": "/api/v4/answers/{id}",
    "articles": "/api/v4/articles/{id}",
}

#: every kind ``content`` knows how to crawl
MEMBER_KINDS = tuple(MEMBER_LISTS)

#: The timestamp field each profile list actually carries (``None`` = no time at all).
TIME_FIELDS = {
    "answers": "created_time",
    "articles": "created",
    "pins": "created",
    "questions": "created",
    "zvideos": "published_at",
    "collections": "created_time",
    "column-contributions": "updated",
    "followees": None,
    "activities": "created_time",
}


#: Kinds whose rows carry no timestamp at all: ``--since``/``--until`` cannot stop
#: them, so they stop after this many rows unless ``--limit infinite`` is given.
NO_TIME_KINDS = frozenset(k for k, f in TIME_FIELDS.items() if f is None)
NO_TIME_LIMIT = 10

MEMBER_CONTENT_INCLUDE = (
    "data[*].created_time,updated_time,voteup_count,comment_count,excerpt,title,"
    "content,question,url,author"
)

#: same fields minus the body -- used by ``--no-content`` so the server never ships
#: a 100 KB article just for us to throw it away
MEMBER_EXCERPT_INCLUDE = (
    "data[*].created_time,updated_time,voteup_count,comment_count,excerpt,title,"
    "question,url,author"
)

#: Error codes that mean "the cookie is dead", not "the signature is wrong".
LOGIN_ERROR_CODES = {100, 401, 40353}
LOGIN_ERROR_HINTS = ("need_login", "请登录", "登录", "unhuman", "unauthorized")


class ZhihuError(RuntimeError):
    """Any non-2xx / error-envelope answer."""

    def __init__(self, status, payload, url=""):
        self.status = status
        self.payload = payload
        self.url = url
        err = payload.get("error") if isinstance(payload, dict) else None
        code = (err or {}).get("code") if isinstance(err, dict) else None
        message = (err or {}).get("message") if isinstance(err, dict) else str(payload)
        self.code = code
        self.message = message or ""
        super().__init__(f"HTTP {status} code={code}: {self.message}")


class StopRequest:
    """Cross-thread "stop after this page" flag used for graceful shutdown.

    Nothing raises: the paginators poll :meth:`is_set` between items and simply
    stop yielding, so the caller still finishes its file and resume state.
    """

    def __init__(self):
        self._event = threading.Event()

    def request(self, reason=""):
        self.reason = reason or "user request"
        self._event.set()

    def is_set(self):
        return self._event.is_set()

    def clear(self):
        self._event.clear()


class SessionExpired(ZhihuError):
    """The cookie jar no longer carries a usable login (``z_c0`` expired/revoked)."""


def is_zse_ck_challenge(resp):
    """Zhihu's 403 page: ``<meta id="zh-zse-ck" content="...">`` from the zse-ck bundle.

    A *stale* ``__zse_ck`` cookie makes every request fail here; dropping it and
    retrying is enough (the API accepts sessions without the token).
    """
    if resp.status != 403:
        return False
    text = (resp.text or "")[:800]
    return "zh-zse-ck" in text or "zse_ck" in text


def _is_login_problem(status, payload):
    if status in (401, 403) and isinstance(payload, dict):
        err = payload.get("error") or {}
        if err.get("need_login") or err.get("code") in LOGIN_ERROR_CODES:
            return True
        message = err.get("message") or ""
        return any(hint in message for hint in LOGIN_ERROR_HINTS)
    return False


class ZhihuClient:
    """Minimal but complete signed client."""

    def __init__(
        self,
        d_c0=None,
        zse93="101_3_3.0",
        x_zst_81="",
        user_agent=DEFAULT_UA,
        timeout=20,
        session=None,
        session_path=DEFAULT_SESSION_PATH,
        transport=None,
        autosave=True,
        polite_delay=0.35,
        bootstrap=False,
        stop=None,
    ):
        self.zse93 = zse93
        self.x_zst_81 = x_zst_81
        self.user_agent = user_agent
        self.timeout = timeout
        # ``None`` means "use the standard location" -- passing None through used to
        # silently disable persistence (login printed "saved -> None").
        self.session_path = session_path if session_path is not None else DEFAULT_SESSION_PATH
        self.autosave = autosave
        self.polite_delay = polite_delay
        self.stop = stop if stop is not None else StopRequest()
        self.stop_requested = False
        # v4 member endpoints answer 10003 to any request that carries x-zse-93
        # (with or without a valid x-zse-96) but accept the same URL unsigned,
        # so remember which paths must go out bare.
        self._unsigned_paths = set()
        self.transport = transport or default_transport()

        if session is None:
            session = ZhihuSession.load(self.session_path)
        self.session = session or ZhihuSession()
        if d_c0:
            self.session.update({"d_c0": d_c0})
        if bootstrap and not self.session.d_c0:
            self.bootstrap()

    # ------------------------------------------------------------------ helpers
    @property
    def d_c0(self):
        return self.session.d_c0

    @property
    def logged_in(self):
        return self.session.logged_in

    def _save(self):
        if not (self.autosave and self.session_path):
            return
        if not self.session.logged_in:
            # an anonymous jar (e.g. a bootstrap) must never clobber a stored ticket
            on_disk = ZhihuSession.load(self.session_path)
            if on_disk is not None and on_disk.logged_in:
                return
        self.session.save(self.session_path)

    def _headers(self, path, referer=None, signed=True, extra=None):
        headers = {
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": self.user_agent,
            "Referer": referer or (API_HOST + "/"),
            "x-requested-with": "fetch",
            "Cookie": self.session.cookie_header(),
        }
        if signed:
            headers["x-zse-93"] = self.zse93
            headers["x-zse-96"] = x_zse_96(
                path, self.session.d_c0, self.zse93, self.x_zst_81
            )
        if self.x_zst_81:
            headers["x-zst-81"] = self.x_zst_81
        if extra:
            headers.update(extra)
        return headers

    def signed_headers(self, path, referer=None):
        """Public helper (kept for compatibility): headers for a signed GET."""
        return self._headers(path, referer=referer)

    # ------------------------------------------------------------------ requests
    def request(
        self,
        method,
        path,
        params=None,
        referer=None,
        signed=True,
        retries=1,
        raw=False,
        extra_headers=None,
    ):
        """Perform one signed call.  ``path`` may also be an absolute URL."""
        if params:
            query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            path = f"{path}{'&' if '?' in path else '?'}{query}"
        url = path if path.startswith("http") else API_HOST + path
        signed_path = path[len(API_HOST) :] if path.startswith(API_HOST) else path
        base_path = signed_path.split("?")[0]
        if base_path in self._unsigned_paths:
            signed = False

        attempt = 0
        unsigned_tried = False
        while True:
            headers = self._headers(
                signed_path, referer=referer, signed=signed, extra=extra_headers
            )
            resp = self.transport.request(
                method, url, headers=headers, timeout=self.timeout
            )
            if self.session.merge_set_cookie(resp.set_cookies):
                self._save()

            if raw:
                return resp

            payload = self._decode(resp, url)
            ok = resp.status < 400 and not (
                isinstance(payload, dict) and payload.get("error")
            )
            if ok:
                return payload

            if is_zse_ck_challenge(resp) and "__zse_ck" in self.session.cookies and attempt < retries:
                # the server rotates this token per challenge; a stale copy poisons
                # every call, so forget it and try again
                self.session.cookies.pop("__zse_ck", None)
                self._save()
                attempt += 1
                continue

            if is_zse_ck_challenge(resp):
                raise SessionExpired(
                    resp.status,
                    {
                        "error": {
                            "code": 0,
                            "message": "被 zse-ck 人机校验拦截：用浏览器打开知乎过一次验证后重新导出 cookie",
                        }
                    },
                    url,
                )

            if (
                signed
                and resp.status in (400, 403)
                and isinstance(payload, dict)
                and (payload.get("error") or {}).get("code") == 10003
                and not unsigned_tried
            ):
                # "请求参数异常，请升级客户端后重试" = this route rejects the x-zse-93
                # header pair; the very same URL unsigned is served normally.
                self._unsigned_paths.add(base_path)
                signed = False
                unsigned_tried = True
                attempt += 1
                continue

            login_problem = _is_login_problem(resp.status, payload)
            # a stale per-request nonce shows up as a plain 403: retry once with a new one
            if not login_problem and resp.status == 403 and attempt < retries:
                attempt += 1
                time.sleep(0.4 + 0.2 * attempt)
                continue
            if login_problem:
                raise SessionExpired(resp.status, payload, url)
            raise ZhihuError(resp.status, payload, url)

    @staticmethod
    def _decode(resp, url):
        try:
            return resp.json()
        except ValueError:
            body = (resp.text or "")[:400]
            return {
                "error": {
                    "message": body or f"HTTP {resp.status}",
                    "code": resp.status,
                }
            }

    def get(self, path, params=None, **kwargs):
        return self.request("GET", path, params=params, **kwargs)

    # -------------------------------------------------------------------- login
    def login_with_cookie(self, cookie, validate=True, save=True):
        """Import a browser cookie string / file / JSON export and persist it.

        Returns the ``/api/v4/me`` payload when ``validate`` is true, otherwise
        the session object.  Raises :class:`SessionExpired` when the cookie is dead.
        """
        cookies = parse_cookie_input(cookie)
        if not cookies:
            raise ValueError("no cookies found in the provided string/file")
        self.session.update(cookies)
        if not self.session.logged_in:
            raise ValueError("cookie has no z_c0 - copy it *after* logging in")
        if not validate:
            if save:
                self._save()
            return self.session
        me = self.me()
        self.session.meta.update(
            {
                "name": me.get("name") or me.get("url_token"),
                "url_token": me.get("url_token"),
                "id": me.get("id"),
            }
        )
        if save:
            self._save()
        return me

    def me(self):
        """Current user; the cheapest way to test whether the cookie still works."""
        return self.get("/api/v4/me")

    def refresh(self):
        """Keep-alive: re-validate the cookie and persist any rotated cookie."""
        me = self.me()
        self.session.touch()
        self.session.meta.update(
            {
                "name": me.get("name"),
                "url_token": me.get("url_token"),
                "id": me.get("id"),
            }
        )
        self._save()
        return me

    def logout(self, remove_file=True):
        self.session.cookies.pop("z_c0", None)
        if remove_file and self.session_path and os.path.exists(self.session_path):
            os.remove(self.session_path)
        return True

    def status(self):
        return {
            "logged_in": self.logged_in,
            "user": self.session.meta.get("name"),
            "url_token": self.session.meta.get("url_token"),
            "cookies": len(self.session.cookies),
            "age_seconds": self.session.age(),
            "session_file": self.session_path,
            "session_file_exists": bool(
                self.session_path and os.path.exists(self.session_path)
            ),
            "transport": getattr(self.transport, "name", "custom"),
        }

    def bootstrap(self, url=API_HOST + "/"):
        """Anonymous ``d_c0`` bootstrap (no login).  Often gated; best effort only."""
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        resp = self.transport.request("GET", url, headers=headers, timeout=self.timeout)
        self.session.merge_set_cookie(resp.set_cookies)
        if self.session.d_c0:
            self._save()
        return self.session.d_c0

    # ---------------------------------------------------------------- endpoints
    def member(self, url_token):
        return self.get(
            f"/api/v4/members/{url_token}",
            params={
                "include": "name,url_token,headline,description,answer_count,"
                "articles_count,follower_count,following_count,created_time,"
                "gender,avatar_url"
            },
            referer=f"{API_HOST}/people/{url_token}",
        )

    def search(self, query, limit=20, offset=0, search_type="general", **kwargs):
        """``/api/v4/search_v3`` -- the endpoint the article reverse-engineers."""
        return self.get(
            "/api/v4/search_v3",
            params={
                "gk_version": "gz-gaokao",
                "t": search_type,
                "q": query,
                "correction": 1,
                "offset": offset,
                "limit": limit,
                "filter_fields": "",
                "lc_idx": offset,
                "show_all_topics": 0,
                "search_source": "Normal",
            },
            referer=f"{API_HOST}/search?q={urllib.parse.quote(query)}",
            **kwargs,
        )

    def question(self, question_id, **kwargs):
        return self.get(f"/api/v4/questions/{question_id}", **kwargs)

    def answers(self, question_id, limit=20, offset=0, sort_by="default", **kwargs):
        return self.get(
            f"/api/v4/questions/{question_id}/answers",
            params={
                "limit": limit,
                "offset": offset,
                "platform": "desktop",
                "sort_by": sort_by,
            },
            **kwargs,
        )

    def comments(self, answer_id, limit=20, offset=0, **kwargs):
        return self.get(
            f"/api/v4/answers/{answer_id}/comments",
            params={"limit": limit, "offset": offset, "order": "normal"},
            **kwargs,
        )

    # ------------------------------------------------------------- 用户动态/历史
    def activities(self, url_token, limit=20, offset=0, include=ACTIVITY_INCLUDE, **kwargs):
        """One page of a user's 动态 (``/api/v4/members/<token>/activities``)."""
        return self.get(
            f"/api/v4/members/{url_token}/activities",
            params={"limit": limit, "offset": offset, "include": include},
            referer=f"{API_HOST}/people/{url_token}/activities",
            **kwargs,
        )

    def iter_activities(
        self,
        url_token,
        page_size=20,
        limit=None,
        since=None,
        until=None,
        state_path=None,
        resume=True,
        polite_delay=None,
        dedupe=True,
        include=ACTIVITY_INCLUDE,
    ):
        """Yield a user's activities newest-first, resumable and rate-limited.

        ``since`` / ``until`` are unix timestamps filtering ``created_time``.
        ``state_path`` stores ``{"offset", "last_created_time", "count"}`` so the
        next run continues where this one stopped.
        """
        yield from self._iter_paged(
            f"/api/v4/members/{url_token}/activities",
            params={"include": include},
            page_size=page_size,
            limit=limit,
            since=since,
            until=until,
            state_path=state_path,
            resume=resume,
            polite_delay=polite_delay,
            dedupe=dedupe,
            referer=f"{API_HOST}/people/{url_token}/activities",
            key_fn=self._activity_key,
        )

    # ------------------------------------------------ 用户动态（v3 moments 接口）
    def moments(self, url_token, page_num=1, offset=None, **kwargs):
        """One page of a user's 动态 via the endpoint the site actually uses.

        ``/api/v3/moments/<token>/activities`` returns 7 items per page and a
        ``paging.next`` URL carrying ``offset`` (a millisecond timestamp) and
        ``page_num``.  The v4 ``/members/<token>/activities`` route still answers
        200 but with an empty list, so this is the one to crawl.
        """
        params = {"page_num": page_num}
        if offset is not None:
            params["offset"] = offset
        return self.get(
            f"/api/v3/moments/{url_token}/activities",
            params=params,
            referer=f"{API_HOST}/people/{url_token}/activities",
            **kwargs,
        )

    def iter_moments(
        self,
        url_token,
        limit=None,
        since=None,
        until=None,
        state_path=None,
        resume=True,
        polite_delay=None,
        dedupe=True,
    ):
        """Yield a user's 动态 (v3 moments) newest-first, resumable.

        Same resume protocol as :meth:`_iter_paged`: ``mode=full`` continues at the
        stored ``page_num``/``offset``; ``mode=caught_up`` starts at page 1 and stops
        at the first item older-or-equal to ``newest_seen`` (incremental updates).
        """
        delay = self.polite_delay if polite_delay is None else polite_delay
        state = {}
        if resume and state_path and os.path.exists(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as fh:
                    state = json.load(fh)
            except (OSError, ValueError):
                state = {}

        mode = (state.get("mode") or "full") if resume else "full"
        page_num = int(state.get("page_num") or 1) if mode == "full" else 1
        offset = state.get("offset") if mode == "full" else None
        newest_seen = state.get("newest_seen")
        boundary = newest_seen if mode == "caught_up" else None

        seen = set()
        produced = 0
        base_count = int(state.get("count") or 0)  # rows produced by earlier runs
        while True:
            if self.stop.is_set():
                self.stop_requested = True
                break
            page = self.moments(url_token, page_num=page_num, offset=offset)
            paging = page.get("paging") or {}
            if paging.get("need_force_login"):
                raise SessionExpired(
                    200,
                    {"error": {"code": 0, "message": "接口要求登录：请先 login 导入 cookie"}},
                    f"/api/v3/moments/{url_token}/activities",
                )
            items = page.get("data") or []
            if not items:
                if page_num == 1 and not self.logged_in:
                    raise SessionExpired(
                        200,
                        {
                            "error": {
                                "code": 0,
                                "message": "接口返回空列表且本地没有 z_c0：请先 login 导入 cookie",
                            }
                        },
                        f"/api/v3/moments/{url_token}/activities",
                    )
                if page_num == 1:
                    mode = "caught_up"
                break

            stop = False
            handled = 0
            for item in items:
                if self.stop.is_set():
                    stop = True
                    self.stop_requested = True
                    break
                key = item.get("id") or self._activity_key(item)
                if dedupe and key in seen:
                    handled += 1
                    continue
                seen.add(key)
                created = created_ts(item, "activities")
                if boundary is not None and isinstance(created, int) and created <= boundary:
                    stop = True
                    break
                if until and isinstance(created, int) and created > until:
                    handled += 1
                    continue
                if since and isinstance(created, int) and created < since:
                    stop = True
                    break
                if limit and produced + 1 > limit:
                    stop = True
                    break
                produced += 1
                handled += 1
                if isinstance(created, int) and (newest_seen is None or created > newest_seen):
                    newest_seen = created
                yield item

            next_page, next_offset = self._next_moments(paging)
            finished = bool(paging.get("is_end")) or next_page is None
            if finished:
                mode, page_num, offset = "caught_up", 1, None
            elif stop:
                # resume in place: re-read this page (sticky/dupes are filtered)
                pass
            else:
                page_num, offset = int(next_page), next_offset
            if state_path:
                state.update(
                    {
                        "token": url_token,
                        "mode": mode,
                        "page_num": page_num,
                        "offset": offset,
                        "newest_seen": newest_seen,
                        "count": base_count + produced,
                        "updated_at": int(time.time()),
                    }
                )
                _write_json(state_path, state)
            if stop or finished:
                break
            if delay:
                time.sleep(delay + random.random() * 0.2)

    @staticmethod
    def _next_moments(paging):
        nxt = (paging or {}).get("next") or ""
        page = re.search(r"[?&]page_num=(\d+)", nxt)
        off = re.search(r"[?&]offset=(\d+)", nxt)
        return (page.group(1) if page else None, off.group(1) if off else None)

    def iter_member_answers(self, url_token, **kwargs):
        yield from self.iter_member_list("answers", url_token, **kwargs)

    def iter_member_articles(self, url_token, **kwargs):
        yield from self.iter_member_list("articles", url_token, **kwargs)

    def iter_member_pins(self, url_token, **kwargs):
        yield from self.iter_member_list("pins", url_token, **kwargs)

    def fetch_full_item(self, kind, item):
        """Re-read one row from its detail route so ``content`` is the whole body.

        The list routes ship only the opening ~200 characters of a long answer;
        ``/api/v4/answers/<id>?include=content`` returns all of it.
        """
        tpl = DETAIL_PATHS.get(kind)
        ident = (item or {}).get("id")
        if not tpl or not ident:
            return item
        try:
            detail = self.get(tpl.format(id=ident), params={"include": "content,excerpt"})
        except ZhihuError:
            return item
        if not isinstance(detail, dict) or not detail.get("content"):
            return item
        merged = dict(item)
        for key in ("content", "excerpt", "content_need_truncated"):
            if detail.get(key) is not None:
                merged[key] = detail[key]
        return merged

    def iter_member_list(self, kind, url_token, **kwargs):
        """A user's answers / articles / pins / questions / zvideos / collections /
        column-contributions / followees, paginated by ``paging.next`` offset."""
        if kind not in MEMBER_LISTS:
            raise ValueError(f"unknown kind {kind!r}; expected one of {sorted(MEMBER_LISTS)}")
        full = kwargs.pop("full", False)
        content = kwargs.pop("content", True)
        path_tpl, params, tab = MEMBER_LISTS[kind]
        if kwargs.get("limit") is None and kind in NO_TIME_KINDS:
            kwargs["limit"] = NO_TIME_LIMIT
        params = dict(params or {})
        if params.get("include") is None and "include" in params:
            params["include"] = MEMBER_CONTENT_INCLUDE if content else MEMBER_EXCERPT_INCLUDE
        path = path_tpl.format(t=url_token)
        unwrap = None
        if kind == "column-contributions":
            # each row wraps the column: {"column": {...}, "contributions_count": n}
            def unwrap(item):
                column = dict(item.get("column") or {})
                column["contributions_count"] = item.get("contributions_count")
                return column
        if kind == "pins":
            try:
                yield from self._iter_paged(
                    path,
                    params=params,
                    referer=f"{API_HOST}/people/{url_token}/{tab}",
                    kind=kind,
                    **kwargs,
                )
            except ZhihuError as exc:
                if exc.status != 404:
                    raise
                yield from self._iter_paged(
                    f"/api/v4/members/{url_token}/pins",
                    referer=f"{API_HOST}/people/{url_token}/{tab}",
                    kind=kind,
                    **kwargs,
                )
            return
        stream = self._iter_paged(
            path,
            params=params,
            referer=f"{API_HOST}/people/{url_token}/{tab}",
            kind=kind,
            unwrap=unwrap,
            **kwargs,
        )
        for item in stream:
            if full and content:
                item = self.fetch_full_item(kind, item)
            yield item

    def _iter_paged(
        self,
        path,
        params=None,
        kind=None,
        page_size=20,
        limit=None,
        since=None,
        until=None,
        state_path=None,
        resume=True,
        polite_delay=None,
        dedupe=True,
        referer=None,
        key_fn=None,
        unwrap=None,
    ):
        """Generic resumable paginator shared by every offset-paged list route."""
        delay = self.polite_delay if polite_delay is None else polite_delay
        key_fn = key_fn or (lambda item: item.get("id"))
        state = {}
        if resume and state_path and os.path.exists(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as fh:
                    state = json.load(fh)
            except (OSError, ValueError):
                state = {}

        # Resume protocol: "full" = a walk is in progress (``offset`` = next position);
        # "caught_up" = history fully walked, so a later run only yields items newer than
        # ``newest_seen`` and stops as soon as it reaches that boundary again.
        mode = (state.get("mode") or "full") if resume else "full"
        offset = int(state.get("offset") or 0) if mode == "full" else 0
        newest_seen = state.get("newest_seen")
        boundary = newest_seen if mode == "caught_up" else None

        seen = set()
        produced = 0
        base_count = int(state.get("count") or 0)  # rows produced by earlier runs
        stop = False

        while not stop:
            if self.stop.is_set():
                self.stop_requested = True
                break
            query = dict(params or {})
            query.update({"limit": page_size, "offset": offset})
            page = self.get(path, params=query, referer=referer)
            items = page.get("data") or []
            if unwrap:
                items = [unwrap(item) for item in items]
            if not items:
                # Zhihu answers an unauthenticated feed with 200 + {"data": []},
                # so an empty first page is indistinguishable from "not logged in".
                if offset == 0 and not self.logged_in:
                    raise SessionExpired(
                        200,
                        {
                            "error": {
                                "code": 0,
                                "message": "接口返回空列表且本地没有 z_c0：请先 login 导入 cookie",
                            }
                        },
                        path,
                    )
                if offset == 0:
                    mode = "caught_up"
                break
            handled = 0
            for item in items:
                if self.stop.is_set():
                    stop = True
                    self.stop_requested = True
                    break
                key = key_fn(item)
                if dedupe and key in seen:
                    handled += 1
                    continue
                seen.add(key)
                created = created_ts(item, kind)
                if boundary is not None and isinstance(created, int) and created <= boundary:
                    stop = True
                    break
                if until and isinstance(created, int) and created > until:
                    handled += 1
                    continue
                if since and isinstance(created, int) and created < since:
                    stop = True
                    break
                if limit and produced + 1 > limit:
                    stop = True
                    break
                produced += 1
                handled += 1
                if isinstance(created, int) and (newest_seen is None or created > newest_seen):
                    newest_seen = created
                yield item
            next_off = self._next_offset(page, offset, page_size)
            finished = next_off is None
            if finished:
                mode, offset = "caught_up", 0
            elif stop:
                offset = offset + handled
            else:
                offset = next_off
            if state_path:
                state.update(
                    {
                        "path": path,
                        "mode": mode,
                        "offset": offset,
                        "newest_seen": newest_seen,
                        "count": base_count + produced,
                        "updated_at": int(time.time()),
                    }
                )
                _write_json(state_path, state)
            if stop or finished:
                break
            if delay:
                time.sleep(delay + random.random() * 0.2)

    def export_member_content(
        self,
        url_token,
        out_path=None,
        kinds=("answers", "articles", "pins"),
        outdir=None,
        full=False,
        content=True,
        **kwargs,
    ):
        """Crawl profile lists into JSONL.

        ``outdir`` writes **one file per kind** (``<outdir>/answers.jsonl``,
        ``<outdir>/zvideos.jsonl`` ...), which is what you usually want; passing
        ``out_path`` instead merges everything into a single file with a ``kind``
        column.
        """
        kinds = tuple(kinds)
        unknown = [k for k in kinds if k not in MEMBER_KINDS]
        if unknown:
            raise ValueError(f"unknown kind(s) {unknown}; expected any of {list(MEMBER_KINDS)}")

        if outdir:
            os.makedirs(outdir, exist_ok=True)
            files, per_kind, total = {}, {}, 0
            for kind in kinds:
                if self.stop.is_set():
                    self.stop_requested = True
                    break
                target = os.path.join(outdir, f"{kind}.jsonl")
                tmp = target + ".part"
                written = 0
                with open(tmp, "w", encoding="utf-8") as fh:
                    for item in self.iter_member_list(
                        kind, url_token, full=full, content=content, **kwargs
                    ):
                        row = summarize_member_item(kind, item, content=content)
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        written += 1
                os.replace(tmp, target)
                files[kind] = os.path.abspath(target)
                per_kind[kind] = written
                total += written
            return {
                "user": url_token,
                "outdir": os.path.abspath(outdir),
                "items": total,
                "per_kind": per_kind,
                "files": files,
                "stopped": self.stop_requested,
                "capped": {
                    kind: NO_TIME_LIMIT
                    for kind in kinds
                    if kind in NO_TIME_KINDS and kwargs.get("limit") is None
                },
            }

        if not out_path:
            raise ValueError("export_member_content() needs either outdir= or out_path=")
        directory = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(directory, exist_ok=True)
        written = 0
        per_kind = {}
        tmp = out_path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            for kind in kinds:
                for item in self.iter_member_list(
                    kind, url_token, full=full, content=content, **kwargs
                ):
                    fh.write(
                        json.dumps(summarize_member_item(kind, item, content=content), ensure_ascii=False)
                        + "\n"
                    )
                    written += 1
                    per_kind[kind] = per_kind.get(kind, 0) + 1
        os.replace(tmp, out_path)
        return {"user": url_token, "out": os.path.abspath(out_path), "items": written,
                "per_kind": per_kind}

    def export_activities(
        self,
        url_token,
        out_path,
        page_size=20,
        limit=None,
        since=None,
        until=None,
        state_path=None,
        summarize=True,
        content=True,
        resume=True,
        append=None,
        source="moments",
    ):
        """Crawl a user's activity history into JSONL; returns a summary dict.

        Resuming is on by default: progress is kept in ``<out>.state.json`` unless
        ``state_path`` says otherwise.  When a state file already exists the new
        rows are **appended** to ``out_path`` (incremental update) instead of
        replacing the previously exported history.
        """
        if state_path is None:
            state_path = out_path + ".state.json"
        if append is None:
            append = bool(
                resume and state_path and os.path.exists(state_path) and os.path.exists(out_path)
            )
        directory = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(directory, exist_ok=True)
        # The state file describes the output file, so it is only usable when that
        # file still exists and is at least as long as the state claims.  A deleted
        # output would otherwise resume mid-history: missing newest rows, and a
        # ``count`` that counts rows which are no longer on disk.
        rows_on_disk = 0
        if os.path.exists(out_path):
            try:
                with open(out_path, "r", encoding="utf-8") as fh:
                    rows_on_disk = sum(1 for line in fh if line.strip())
            except OSError:
                rows_on_disk = 0
        restarted = False
        if resume and state_path and os.path.exists(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as fh:
                    claimed = int((json.load(fh) or {}).get("count") or 0)
            except (OSError, ValueError):
                claimed = 0
            if rows_on_disk < claimed:
                resume = False
                restarted = True
                try:
                    os.remove(state_path)
                except OSError:
                    pass
                try:
                    os.remove(out_path + ".part")
                except OSError:
                    pass

        # when appending, skip rows already present (a resumed page overlaps)
        known = set()
        if append:
            try:
                with open(out_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            known.add(json.loads(line).get("id"))
                        except ValueError:
                            continue
            except OSError:
                known = set()
        existing_rows = 0
        if append:
            try:
                with open(out_path, "r", encoding="utf-8") as fh:
                    existing_rows = sum(1 for line in fh if line.strip())
            except OSError:
                existing_rows = 0
        written = 0
        newest = oldest = None
        tmp = out_path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            stream = (
                self.iter_moments(
                    url_token,
                    limit=limit,
                    since=since,
                    until=until,
                    state_path=state_path,
                    resume=resume,
                )
                if source == "moments"
                else self.iter_activities(
                    url_token,
                    page_size=page_size,
                    limit=limit,
                    since=since,
                    until=until,
                    state_path=state_path,
                    resume=resume,
                )
            )
            for item in stream:
                record = summarize_activity(item, content=content) if summarize else item
                if append and record.get("id") in known:
                    continue
                known.add(record.get("id"))
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                written += 1
                created = item.get("created_time")
                if isinstance(created, int):
                    newest = created if newest is None else max(newest, created)
                    oldest = created if oldest is None else min(oldest, created)
        if append and written:
            with open(out_path, "a", encoding="utf-8") as dst, open(tmp, "r", encoding="utf-8") as src:
                for line in src:
                    dst.write(line)
            os.remove(tmp)
        elif append:
            os.remove(tmp)
        else:
            os.replace(tmp, out_path)
        total_rows = existing_rows + written
        if state_path and not os.path.exists(state_path):
            # stopped before the first page: still leave a usable resume point
            _write_json(
                state_path,
                {
                    "user": url_token,
                    "mode": "full",
                    "page_num": 1,
                    "offset": 0,
                    "newest_seen": None,
                    "count": total_rows,
                    "updated_at": int(time.time()),
                },
            )
        if state_path and os.path.exists(state_path):
            # the paginator counts rows it yielded; a resumed page yields duplicates
            # that we skip here, so the authoritative total is the file itself.
            try:
                with open(state_path, "r", encoding="utf-8") as fh:
                    state = json.load(fh)
            except (OSError, ValueError):
                state = {}
            state["count"] = total_rows
            _write_json(state_path, state)
        return {
            "user": url_token,
            "out": os.path.abspath(out_path),
            "items": written,
            "rows": total_rows,
            "restarted": restarted,
            "stopped": self.stop_requested,
            "newest": newest,
            "oldest": oldest,
            "appended": bool(append),
        }

    @staticmethod
    def _activity_key(item):
        target = item.get("target") or {}
        ident = item.get("id") or target.get("id") or target.get("url")
        return f"{item.get('verb')}:{ident}:{item.get('created_time')}"

    @staticmethod
    def _next_offset(page, offset, page_size):
        paging = page.get("paging") or {}
        if paging.get("is_end"):
            return None
        match = re.search(r"[?&]offset=(\d+)", paging.get("next") or "")
        if match:
            return int(match.group(1))
        return offset + page_size

    def paginate(self, first_page, limit=None):
        """Yield the items of a paging envelope (``data`` + ``paging.next``)."""
        page = first_page
        seen = 0
        while True:
            for item in page.get("data") or []:
                seen += 1
                yield item
                if limit and seen >= limit:
                    return
            nxt = (page.get("paging") or {}).get("next")
            if not nxt:
                return
            page = self.get(nxt.replace(API_HOST, ""), referer=f"{API_HOST}/")
            time.sleep(self.polite_delay)


# --------------------------------------------------------------------- helpers
def _write_json(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def created_ts(item, kind=None):
    """Creation time of a row, read from the field that kind documents.

    ``questions``/``articles``/``pins`` use ``created``, ``zvideos`` uses
    ``published_at``, answers/collections use ``created_time``; anything else
    falls back to scanning the usual names (and to ``updated`` for repos).
    """
    item = item or {}
    field = TIME_FIELDS.get(kind) if kind else None
    if field and item.get(field) is not None:
        try:
            return int(item[field])
        except (TypeError, ValueError):
            return None
    for name in ("created_time", "created", "published_at", "updated_time", "updated"):
        value = item.get(name)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _html_to_text(html):
    """HTML -> readable plain text (paragraphs become newlines)."""
    if not isinstance(html, str):
        return ""
    text = re.sub(r"<br\s*/?>", "\n", html, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_module.unescape(text)
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _images_in(html):
    """Image URLs referenced by a body (Zhihu wraps them in <figure>/<noscript>)."""
    if not isinstance(html, str):
        return []
    urls = []
    for match in re.findall(r'<img[^>]+src="([^"]+)"', html):
        if match not in urls:
            urls.append(match)
    return urls


def _extract_content(item):
    """Pull the full body out of an answer/article (HTML string) or a pin (blocks).

    Returns ``(plain_text, html_or_None)``.  Zhihu hands out the whole body for
    answers/articles and ``[{"content": ...}]`` blocks for pins; some routes only
    ship ``excerpt``, in which case the text is empty and the caller falls back.
    """
    raw = (item or {}).get("content")
    if isinstance(raw, list):  # pin rich text
        joined = "\n".join(
            (b.get("content") or b.get("title") or "")
            for b in raw
            if isinstance(b, dict)
        )
        return _html_to_text(joined), None
    if isinstance(raw, str):
        return _html_to_text(raw), raw
    return "", None


def _clean_text(value):
    value = value or ""
    value = re.sub(r"<[^>]+>\s*", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def summarize_member_item(kind, item, content=True):
    """Uniform row for answers / articles / pins / questions / zvideos / ...

    ``content=False`` omits the body columns (``content``/``content_html``/``images``).
    """
    item = item or {}
    created = created_ts(item, kind)
    text = ""
    if kind == "pins":
        blocks = item.get("content") if isinstance(item.get("content"), list) else []
        text = " ".join(
            b.get("content", "") for b in blocks if isinstance(b, dict) and b.get("content")
        )
    full_text, full_html = _extract_content(item)
    fallback = item.get("excerpt") or item.get("description") or item.get("headline") or ""
    # with --no-content the body is never requested, so the excerpt must not be built
    # from it either (the API's own excerpt is what the user asked for)
    text = _clean_text(text or (full_text if content else "") or fallback)
    title = item.get("title") or ""
    if kind == "answers":
        # an answer's headline is the question it answers
        title = (item.get("question") or {}).get("title") or title
    if not title and kind == "followees":
        title = item.get("name") or ""
    if not title:
        title = text[:60]
    body, content_source = full_text, "body"
    if not body:
        body, content_source = text, "excerpt"
    if not body:
        body, content_source = title, "title"
    if not body:
        content_source = "none"
    row = {
        "kind": kind,
        "id": item.get("id"),
        "created_time": created,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created))
        if created
        else None,
        "title": title,
        "excerpt": text[:200],
        "content": body,
        "content_source": content_source,
        "url": canonical_url(item),
        "author": (item.get("author") or {}).get("name"),
    }
    if full_html and content:
        row["content_html"] = full_html
        images = _images_in(full_html)
        if images:
            row["images"] = images
            if row["content_source"] in ("title", "none"):
                # image-only body: the title alone is not the content
                row["content"] = f"（图片内容，共 {len(images)} 张）"
                row["content_source"] = "image"
    if item.get("content_need_truncated"):
        row["content_truncated"] = True
    if not content:
        for key in ("content", "content_source", "content_html", "images", "content_truncated"):
            row.pop(key, None)
    for key in (
        "url_token",
        "name",
        "headline",
        "voteup_count",
        "comment_count",
        "like_count",
        "item_count",
        "answer_count",
        "follower_count",
        "articles_count",
        "play_count",
        "contributions_count",
    ):
        if item.get(key) not in (None, "", []):
            row[key] = item[key]
    return row


def canonical_url(target):
    """Rewrite ``api.zhihu.com/answers/1`` style urls into clickable web urls."""
    target = target or {}
    ident = target.get("id")
    kind = (target.get("type") or "").lower()
    raw = target.get("url") or ""
    if ident and kind:
        mapping = {
            "answer": f"https://www.zhihu.com/answer/{ident}",
            "question": f"https://www.zhihu.com/question/{ident}",
            "article": f"https://zhuanlan.zhihu.com/p/{ident}",
            "pin": f"https://www.zhihu.com/pin/{ident}",
            "zvideo": f"https://www.zhihu.com/zvideo/{ident}",
            "collection": f"https://www.zhihu.com/collection/{ident}",
            "column": f"https://www.zhihu.com/column/{ident}",
            "people": f"https://www.zhihu.com/people/{target.get('url_token') or ident}",
        }
        if kind in mapping:
            return mapping[kind]
    raw = raw.replace("https://api.zhihu.com/", "https://www.zhihu.com/")
    for pattern, template in (
        ("/api/v4/answers/", "https://www.zhihu.com/answer/"),
        ("/api/v4/questions/", "https://www.zhihu.com/question/"),
        ("/api/v4/columns/", "https://www.zhihu.com/column/"),
        ("/api/v4/zvideos/", "https://www.zhihu.com/zvideo/"),
        ("/api/v4/collections/", "https://www.zhihu.com/collection/"),
        ("/api/v4/people/", "https://www.zhihu.com/people/"),
    ):
        if pattern in raw:
            return template + raw.split(pattern, 1)[1].split("?")[0].strip("/")
    return raw


def summarize_activity(item, content=True):
    """Flatten an activity/moment row into a compact, uniform record.

    ``content=False`` drops the body (``content``/``content_html``/``images``) and keeps
    only the excerpt, which is what ``--no-content`` asks for.
    """
    target = item.get("target") or {}
    actor = item.get("actor") or target.get("author") or {}
    question = target.get("question") or {}
    created = item.get("created_time") or target.get("created_time")
    title = target.get("title") or question.get("title") or ""
    body = target.get("excerpt") or target.get("excerpt_new") or target.get("preview_text") or ""
    if content or not body:
        # --no-content: still fall back to the body for pins, which have no excerpt
        body = body or target.get("content") or ""
    if isinstance(body, list):  # pins store rich text as [{"content": ...}, ...]
        body = " ".join(
            part.get("content", "") if isinstance(part, dict) else str(part) for part in body
        )
    if isinstance(body, dict):
        body = body.get("content") or body.get("text") or json.dumps(body, ensure_ascii=False)
    if not isinstance(body, str):
        body = str(body)
    text = re.sub(r"<[^>]+>\s*", " ", body or "")
    text = re.sub(r"\s+", " ", text).strip()
    full_text, full_html = _extract_content(target)
    if not title:
        title = (full_text or text)[:60]  # pins/articles: show the opening words
    body, content_source = full_text, "body"
    if not body:
        body, content_source = text, "excerpt"
    if not body:
        body, content_source = title, "title"
    if not body:
        content_source = "none"
    row = {
        "id": item.get("id"),
        "verb": item.get("verb") or item.get("type"),
        "action_text": item.get("action_text"),
        "created_time": created,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created))
        if isinstance(created, int)
        else None,
        "target_type": target.get("type"),
        "target_id": target.get("id"),
        "author": actor.get("name"),
        "title": title,
        "excerpt": text[:200],
        "content": body,
        "content_source": content_source,
        "url": canonical_url(target),
        "voteup_count": target.get("voteup_count"),
        "comment_count": target.get("comment_count"),
    }
    if full_html and content:
        row["content_html"] = full_html
        images = _images_in(full_html)
        if images:
            row["images"] = images
            if row["content_source"] in ("title", "none"):
                # image-only body: the title alone is not the content
                row["content"] = f"（图片内容，共 {len(images)} 张）"
                row["content_source"] = "image"
    if target.get("content_need_truncated"):
        row["content_truncated"] = True
    if not content:
        for key in ("content", "content_source", "content_html", "images", "content_truncated"):
            row.pop(key, None)
    return row
