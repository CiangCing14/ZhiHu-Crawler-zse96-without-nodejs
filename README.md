# ZhiHu-Crawler — 知乎 `x-zse-96` (2.0) 纯 Python 签名

按 [《知乎 x-zse-96 逆向》](https://segmentfault.com/a/1190000042751896) 的思路还原，
但**不使用 Node.js、不跑 JS 引擎、不启动浏览器**：文章里那坨 jsdom + 补环境的操作，
在这里被彻底拆成了三件可以硬编码的事——一个魔改 SM4、一张位表、一段 md5 流水线。

```
zhihu_zse96/
├── tables.py     # 从混淆 VM 里扒出来的常量：S 盒、32 个轮密钥、编码字母表与掩码
├── cipher.py     # "laes" = 魔改 SM4（32 轮 / 固定密钥表）+ CBC
├── codec.py      # 魔改 base64：逆序取字节、LSB 优先、6 bit 一组、按位异或掩码
├── signature.py  # 拼串 → md5 → 取后 18 位 → PKCS#7 → 加密 → 编码 → "2.0_" 前缀
├── session.py    # cookie 解析 / 0600 持久化 / Set-Cookie 轮换 / 过期判定
├── transport.py  # requests 与 urllib 两种后端，同一接口（便于离线测试）
├── client.py     # 签名请求 + 登录保持 + 动态/回答/文章抓取（可分页、可续爬）
├── cli.py        # python -m zhihu_zse96 login|status|me|activities|content|...
└── __init__.py
tests/test_signature.py   # 与浏览器 JS 逐字节对齐的回归测试
tests/test_client.py      # 登录、持久化、分页、续爬、导出的离线测试（假 transport）
docs/reverse-engineering.md  # 完整还原过程（含定位手法、踩坑记录）
```

无第三方依赖即可签名（`hashlib` + `os`）；只用 `client.py` 时建议装 `requests`。

## 快速开始

```bash
cd /home/a/Downloads/ZhiHu-Crawler

# 1) 生成 header（d_c0 从 cookie 里取）
python -m zhihu_zse96 sign "/api/v4/search_v3?q=python&limit=20" \
    --cookie "d_c0=ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128; _zap=..."

# 2) 自检：签名能否反解回原串
python -m zhihu_zse96 verify "2.0_...." "/api/v4/search_v3?q=python&limit=20" \
    --d-c0 "ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128"

# 3) 直接打接口（自动 bootstrap d_c0，逐请求重新签名）
python -m zhihu_zse96 search "狼的孩子雨和雪" --limit 5

# 4) 回归测试（签名 + 登录/分页/导出，全部离线）
python tests/test_signature.py
python tests/test_client.py
```

作为库用：

```python
from zhihu_zse96 import x_zse_96, extract_d_c0, verify_signature

d_c0 = extract_d_c0("d_c0=ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128; _zap=...")
path = "/api/v4/search_v3?t=general&q=python&correction=1&offset=0&limit=20"

sig = x_zse_96(path, d_c0)                 # -> "2.0_<64 字符>"
assert verify_signature(sig, path, d_c0)   # 反解自检，永远成立

import requests
requests.get("https://www.zhihu.com" + path, headers={
    "x-zse-93": "101_3_3.0",
    "x-zse-96": sig,
    "x-requested-with": "fetch",
    "Referer": "https://www.zhihu.com/search?q=python",
}, cookies={"d_c0": d_c0})
```

`x-zse-93` 是版本号（网页端 `101_3_3.0`），`d_c0` 是 cookie，`x-zst-81` 可选：
接口不带它也能过，若带上则必须一起进签名串（`x_zse_96(path, d_c0, zse81="...")`）。

## 登录、登录保持与用户动态历史

知乎网页端的“登录”本身就是一个 cookie：`z_c0` 是会话票据，`d_c0` 参与 `x-zse-96` 签名。
所以**登录 = 把已登录浏览器的 cookie 导进来**，没有需要绕的验证码接口。

### 1) cookie 登录

```bash
# 字符串（DevTools → Network → 任意请求 → 请求头里的 Cookie）
python -m zhihu_zse96 login --cookie "z_c0=...; d_c0=...; _xsrf=...; _zap=..."

# 文件：curl 的 cookie 文件、扩展导出的 JSON 数组/对象都认
python -m zhihu_zse96 login --cookie cookies.txt

# 标准输入（不留命令历史，推荐）
pbpaste | python -m zhihu_zse96 login --stdin
```

成功后写 `~/.config/zhihu_zse96/session.json`（0600），并记下 `name` / `url_token`；
之后所有命令自动携带。`--session PATH` 可改用别的文件。

### 2) 登录保持

| 命令 | 作用 |
| --- | --- |
| `status` | 本地状态（是否登录、cookie 数量、文件路径），不联网 |
| `me` | 调 `/api/v4/me` 校验 cookie 是否还活着 |
| `refresh` | 校验 + 保存轮换后的 cookie |
| `keepalive --interval 600 --count 0` | 定时续期，长期保持 |
| `logout` | 删除本地 cookie |

每次请求都会吸收 `Set-Cookie`（知乎会轮换 `d_c0`），有变化就回写文件；
cookie 失效时抛 `SessionExpired`，CLI 直接提示重新 login。

`--session` 省略时默认读写 `~/.config/zhihu_zse96/session.json`。这里踩过两个坑，都已修掉：

* 早期版本会打印“cookie 已保存 -> None”：`None` 被当成路径透传，写入被静默跳过；
* 更隐蔽的一个：`--session` 省略时传进来的 `None` 直接喂给了 `ZhihuSession.load()`，
  于是**读取**被跳过 —— 明明刚登录成功，下一条命令却“未登录”，而且匿名会话的
  `Set-Cookie` 还会把磁盘上带 `z_c0` 的文件覆盖成只剩 `_xsrf`/`sec_token`。
  现在统一走解析后的 `session_path`，并且 `_save()` 在内存里没有票时不会覆盖磁盘上的登录态。

**`__zse_ck` 过期会毒化所有请求**：知乎这时返回 403 的
`<meta id="zh-zse-ck" content="...">` 人机校验页。客户端识别到该页面会丢掉本地
`__zse_ck` 后重试一次（API 不带该令牌也放行）；仍被拦则抛 `SessionExpired`，
提示用浏览器过验证后重新导出 cookie。

### 3) 用户动态历史

```bash
# 逐行打印（摘要 JSON）
python -m zhihu_zse96 activities zhihuadmin --limit 50

# 导出 JSONL；中断后再跑同一条命令即从断点继续（状态文件 <out>.state.json）
python -m zhihu_zse96 activities zhihuadmin --out data/zhihuadmin.jsonl

# 时间窗口：比 since 更早的自动停
python -m zhihu_zse96 activities zhihuadmin --out data/a.jsonl --since 2023-01-01

# 动态之外再抓各类内容；--outdir 让每个门类各写一个文件
python -m zhihu_zse96 content gong-ge-cheng-52 --outdir result --kinds all --limit 10
#   -> result/answers.jsonl  result/articles.jsonl  result/pins.jsonl
#      result/questions.jsonl result/zvideos.jsonl result/collections.jsonl
#      result/column-contributions.jsonl result/followees.jsonl

# 合并成一个文件（带 kind 列）也可以
python -m zhihu_zse96 content zhihuadmin --out data/content.jsonl --kinds answers,articles,pins
```

```python
from zhihu_zse96 import ZhihuClient

api = ZhihuClient()                                  # 自动读 session 文件
api.login_with_cookie(open("cookies.txt").read())    # 只需一次

for act in api.iter_moments("zhihuadmin", since=1672531200):   # v3 moments 接口
    print(act["verb"], act["created_time"])

for act in api.iter_activities("zhihuadmin", page_size=20):    # v4 旧接口（现返回空）
    print(act["verb"])

print(api.export_activities("zhihuadmin", "data/zhihuadmin.jsonl"))
# {'user':..., 'out':..., 'items': 1234, 'newest': ..., 'oldest': ...}

print(api.export_member_content("zhihuadmin", "data/content.jsonl",
                                kinds=("answers", "articles", "pins")))
```

要点：

* **动态走 `/api/v3/moments/<token>/activities`**（站点前端实际在用的接口，每页 7 条，
  `paging.next` 带 `offset` 毫秒时间戳 + `page_num`）。老的
  `/api/v4/members/<token>/activities` 仍返回 200，但 `data` 恒为空，别再用它；
  `--source v4` 只作对照。
* **`activities` 抓到的正文就是全文，不需要 `--full`（也没有这个参数）。** 把动态里每条
  `target.content` 与详情接口 `/api/v4/answers|articles/<id>` 逐条比对：抽出的**纯文本逐字
  相同**；HTML 长度偶有差异，只是因为图片地址写法不同（动态用 `v2-xxx_b.jpg` 原图，详情用
  `50/v2-xxx_720w.jpg?source=...` 缩略图），把 `<img>` 标签抹平后两段 HTML 完全一致。
  少数 `feed` 推荐卡片接口本身不带正文（`content_source` 标成 `excerpt`/`title`），那是接口本身
  就没有正文，不是被截断——想连这些也回源补正文，才需要在 `activities` 上另做 `--full`。
  `--full` 只对下面的 `content` 子命令有意义：那条路走个人页列表接口，长回答只给开头约 200 字。
* 每页都重新签名（IV 随机）、`created_time` 去重、限速 `polite_delay`
  （默认 0.35s + 抖动）、写文件先落 `.part` 再原子改名。
* 八个门类各走自己的接口（都按 `offset` 翻页，`paging.next` 决定下一页）：

  | kind | 接口 |
  | --- | --- |
  | `answers` | `/api/v4/members/<t>/answers?include=...&limit&offset` |
  | `articles` | `/api/v4/members/<t>/articles?include=...&limit&offset` |
  | `pins` | `/api/v4/v2/pins/<t>/moments?limit&offset`（404 时退回 `/members/<t>/pins`） |
  | `questions` | `/api/v4/members/<t>/questions?limit&offset` |
  | `zvideos` | `/api/v4/members/<t>/zvideos?limit&offset` |
  | `collections` | `/api/v4/people/<t>/collections?limit&offset` |
  | `column-contributions` | `/api/v4/members/<t>/column-contributions?limit&offset` |
  | `followees` | `/api/v4/members/<t>/followees?limit&offset` |

  每行都带 **`content`**（正文纯文本，段落以换行分隔）：回答/文章来自 `content` 的 HTML，
  想法来自 `[{content}]` 富文本块；同时保留 `content_html`（原始 HTML）和 `images`
  （正文里的图片地址），以及 `content_source` 说明这段字是从哪来的：
  `body`（正文）/ `excerpt`（摘要）/ `title`（该门类只有标题）/ `image`（纯图片，内容为
  `（图片内容，共 N 张）`）。因此 `content` 在 8 个门类里都不会是空串——只有 `title` 的
  门类（questions / collections / column-contributions）会把标题放进 `content`。`content` 子命令的列表接口对长回答只给开头约 200 字且**不置** `content_need_truncated`，
  要全文就加 `--full`（逐条再取 `/api/v4/answers/<id>`，慢一倍但 `content` 完整；只有 `content`
  子命令需要，`activities` 不用）；
  反过来要小文件就加 `--no-content`（见下）：

      python3 -m zhihu_zse96 content gong-ge-cheng-52 --outdir result --kinds answers --full --limit 20

  **默认抓 `content`，可用 `--no-content` 关掉。** 关掉后行里不再有
  `content`/`content_html`/`images`/`content_source`，只留 `excerpt`（接口自带的摘要）；
  更关键的是列表请求的 `include` 里也不再带 `content` 字段，服务器根本不会传正文。
  实测同样 3 篇文章：**705 KB → 1.7 KB**；10 条动态 34 KB → 7 KB。`--no-content` 与
  `--full` 同时给时以前者为准（CLI 会提示 `--full` 被忽略）。

      python3 -m zhihu_zse96 content gong-ge-cheng-52 --outdir result --kinds all --no-content
      python3 -m zhihu_zse96 activities gong-ge-cheng-52 --out data/a.jsonl --no-content

  **无时间字段的类别默认只取 10 条**：`followees` 没有任何时间戳，`--since/--until`
  对它无从下手，所以默认停在 10 条（CLI 会打一行提示）；要全量就显式写
  `--limit infinite`。这样 `--kinds all --since ...` 能正常收尾，不会被关注列表拖成
  几千条的漫游。`zvideos` 用 `published_at` 当创建时间，属于有时间的一类。

  `column-contributions` 的每行是 `{"column": {...}, "contributions_count": n}`，
  客户端会自动铺平成专栏对象；`followees` 没有时间，`created_time` 为 `null`，
  用 `url_token` / `name` 标识；`collections` 的 `created_time` 是收藏夹创建时间。

* **`answers`/`articles`/`questions`/`zvideos`/`pins` 这几条路由只要带上 `x-zse-93` 就回 403 `code=10003 请求参数异常，请升级客户端后重试`**
  —— 与签名对不对无关（换成垃圾 `x-zse-96` 也一样，只发 93 不发 96 也一样），同一个 URL
  不带签名头反而是 200。客户端因此按路径记住“该裸发”的接口：先按正常流程签一次，
  一旦收到 10003 就丢掉 `x-zse-93`/`x-zse-96` 立刻重试，并把该路径加入 `_unsigned_paths`，
  后续请求直接裸发。动态（v3 moments）和 `/api/v4/me` 仍然带签名，不受影响。
* 摘要里 `url` 会从 `api.zhihu.com/answers/1` 改写成可点的
  `www.zhihu.com/answer/1`（文章 → `zhuanlan.zhihu.com/p/<id>`，想法 → `/pin/<id>`）；
  想法没有标题，用正文开头 60 字兜底。

续爬状态默认落在 `<out>.state.json`，字段是 `mode`（`full` 走到一半 / `caught_up` 已追平）、
`offset`/`page_num`、`newest_seen` 和 `count`。`count` 是**输出文件的实际行数**
（续爬时同一页会被重读，重复行既不写文件也不计入 `count`；早期版本按“抓到的行数”累计，
导致续爬后 `count` 比文件行数大，已修）：

* 中断后再跑同一命令 → 从存下的 `page_num`/`offset` 继续，不重头；
* 追平后再跑 → 只取比 `newest_seen` 更新的动态，一碰到旧数据就停（增量更新），
  新记录**追加**到原 JSONL 末尾，不会覆盖已经导出的历史；
* **不要请求 brotli**：`requests` 默认会带 `Accept-Encoding: gzip, deflate, br, zstd`，
  而 urllib3+`brotli` 在解码某些大响应时会抛
  `Received response with content-encoding: br, but failed to decode it`。
  传输层现在固定只发 `gzip, deflate`；万一服务端仍回 `br`，捕获解码错误后用
  `Accept-Encoding: identity` 重试一次，不会让整轮抓取失败。
* `--no-resume` 忽略记录，从头抓（会重写文件）；
* **状态文件只描述它自己的那个输出文件**：如果 JSONL 被删掉或被截短（行数 < 状态里的
  `count`），续爬会从头开始，并清掉残留的 `.part` 和旧状态，CLI 会打一行
  “输出文件缺失或与状态不一致，已从头重爬”。否则会出现“只剩后半段、`count` 却是全量”
  的假象（`data/a.jsonl` 那种情况）。

`--limit` 只限制本次产出条数，状态记录的是“已消费到的位置”，所以下次不会漏条目；
续爬时同一页会重读，导出端按已有 JSONL 的 id 去重，所以不会写重复行。

### 4) 安全退出（q + Enter / Ctrl+C）

长历史爬到一半想停，不要直接杀进程——那会留下半个 `.part`，状态和文件对不上。运行中：

* 按 **`q` 回车**（也认 `quit` / `exit` / `退出`）→ 本次抓取在当前页写完后停止；
* **Ctrl+C**（SIGINT）、`Ctrl+\\`（SIGQUIT）、`SIGTERM`、`SIGHUP` 同样处理；
* 再按一次 Ctrl+C 才是强制中断（已写出的行仍留在文件里）。

安全退出的收尾动作与正常结束一致：`.part` 改名为正式文件、续爬状态里
`count` = 文件实际行数、`mode=full` 记住下一位置，CLI 打印

    收到 q：正在安全退出，本页写完后停止
    已安全退出（q）：本次写入 14 条，文件累计 14 行；重跑同一条命令即可接着爬

重跑同一条命令就从断点继续（重读的那一页按 id 去重，不会写重复行）。
只有 stdin 是终端时才会挂 `q` 监听；cron/管道场景下仍可用信号安全退出。

### 5) 错误分层

| 现象 | 含义 | 处理 |
| --- | --- | --- |
| `SessionExpired` / `code=100 ERR_TICKET_NOT_EXIST` | `z_c0` 无效或过期 | 重新 `login` |
| `code=40353 need_login` | 该 IP/会话被要求登录（风控） | 换已登录 cookie 或网络 |
| `code=40353` + `unhuman` 跳转 | 人机校验 | 浏览器过一次后重导 cookie |
| `HTTP 200` 但 `{"data": []}` | 未登录时动态接口的静默空列表（不是“没有动态”） | 先 `login`；本客户端已把“首屏为空 + 无 z_c0”判为 `SessionExpired` |
| `ZhihuError code=100 请求头或参数封装错误` | 缺 cookie/头，或被前置校验拦下 | 检查 `d_c0`/`z_c0` 是否带全 |

## 算法（与原 JS 逐字节对齐）

```
s      = zse93 + "+" + path?query + "+" + d_c0 [+ "+" + x_zst_81]
md5(s) = 32 位小写 hex（m）
plain  = m[14:]  +  PKCS#7（补值 = 16 - len%16，整除补整块 16）
iv     = 16 字节随机数
ct     = laes_cbc_encrypt(plain, iv)
x-zse-96 = "2.0_" + codec(iv || ct)
```

对照文章里的混淆代码，这些就分别是：

| 文章里的写法 | 实际含义 |
| --- | --- |
| `s = [zse93, url, dc0, xZst81].filter(Boolean).join("+")` | 拼接待签名串 |
| `f()(s)` | 标准 MD5（`hashlib.md5`） |
| `__g.r(e)` / `__g.x(e,t)` | 魔改 SM4 单块 / CBC 模式 |
| `h.zb` / `h.zk` | 自定义 S 盒（256 字节）/ 32 个固定轮密钥 |
| `F(r).encrypt(...)` 的输出 | 自定义字母表的 6-bit 编码（**不是**标准 base64） |

### 魔改 SM4（`cipher.py`）

```
G(x)  : 4 字节查 S 盒拼回 32 位数 r，返回 r ^ r<<<2 ^ r<<<10 ^ r<<<18 ^ r<<<24
r(b)  : n[0..3] = b 的大端 32 位字
        for i in 0..31: n[i+4] = n[i] ^ G(n[i+1]^n[i+2]^n[i+3]^rk[i])
        输出 (n[35], n[34], n[33], n[32])
```

结构与 SM4 完全一致（含 32 轮、反序输出），区别只有两点：S 盒被换过、密钥调度被写死成
32 个常量（`h.zk`，由 `FK`/`CK` 现场算出后固化）。所以“破解”这一步不需要密钥，
只要把两张表抄下来。CBC 的链值就是 `iv`（`__g.x` 的第二个参数）。

### 编码（`codec.py`）

`iv || ct` 共 48 字节 → 恰好 64 个字符，但不是标准 base64：

1. 字节**倒序**遍历，每个字节**从低位到高位**吐比特；
2. 6 个比特一组（先吐出的比特当高位）；
3. `out[p] = ALPHABET[(group ^ MASK[p % 16])]`。

字母表里 `=`、`+`、`/` 都是普通字符，所以签名中间出现 `=` 是正常的，不是 padding。
（用单比特探针逐位比对得出，300 组样本拟合 + 50 组留出 0 失败。）

## 校验情况（都是真实运行结果）

离线部分：

* `tests/test_signature.py` 10 项全绿：4 组 32 字符向量 + 1 组短载荷、`__g.x` 原始块向量
  （`x(0^16, 0^16) = a8dfd4b11fd37a1b753f554aca5b6cb7`）、CBC 往返、编码往返、签名自检。
* `tests/test_client.py` 27 项全绿：cookie 解析（header/文件/JSON）、0600 落盘与重载、
  `Set-Cookie` 轮换、失效 cookie → `SessionExpired`、`--session` 默认路径、
  过期 `__zse_ck` 丢弃重试、v3 moments 分页（page_num/offset）、`need_force_login`、
  URL 改写、续爬断点、`since` 边界、增量追加不重复、v4 分页与回答合并；
  并且**每次发出去的请求都用它自己的 URL 重新验签**，保证“签的串”和“发的串”一致。
* 300 组浏览器采集的 `(iv, ct, out)` 拟合编码器，50 组留出全部复现；明文/填充规则在
  长度 1/13/14/15/16/20/30/31/32/40/46 上逐一核对。

线上部分（2026-11-27，用真实 cookie 实测）：

| 检查 | 结果 |
| --- | --- |
| `login --cookie` + `/api/v4/me` | 通过，返回昵称与 `url_token`，session 落盘 0600 |
| `activities gong-ge-cheng-52 --limit 50` | 通过，50 条真实动态 |
| 再跑一次（续爬） | 通过，追加 49 条，99 行 0 重复 |
| `/api/v3/moments/<token>/activities` | 通过，7 条/页，`paging.next` 正常 |
| `/api/v4/members/<token>/activities` | 200 但 `data` 恒为空（已弃用） |
| `/api/v4/members/<token>/answers` | 通过（带签名 10003，改裸发 200，`totals=100`） |
| `/api/v4/members/<token>/articles` | 通过（同上，`totals=67`） |
| `/api/v4/v2/pins/<token>/moments` | 通过（同上） |
| `content --kinds answers,articles,pins --limit 10` | 通过，30 行、三类各 10 条、0 重复 |
| `questions` / `zvideos` / `collections` / `followees` | 通过（各 4 / 1 / 5 / 10 条） |
| `column-contributions`（verycool） | 通过，5 条专栏，`column` 已铺平 |
| `content --outdir result --kinds all --limit 10` | 通过，8 个文件共 50 行 |
| `--kinds followees`（无 limit） | 通过，10 条 + 提示；`--limit infinite` 对另一账号取满 82 条 |
| `--kinds all --since 2026-11-01` | 通过，pins 37 条全部 ≥ 该日期，其余为空，followees 仍 10 条 |
| `activities --limit 7` 的 `content` | 通过，7 行正文非空（最长 1509 字），`content_html`/`images` 齐全 |
| `content --kinds answers --full` | 通过，长回答 11790 → 11935 字符（列表接口确实截断） |
| 大文件文章（10 万字符）导出 | 通过，无乱码；`Accept-Encoding` 固定为 `gzip, deflate` |
| `--no-content` | 通过：3 篇文章 705 KB → 1.7 KB，10 条动态 34 KB → 7 KB，`include` 不再请求 content |
| 带过期 `__zse_ck` | 403 + `zh-zse-ck` 人机校验页；丢弃该 cookie 后放行 |

签名层本身仍然只能声明为“与官方 JS 逐字节对齐”：带上真实 cookie 后服务端接受请求，
但这不等于服务端对每个 `x-zse-96` 都做了可观测的校验（早期用假票据测试时，
正确签名/垃圾签名/无签名的错误完全一致）。

## 已知边界

* **只保证 md5 hex 这条路径**（32 字符 → 18+14 字节 → 48 字节载荷 → 64 字符签名）。
  这也是接口唯一用到的形态。
* 动态接口有深度上限：`/api/v3/moments/<token>/activities` 翻到很靠后时可能被截断，
  或要求更高的登录态；`content` 命令（回答/文章/想法）可用于补齐更久的历史。
* `answers` / `articles` / `pins` 三条 v4 路由不接受 `x-zse-93`（回 `10003`），
  客户端已改为自动裸发；若知乎以后改成“必须签名”，这条回退链会先把 10003 暴露出来。
* 原始 VM 的明文截断规则对**非十六进制**字符串另有行为（例如含 `_`、`+` 的串会被
  截掉不同长度），本实现不复刻这条边缘路径。
* 2026 年的知乎前端已叠加 `x-zst-81` / `__zse_ck` 等更晚的令牌：本项目实现的是文章
  描述的 **2.0 版 `x-zse-96`**，`__zse_ck` 只做了“过期就丢弃重试”的处理，
  没有复刻其 JS 生成算法。
* 抓取请自控频率（默认 0.35s/页 + 抖动），仅用于协议分析学习。

细节过程（怎么定位、怎么补环境、500 ms 反调试是怎么把人坑死的）见
[`docs/reverse-engineering.md`](docs/reverse-engineering.md)。
