# 还原过程笔记（x-zse-96 2.0）

目标不是“让 JS 跑起来”，而是把 JS 的行为变成 Python 里的表。下面记录每一步是怎么
落地的、哪些坑值钱，以便知乎换表以后能照着重做一遍。

## 1. 把文章里的模块跑起来（只作为“标准答案”）

文章第 4 节给了完整模块，但直接粘进页面会 `exports is not defined`。做法：

```js
(function () {
  var __OT = Object.prototype.toString;
  Object.prototype.toString = function () {
    if (this && this.constructor && this.constructor.name === 'Document') return '[object HTMLDocument]';
    if (this && this.constructor && this.constructor.name === 'CanvasRenderingContext2D')
      return '[object CanvasRenderingContext2D]';
    return __OT.call(this, arguments);
  };
  var __FT = Function.prototype.toString;
  Function.prototype.toString = function () {
    if (this.name === 'Window') return 'function Window() { [native code] }';
    return __FT.call(this, arguments);
  };
  window._resourceLoader = undefined;
  window._sessionHistory = undefined;

  var md5 = (function () { /* 文章里的 md5 模块，return md5 */ })();
  /* 文章里的 __g / l / D 模块（去掉 require('jsdom') 与 jsdom 变量声明） */
  window.__zse = { D: D, md5: md5 };
})()
```

在**真实 Chrome** 里跑（而不是 jsdom），`document.toString()`、`location`、
`canvas.getContext('2d')` 这些检测天然为真，省掉一大串补环境。文章里那套
`Proxy` + `hook toString` 的排查法可以直接跳过。

### 致命的 500 ms 反调试

VM 里有 `this.T -= 500 < S - this.a ? 24 : 8`（`this.a` 是初始化时的 `Date.now()`）。
意思是：**从模块初始化到真正调用超过 500 ms，就走被投毒的分支**，返回值会变成一个
数字（内部 PC 值，比如 55、58），而不是签名字符串。

所以“注入脚本”和“调用 `D(s)`”**必须在同一次 `Runtime.evaluate` 里完成**：

```js
js(inject_source + ';JSON.stringify((function(){var D=window.__zse.D;return D("...");})())')
```

分两次调用（哪怕只隔几百毫秒）就会得到垃圾数字——这是最容易误判成“算法不对”的坑。

## 2. 从字节码里把常量挖出来

`(new l).O("ABt7...")` 里那串 base64 就是程序与数据：

```
raw = b64decode(blob)
w   = raw[0]<<16 | raw[1]<<8 | raw[2]          # 操作码数量区长度
G   = [raw[k]<<16 | raw[k+1]<<8 | raw[k+2] for k in 3..3+w step 3]   # 2345 个操作码
V   = w+3; while V < len(raw):                # 字符串表
    E = raw[V]<<8 | raw[V+1]; push(raw[V+2:V+2+E]); V += E + 2
```

每条字符串按 VM 的规则解出来（`U=66; ch ^ 24 ^ U; U = 24^ch^U`，链式），得到 143 条：

* `0..10`：`Array`/`window`/`__ZH__`/`zse`/`zk`/`zb`/`zm`/`__g`/`_encrypt` —— 结构自述；
* `11..43`：`0xFFFFFFFF`、`0x00070E15…` —— **SM4 的 CK 常量**；`44..48` 是 `FK`
  （`0xA3B1BAC6 / 0x56AA3350 / 0x677D9197 / 0xB27022DC`），一眼就能认出这是 SM4 族；
* `59..127`：`document` / `headless` / `webdriver` / `$cdc_asdjflasutopfhvcZLmcfl_` /
  `puppeteer` / `phantomjs` / `_Selenium_IDE_Recorder` … —— 环境检测词表；
* `128..134`：`Date`/`now`/`Math`/`random`/`floor` —— 时间与 IV；
* `136..140`：五段随机字母，拼起来正好 64 字符 —— **输出字母表**。

## 3. 加密部分

模块里 `__g` 只有两个方法：

```js
__g.r: 32 轮，n[i+4] = n[i] ^ G(n[i+1]^n[i+2]^n[i+3] ^ zk[i])，输出 n[35..32]
__g.x: 每 16 字节: a = block ^ t; t = r(a); out += t          // t 就是 IV 的 CBC 链值
```

`zk`（32 个轮密钥）与 `zb`（S 盒）在 VM 初始化时算好后挂在 `window.__ZH__.zse` 上，
直接 `JSON.stringify(Array.from(zse.zk))` 抄下来即可（本仓库已固化进 `tables.py`）。
用一组 `(明文, iv, 密文)` 对齐验证：`__g.x(0^16, 0^16) = a8dfd4b11fd37a1b753f554aca5b6cb7`。

CSV 式的结论：**这就是 SM4 换 S 盒 + 固定轮密钥**，Python 里 40 行就能写完。

## 4. 明文规则（有个 14 字符的怪癖）

抓 `__g.x` 的第一个参数（真正的明文数组）就能看到：VM 只加密 `md5(s)[14:]`，
然后按 PKCS#7 补到 16 字节整数倍（补值 = 字节数，整除补整块 16）：

| 输入长度 | 实际明文 |
| --- | --- |
| 32（正常 md5） | 后 18 字符 + `0x0e`×14 = 32 字节 |
| 15 | 后 1 字符 + `0x0f`×15 = 16 字节 |
| 46 | 后 32 字符 + `0x10`×16 = 48 字节 |

长度 1..13 时明文长度为 0；14 时是一整块 `0x10`。非十六进制输入另有截断行为，
与本项目无关（接口只喂 md5 hex）。

## 5. 编码：黑盒探针而不是硬猜

输出 64 字符 / 输入 48 字节，第一反应是“自定义字母表的 base64”，但直接做字符替换会
矛盾（同一个 base64 字符映射到不同输出字符）。于是改用**强制密文**的做法：

```js
__g.x = function (d, k) {          // 注入后把返回值改成我们指定的字节
  return window.__force.slice(0, d.length);
};
```

* 固定 `Math.random`（`Math.random = () => 0.5`）→ IV 稳定 → 差分对比干净；
* 逐字节置 `0xFF`：发现**每个字节只影响相邻两个字符**，且 3 字节一组对应 4 字符；
* 逐比特置 1：得到完整的“比特 → 字符”依赖表，看清了顺序是
  **字节倒序 + 每字节 LSB 优先 + 6 bit 一组**；
* 再扫一遍 6-bit 值的 64 种取值，直接读出每个位置上的 `ALPHABET` 与 XOR 掩码
  （掩码以 16 为周期重复）。

最后用 300 组随机 `(iv, ct)` 拟合、50 组留出验证：0 失败。`codec.py` 里那两行常量的
来历就是这些探针。

## 6. 验收清单

1. `tests/test_signature.py` 全绿（含 5 组浏览器向量）；
2. `verify_signature()` 能把任意签名反解出 `md5(s)[14:]`；
3. `python -m zhihu_zse96 sign ...` 生成的串长度为 `4 + 64`，每次不同（IV 随机）；
4. 有可用会话的机器上，`python -m zhihu_zse96 search 关键词` 返回 JSON 即代表服务端认可。

第 4 条在本机无法完成：出口 IP 被 `40353 need_login` 网关拦住，带正确签名/垃圾签名/
不带签名得到的是同一个错误，据此无法判定签名对错。换网络后按上面第 4 条复验即可。
