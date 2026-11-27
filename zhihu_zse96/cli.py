"""Command line front-end: ``python -m zhihu_zse96 <command>``.

Commands
--------
login      import a browser cookie (login) and persist it
logout     drop the persisted cookie
status     show the local session without touching the network
me         validate the cookie against /api/v4/me
refresh    same as ``me`` but also saves rotated cookies (keep-alive helper)
keepalive  loop ``refresh`` every N seconds
activities crawl a user's 动态 history into JSONL (resumable)
sign       print an x-zse-96 header for an arbitrary path (no cookie needed)
verify     prove a signature decodes back to the expected md5 tail
search     call /api/v4/search_v3
"""

import argparse
import json
import sys
import time

from .signature import (
    DEFAULT_ZSE93,
    build_source,
    extract_d_c0,
    md5_hex,
    open_signature,
    verify_signature,
    x_zse_96,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def _d_c0_from_args(args):
    if getattr(args, "d_c0", None):
        return args.d_c0
    if getattr(args, "cookie", None):
        return extract_d_c0(args.cookie)
    session = getattr(args, "_session", None)
    return session.d_c0 if session else ""


def _client(args):
    from .client import ZhihuClient

    return ZhihuClient(
        session_path=getattr(args, "session", None),
        x_zst_81=getattr(args, "zst81", "") or "",
        zse93=getattr(args, "zse93", DEFAULT_ZSE93),
    )


def _parse_time(value):
    """``2024-01-31`` / ``2024-01-31 12:00`` / raw unix timestamp."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return int(time.mktime(time.strptime(text, fmt)))
        except ValueError:
            continue
    raise SystemExit(f"无法解析时间: {value!r}（用 2024-01-31 或 unix 时间戳）")


# --------------------------------------------------------------------- commands
def cmd_sign(args):
    d_c0 = _d_c0_from_args(args)
    if not d_c0:
        print("缺少 d_c0：用 --d-c0 / --cookie，或先 login", file=sys.stderr)
        return EXIT_USAGE
    sig = x_zse_96(args.path, d_c0, args.zse93, args.zst81)
    if args.show_source:
        source = build_source(args.path, d_c0, args.zse93, args.zst81)
        print("s      =", source)
        print("md5(s) =", md5_hex(source))
    print(sig)
    return EXIT_OK


def cmd_verify(args):
    d_c0 = _d_c0_from_args(args)
    ok = verify_signature(args.signature, args.path, d_c0, args.zse93, args.zst81)
    print("OK" if ok else "MISMATCH")
    if args.verbose:
        try:
            tail, iv, ct = open_signature(args.signature)
            print("plain tail:", tail)
            print("iv        :", iv.hex())
            print("ct        :", ct.hex())
        except Exception as exc:  # noqa: BLE001
            print("decode error:", exc)
    return EXIT_OK if ok else EXIT_FAIL


def _install_stop_handlers(client):
    """Make a running crawl stoppable *safely*: finish the current page, keep the
    resume state, leave a complete JSONL behind.

    Triggers: ``q`` + Enter on the terminal, Ctrl+C (SIGINT), Ctrl+\\ (SIGQUIT),
    SIGTERM, SIGHUP.  The first signal only sets :class:`StopRequest`; a second
    Ctrl+C aborts immediately (already-written rows stay in the file).
    """
    import signal
    import threading

    stop = client.stop

    def handler(signum, frame):
        name = signal.Signals(signum).name
        if stop.is_set():
            print(f"\n{name}: 已请求退出，再次强制中断", file=sys.stderr)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            raise KeyboardInterrupt
        stop.request(name)
        print(
            f"\n{name}: 正在安全退出——本页写完后停止，进度已保存"
            "（再按一次 Ctrl+C 可强制中断）",
            file=sys.stderr,
        )

    for attr in ("SIGINT", "SIGTERM", "SIGQUIT", "SIGHUP"):
        sig = getattr(signal, attr, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):  # non-main thread / unsupported platform
            pass

    if sys.stdin and sys.stdin.isatty():
        def watch():
            for line in sys.stdin:
                if line.strip().lower() in ("q", "quit", "exit", "退出"):
                    stop.request("q")
                    print("\n收到 q：正在安全退出，本页写完后停止", file=sys.stderr)
                    return

        threading.Thread(target=watch, name="zhihu-stop-watch", daemon=True).start()
        print("提示: 运行中按 q 回车（或 Ctrl+C）可安全退出，进度会保留", file=sys.stderr)

    return stop


def _parse_limit(value):
    """``--limit 50`` or ``--limit infinite`` (unbounded)."""
    text = str(value).strip().lower()
    if text in ("infinite", "inf", "unlimited", "all", "∞", "-1"):
        return float("inf")
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("--limit 需要整数，或 infinite 表示不限")


def _session_hint(exc):
    """Keep the real reason (no ticket / zse-ck gate / revoked) instead of a generic line."""
    reason = getattr(exc, "message", "") or str(exc)
    if "zse-ck" in reason or "人机校验" in reason:
        return f"被知乎人机校验拦截：{reason}"
    if "空列表" in reason:
        return "接口返回空列表（未登录）：请先 login 导入 cookie"
    return f"未登录或 cookie 已失效，请重新 login（{reason}）"


def cmd_login(args):
    from .client import SessionExpired, ZhihuError

    cookie = args.cookie
    if cookie in ("-", None) or args.stdin:
        cookie = sys.stdin.read()
    client = _client(args)
    try:
        me = client.login_with_cookie(cookie, validate=not args.no_validate)
    except SessionExpired as exc:
        print(f"登录失败（cookie 无效或已过期）: {exc}", file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, ValueError, OSError) as exc:
        print(f"登录失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.no_validate:
        print(f"已保存 cookie（未校验）-> {client.session_path}")
        return EXIT_OK
    print(f"登录成功: {me.get('name')} (url_token={me.get('url_token')})")
    print(f"cookie 已保存 -> {client.session_path}")
    return EXIT_OK


def cmd_logout(args):
    client = _client(args)
    client.logout()
    print("已退出并删除本地 cookie")
    return EXIT_OK


def cmd_status(args):
    client = _client(args)
    print(json.dumps(client.status(), ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_me(args):
    from .client import SessionExpired, ZhihuError

    client = _client(args)
    try:
        me = client.me()
    except SessionExpired as exc:
        print(_session_hint(exc), file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, OSError) as exc:
        print(f"请求失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    keep = ("name", "url_token", "id", "headline", "answer_count", "articles_count",
            "follower_count", "following_count")
    for key in keep:
        if key in me:
            print(f"{key:16s} {me[key]}")
    return EXIT_OK


def cmd_refresh(args):
    from .client import SessionExpired, ZhihuError

    client = _client(args)
    try:
        me = client.refresh()
    except SessionExpired:
        print("cookie 已失效，请重新 login", file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, OSError) as exc:
        print(f"刷新失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    print(f"cookie 有效: {me.get('name')} (刷新于 {time.strftime('%Y-%m-%d %H:%M:%S')})")
    return EXIT_OK


def cmd_keepalive(args):
    """Ping /api/v4/me on a schedule so the session stays warm and cookies rotate."""
    from .client import SessionExpired, ZhihuError

    client = _client(args)
    count = 0
    while args.count == 0 or count < args.count:
        count += 1
        try:
            me = client.refresh()
            print(
                f"[{time.strftime('%H:%M:%S')}] ok {me.get('name')} "
                f"cookies={len(client.session.cookies)}"
            )
        except SessionExpired:
            print("cookie 已失效，请重新 login", file=sys.stderr)
            return EXIT_FAIL
        except (ZhihuError, OSError) as exc:
            print(f"[{time.strftime('%H:%M:%S')}] 失败: {exc}", file=sys.stderr)
        if args.count and count >= args.count:
            break
        time.sleep(args.interval)
    return EXIT_OK


def cmd_activities(args):
    from .client import SessionExpired, ZhihuError

    client = _client(args)
    _install_stop_handlers(client)
    since = _parse_time(args.since)
    until = _parse_time(args.until)
    state_path = args.state
    if state_path is None and args.out and args.resume:
        state_path = args.out + ".state.json"

    if args.out:
        try:
            summary = client.export_activities(
                args.user,
                args.out,
                page_size=args.page_size,
                limit=args.limit,
                since=since,
                until=until,
                state_path=state_path,
                summarize=not args.raw,
                content=not args.no_content,
                source=args.source,
            )
        except SessionExpired:
            print("未登录或 cookie 已失效，请重新 login", file=sys.stderr)
            return EXIT_FAIL
        except (ZhihuError, OSError) as exc:
            print(f"抓取失败: {exc}", file=sys.stderr)
            return EXIT_FAIL
        news = time.strftime("%Y-%m-%d %H:%M", time.localtime(summary["newest"])) if summary["newest"] else "-"
        olds = time.strftime("%Y-%m-%d %H:%M", time.localtime(summary["oldest"])) if summary["oldest"] else "-"
        if summary.get("restarted"):
            print("输出文件缺失或与状态不一致，已从头重爬", file=sys.stderr)
        if summary.get("stopped"):
            print(
                f"已安全退出（{client.stop.reason}）：本次写入 {summary['items']} 条，"
                f"文件累计 {summary.get('rows', summary['items'])} 行；"
                "重跑同一条命令即可接着爬",
                file=sys.stderr,
            )
        print(f"共 {summary['items']} 条动态，时间范围 {olds} ~ {news}")
        mode = "追加" if summary.get("appended") else "写入"
        print(f"已{mode} {summary['out']}")
        if state_path:
            print(f"续爬状态 {state_path}（文件累计 {summary.get('rows', summary['items'])} 行，下次自动接续）")
        return EXIT_OK

    produced = 0
    stream = (
        client.iter_moments(
            args.user,
            limit=args.limit,
            since=since,
            until=until,
            state_path=state_path,
            resume=args.resume,
        )
        if args.source == "moments"
        else client.iter_activities(
            args.user,
            page_size=args.page_size,
            limit=args.limit,
            since=since,
            until=until,
            state_path=state_path,
            resume=args.resume,
        )
    )
    try:
        for item in stream:
            from .client import summarize_activity

            record = item if args.raw else summarize_activity(item, content=not args.no_content)
            print(json.dumps(record, ensure_ascii=False))
            produced += 1
    except SessionExpired as exc:
        print(_session_hint(exc), file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, OSError) as exc:
        print(f"抓取失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    print(f"# {produced} 条", file=sys.stderr)
    return EXIT_OK


def cmd_content(args):
    from .client import MEMBER_KINDS, SessionExpired, ZhihuError

    client = _client(args)
    _install_stop_handlers(client)
    since = _parse_time(args.since)
    until = _parse_time(args.until)
    raw_kinds = (args.kinds or "").strip()
    if raw_kinds in ("all", "ALL", "全部"):
        kinds = MEMBER_KINDS
    else:
        kinds = tuple(k.strip() for k in raw_kinds.split(",") if k.strip())
    if not kinds:
        print(f"抓取失败: 未指定类型，可选 {', '.join(MEMBER_KINDS)}", file=sys.stderr)
        return EXIT_FAIL
    if args.no_content and args.full:
        print("提示: --no-content 已生效，--full 被忽略", file=sys.stderr)
    if not args.out and not args.outdir:
        print("抓取失败: 需要 --outdir DIR（每类一个文件）或 --out FILE（合并一个文件）",
              file=sys.stderr)
        return EXIT_FAIL
    state_path = args.state or (args.out + ".state.json" if (args.out and args.resume) else None)
    try:
        summary = client.export_member_content(
            args.user,
            args.out,
            kinds=kinds,
            outdir=args.outdir,
            page_size=args.page_size,
            limit=args.limit,
            since=since,
            until=until,
            state_path=state_path,
            resume=args.resume,
            full=args.full,
            content=not args.no_content,
        )
    except SessionExpired as exc:
        print(_session_hint(exc), file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, OSError, ValueError) as exc:
        print(f"抓取失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if summary.get("restarted"):
        print("输出文件缺失或与状态不一致，已从头重爬", file=sys.stderr)
    if summary.get("stopped"):
        print(f"已安全退出（{client.stop.reason}）：已写出的文件保持完整", file=sys.stderr)
    detail = " ".join(f"{k}={v}" for k, v in summary["per_kind"].items())
    print(f"共 {summary['items']} 条（{detail}）")
    for kind, cap in (summary.get("capped") or {}).items():
        print(f"  提示: {kind} 没有时间字段，默认只取 {cap} 条（用 --limit infinite 可全量）",
              file=sys.stderr)
    if summary.get("files"):
        for kind, path in summary["files"].items():
            print(f"  {kind:22s} -> {path}")
    else:
        print(f"已写入 {summary['out']}")
    return EXIT_OK


def cmd_search(args):
    from .client import SessionExpired, ZhihuError

    client = _client(args)
    try:
        data = client.search(args.query, limit=args.limit, offset=args.offset)
    except SessionExpired:
        print("未登录或 cookie 已失效，请先 login", file=sys.stderr)
        return EXIT_FAIL
    except (ZhihuError, OSError) as exc:
        print(f"请求失败: {exc}", file=sys.stderr)
        if hasattr(exc, "payload"):
            print(json.dumps(exc.payload, ensure_ascii=False, indent=2)[:1200], file=sys.stderr)
        return EXIT_FAIL
    for item in data.get("data") or []:
        obj = item.get("object") or item
        title = (item.get("highlight") or {}).get("title") or obj.get("title") or ""
        print(f"[{item.get('type', '?')}] {title}")
        if obj.get("url"):
            print("   ", obj["url"])
    paging = data.get("paging") or {}
    if paging.get("is_end") is False:
        print(f"... 还有更多（{paging.get('next')}）")
    return EXIT_OK


# ----------------------------------------------------------------------- parser
def build_parser():
    p = argparse.ArgumentParser(
        prog="zhihu_zse96",
        description="知乎 x-zse-96 (2.0) 纯 Python 签名 / 登录 / 动态抓取工具",
    )
    p.add_argument("--session", default=None, help="cookie 文件路径（默认 ~/.config/zhihu_zse96/session.json）")
    p.add_argument("--zse93", default=DEFAULT_ZSE93, help="x-zse-93，默认 101_3_3.0")
    p.add_argument("--zst81", default="", help="可选的 x-zst-81")
    # ``--session``/``--zse93``/``--zst81`` may be given before *or* after the
    # sub-command; the copies on the sub-parsers use SUPPRESS so they never
    # clobber a value that was passed before the sub-command.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--session", default=argparse.SUPPRESS)
    common.add_argument("--zse93", default=argparse.SUPPRESS)
    common.add_argument("--zst81", default=argparse.SUPPRESS)

    sub = p.add_subparsers(dest="cmd", required=True)

    def add_sign_args(sp):
        sp.add_argument("--d-c0", help="d_c0 cookie 的值（含 |时间戳）")
        sp.add_argument("--cookie", help="完整 Cookie 字符串，自动抽取 d_c0")

    s = sub.add_parser("sign", parents=[common], help="为 path?query 生成 x-zse-96")
    s.add_argument("path", help='如 "/api/v4/search_v3?q=python&limit=20"')
    s.add_argument("-v", "--show-source", action="store_true", help="同时打印被签名的 s 与 md5")
    add_sign_args(s)
    s.set_defaults(func=cmd_sign)

    v = sub.add_parser("verify", parents=[common], help="校验签名是否由给定字符串产生")
    v.add_argument("signature", help="x-zse-96 的值，如 2.0_xxx")
    v.add_argument("path")
    v.add_argument("-v", "--verbose", action="store_true")
    add_sign_args(v)
    v.set_defaults(func=cmd_verify)

    lg = sub.add_parser("login", parents=[common], help="导入浏览器 cookie 完成登录并保存")
    lg.add_argument("--cookie", help="cookie 字符串，或含 cookie 的 txt/json 文件；'-' 表示从 stdin 读")
    lg.add_argument("--stdin", action="store_true", help="从标准输入读取 cookie")
    lg.add_argument("--no-validate", action="store_true", help="不调用 /api/v4/me 校验")
    lg.set_defaults(func=cmd_login)

    lo = sub.add_parser("logout", parents=[common], help="删除本地 cookie")
    lo.set_defaults(func=cmd_logout)

    st = sub.add_parser("status", parents=[common], help="查看本地登录状态（不联网）")
    st.set_defaults(func=cmd_status)

    me = sub.add_parser("me", parents=[common], help="校验 cookie 并打印当前用户")
    me.set_defaults(func=cmd_me)

    rf = sub.add_parser("refresh", parents=[common], help="刷新并保存 cookie（保持登录）")
    rf.set_defaults(func=cmd_refresh)

    ka = sub.add_parser("keepalive", parents=[common], help="定时刷新 cookie（长期保持登录）")
    ka.add_argument("--interval", type=int, default=600, help="间隔秒数，默认 600")
    ka.add_argument("--count", type=int, default=1, help="刷新次数，0 表示一直运行")
    ka.set_defaults(func=cmd_keepalive)

    act = sub.add_parser("activities", parents=[common], help="抓取用户动态历史（可续爬、可导出 JSONL）")
    act.add_argument("user", help="用户 url_token，如 zhihuadmin 或主页 /people/<token>")
    act.add_argument("--out", help="导出 JSONL 路径；不给则逐行打印")
    act.add_argument("--limit", type=_parse_limit, default=None, help="最多抓多少条；infinite 表示不限")
    act.add_argument("--page-size", type=int, default=20)
    act.add_argument("--since", help="起始时间（更早的停止），如 2023-01-01")
    act.add_argument("--until", help="结束时间（更晚的跳过）")
    act.add_argument("--state", help="续爬状态文件；默认 <out>.state.json")
    act.add_argument("--no-resume", dest="resume", action="store_false", help="忽略已有进度")
    act.add_argument(
        "--no-content",
        action="store_true",
        help="不抓正文（只保留 excerpt/标题，文件小很多；配合 --raw 时无效果）",
    )
    act.add_argument("--raw", action="store_true", help="输出原始 JSON 而不是摘要")
    act.add_argument(
        "--source",
        choices=("moments", "v4"),
        default="moments",
        help="moments=/api/v3/moments/... （站点现用接口，默认）；v4=/api/v4/members/...（现返回空）",
    )
    act.set_defaults(func=cmd_activities, resume=True)

    q = sub.add_parser("content", parents=[common], help="抓取用户各类内容（回答/文章/想法/提问/视频/收藏夹/专栏/关注）")
    q.add_argument("user", help="用户 url_token")
    q.add_argument("--outdir", help="输出目录：每个类型一个文件，如 result/zvideos.jsonl")
    q.add_argument("--out", help="合并到单个 JSONL（带 kind 列）")
    q.add_argument(
        "--no-content",
        action="store_true",
        help="不抓正文：只保留 excerpt/标题，且列表接口不再请求 content 字段（文件小很多）",
    )
    q.add_argument(
        "--full",
        action="store_true",
        help="逐条再取一次详情，让 content 是全文（列表接口只给开头约 200 字）",
    )
    q.add_argument(
        "--kinds",
        default="answers,articles,pins",
        help="逗号分隔，或 all。可选：answers,articles,pins,questions,zvideos,"
             "collections,column-contributions,followees",
    )
    q.add_argument(
        "--limit",
        type=_parse_limit,
        default=None,
        help="每个类型最多多少条；infinite 表示不限（默认：无时间字段的类型只取 10 条）",
    )
    q.add_argument("--page-size", type=int, default=20)
    q.add_argument("--since", help="起始时间，如 2023-01-01")
    q.add_argument("--until", help="结束时间")
    q.add_argument("--state", help="续爬状态文件")
    q.add_argument("--no-resume", dest="resume", action="store_false", help="忽略已有进度")
    q.set_defaults(func=cmd_content, resume=True)

    q = sub.add_parser("search", parents=[common], help="调用 /api/v4/search_v3 搜索")
    q.add_argument("query")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--offset", type=int, default=0)
    q.set_defaults(func=cmd_search)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
