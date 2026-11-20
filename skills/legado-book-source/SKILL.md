# Skill：漫画/小说书源生成

## 一、核心工作流

### 第 1 步：手动搜索，确认 URL 参数

在浏览器里手动搜一次，看地址栏的参数名（`q` / `keyword` / `key` / `searchString`…
**每个站不一样，以地址栏为准**）。`__searchtoken__` 之类的 token 参数通常可以省略，
先试省略版。

### 第 2 步：抓搜索页 DOM，确认列表选择器

按 F12 → Elements，找到包裹每部漫画的容器：

- 容器类名 → `bookList`，格式 `class.你的类名`
- 书名 → `name`
- 详情页链接 → `bookUrl`
- 封面 → `coverUrl`（注意 `src` 还是 `data-original`）
- 作者/简介 → `author` / `intro`

> 若 `div.row` 等列表容器为空，说明是 AJAX 动态填充，去 Network 面板找 JSON 接口。

### 第 3 步：抓详情页 DOM，确认信息选择器

进入任意漫画详情页，确认：

- 书名、封面、作者、简介、最新章节的选择器
- 作者若带"作者："前缀，用 `##作者：##` 正则去掉

### 第 4 步：抓目录页 DOM，确认章节列表

- 章节列表容器 → `chapterList`，格式 `class.你的类名@tag.a`
- 章节名 → `chapterName`
- 章节链接 → `chapterUrl`

> 若 `chapterList` 匹配到排序按钮等无关链接，向上找更精确的父容器。

### 第 5 步：判断章节页的图片在哪

先看源码里有没有真地址：`<img src>` 直接抓；`data-original` / `data-src` 抓那个属性；
`blob:` 或容器是空的 → **地址在 JS 对象里**（见 §四 场景 1）；图片能开但 App 不显示 → 加 `Referer`。

### 第 6 步：处理图片防盗链

图片手动能打开但 App 里不显示 → 加 `Referer`：

```js
'<img src="' + url + ',{\"headers\":{\"Referer\":\"https://站点域名/\"}}">'
```

→ 走一遍这六步就能写出一个能用的源：**容器与字段要成对确认**（`bookList` 写宽了，
`bookUrl` 会先命中导航栏第一条）；形状照 §二 的模板套，卡住先查 §三。

## 二、书源模板

### 静态站（图片直接在 DOM 里）

```json
{
  "bookSourceName": "站点名",
  "bookSourceUrl": "https://站点域名",
  "bookSourceType": 2,
  "searchUrl": "/search?q={{key}}",
  "ruleSearch": {
    "bookList": "class.列表容器",
    "name": "tag.h3@tag.a@text",
    "bookUrl": "tag.h3@tag.a@href",
    "coverUrl": "tag.img@data-original",
    "author": "class.作者类@text##作者：##",
    "intro": "class.简介类@text"
  },
  "ruleBookInfo": {
    "name": "tag.h1@text",
    "coverUrl": "class.封面类@tag.img@data-original",
    "author": "class.作者类@text##作者：##",
    "intro": "class.简介类@text",
    "lastChapter": "class.最新章节@tag.a@text"
  },
  "ruleToc": {
    "chapterList": "class.章节容器@tag.a",
    "chapterName": "tag.a@text",
    "chapterUrl": "tag.a@href"
  },
  "ruleContent": {
    "content": "class.图片容器@tag.img@src",
    "imageStyle": "FULL"
  }
}
```

### 动态站（图片 JS 渲染）

```json
{
  "ruleToc": {
    "chapterList": "class.章节容器@tag.a",
    "chapterName": "tag.a@text",
    "chapterUrl": "tag.a@href##$##,{\"webView\":true}"
  },
  "ruleContent": {
    "content": "@js:result.split('\\n').filter(function(x){return x;}).map(function(x){return '<img src=\"'+x+',{\\\"headers\\\":{\\\"Referer\\\":\\\"https://站点域名/\\\"}}\">';}).join('')",
    "webJs": "var imgs = document.querySelectorAll('图片容器 img'); var urls = []; for (var i = 0; i < imgs.length; i++) { var u = imgs[i].src || imgs[i].getAttribute('data-original') || ''; if (u && u.indexOf('http') === 0) urls.push(u); } result = urls.join('\\n');",
    "imageStyle": "FULL"
  }
}
```

### 接口站（AJAX 返回 JSON）

```json
{
  "searchUrl": "/api/search?key={{key}}",
  "ruleSearch": {
    "bookList": "$.data.list[*]",
    "name": "$.name",
    "bookUrl": "$.url",
    "coverUrl": "$.cover",
    "author": "$.author",
    "intro": "$.intro"
  }
}
```

> 接口地址从 F12 → Network 面板找返回 JSON 的请求。
### 带请求头 / POST 的搜索

```json
{
  "header": "{\"User-Agent\":\"Mozilla/5.0 (Linux; Android 10)\",\"Referer\":\"https://站点域名/\"}",
  "searchUrl": "/search,{\"method\":\"POST\",\"body\":\"key={{key}}&page={{page}}\"}"
}
```

### 带分页的搜索与目录

```json
{
  "searchUrl": "/search?q={{key}}&page={{page}}",
  "ruleSearch": {
    "bookList": "class.列表容器",
    "lastPage": "class.分页@tag.a.-1@text##.*?(\\d+)##$1"
  },
  "ruleToc": {
    "chapterList": "class.章节容器@tag.a",
    "nextTocUrl": "class.下一页@tag.a@href"
  },
  "ruleContent": {
    "nextContentUrl": "class.下一页@tag.a@href"
  }
}
```

**首页没有页码参数的站**（带 `page=1` 会 404 或重复返回第一页）有两种写法：

```json
"searchUrl": "/search?q={{key}}<,{{page}}>"
```

或算页式：`{{page - 1 == 0 ? "" : page}}`。`<,{{page}}>` 的语义是「从第二页起，
参数前带逗号」——优先用它，比在 js 里算页码直白。

### 发现 / 分类页

```json
{
  "exploreUrl": "[{\"title\":\"国产\",\"url\":\"/category/list/1?page={{page}}\"},{\"title\":\"日本\",\"url\":\"/category/list/2?page={{page}}\"}]",
  "ruleExplore": {
    "bookList": "class.列表容器@tag.li",
    "name": "tag.a@title",
    "bookUrl": "tag.a@href",
    "coverUrl": "tag.img@data-original"
  }
}
```

→ 模板按「数据在哪」分：DOM / JS 对象 / 接口。套完形状，用 §三 的坑表按症状对一遍。

## 三、高频坑速查

| 现象 | 原因 | 解决 |
| :--- | :--- | :--- |
| 搜索无结果 | 参数名写错 | 手动搜一次看 URL |
| 列表为空 | 选择器不对 | F12 确认容器类名 |
| 列表为空但浏览器可见 | AJAX 动态填充 | 找 JSON 接口或加 `webView` |
| 章节页只有占位符 | JS 动态渲染 | `chapterUrl` 加 `webView` |
| `src` 是 `blob:` | 临时地址 | 从 `params` 取真实地址 |
| 图片能开 App 不显示 | 防盗链 | 加 `Referer` 头 |
| 内容为空但 webJs 执行了 | 返回值格式不对 | `webJs` 返回换行分隔地址，`content` 用 `@js` 转 `<img>` |
| JS 执行超时 | 轮询 DOM 或页面脚本阻塞 | **没有 `sleep` 可等**：直接读数据源头，或用 `java.webView` 自己在 `js` 里控制时机 |
| `webJs` 报语法错误 | 用了旧版 Rhino 不支持的语法（`...` / `async`） | 换 `for` 循环 + `var`：任何版本都对（见 §六） |
| 源里用的是 `###` 结尾的正则 | OnlyOne 形态（只取第一处替换），与 `##`（循环替换）语义不同 | 别混写；工具判不出 `###`，这条源要用 App 实测 |
| 源的规则以 `:` 开头（AllInOne）或 `//`、`@css:`、`@XPath:` 开头 | 换了一族规则语言 | 本工具的候选/命中/自动填充只对 Default 简写成立，这类源**交给引擎验收**，工具不判（见 §五） |

→ 按现象索引；调试时「key 的形态决定走哪条链路」是 App 自己的分派规则（`Debug.kt` 的 when，落点见 `core/app_debug.py`）——工具里的「调试目标」只是前缀构造器，改不了它。

## 四、加密与特殊场景

### 场景 1：`params` 加密（页面 JS 解密，最常见的一类）

页面源码里有 `var params = '加密串'`，页面自己的 JS 解密后 `params` 变成 object。
**三件必知的事**：

1. **`params` 是全局变量**，页面自己是 `params = this.decrypt(params)`（无 `var`）——
   所以 `webJs` 里直接读它，**不必自己实现 AES**。先判类型：解密前它是字符串，
   `typeof params === 'object'` 才是解好的；没解好时返回空串即可，App 会自己重试。
2. **`webJs` 要生效，`chapterUrl` 必须挂 `webView`**。`webView` 是 **URL 规则的选项**
   （`ContentRule` 里没有这个字段，写进去会被静默丢掉），写法是给章节地址追加选项：

   ```json
   "chapterUrl": "tag.a@href##$##,{\"webView\":true}"
   ```

   `##$##` 是「在串尾追加」；工具在请求前会自动剥掉这段。别在 `chapterUrl` 里手写整串。
3. **`xhr_mode: true` 时 DOM 里没有图片地址**（XHR 拉图再挂 `blob:`）：不要「渲染后读
   `img.src`」，只能读解密后的 `params` 里的图片数组。**字段名是站点特有的**
   （实测 cuimh 是 `params.images`，口袋漫画是 `params.chapter_images`）——运行时
   `Object.keys(params)` 枚举，挑「值是字符串数组、首项像 URL」的那个，别抄某个站的字段名。

`content` 用 `@js:` 把地址行转成 `<img>`，**要滤掉不像地址的行**——webJs 万一没跑起来，
整页 HTML 会被逐行包成 `<img>`，「静默产出垃圾」比返回空更难查：

```json
"ruleContent": {
  "webJs": "result = (function(){var p=params;if(!p||typeof p!=='object'){return ''}var ks=Object.keys(p);for(var i=0;i<ks.length;i++){var v=p[ks[i]];if(Object.prototype.toString.call(v)!=='[object Array]'||!v.length){continue}if(!/^(https?:)?\\/\\//.test(String(v[0]))){continue}var o=[];for(var j=0;j<v.length;j++){var s=String(v[j]);if(s.indexOf('//')!==0&&p.host){s='http://'+p.host+'/'+s.replace(/^\\/+/,'')}o.push(s)}return o.join(String.fromCharCode(10))}return '';})();",
  "content": "@js:var a = String(result).split(String.fromCharCode(10)), o = [];for (var i = 0; i < a.length; i++) {var s = a[i].trim();if (s && !/[\\s<>]/.test(s)) o.push('<img src=\"' + s + '\">');}result = o.join(String.fromCharCode(10));",
  "imageStyle": "FULL"
}
```

> JS 里**尽量不写反斜杠转义**：换行用 `String.fromCharCode(10)`，这样 JSON 只过一层转义，
> 不会在「JSON → JS 字符串 → 正则」中被吃掉。

站点个案（口袋漫画的图片签名会过期、目录选错会重复 30 章）2026-09-20 修过一轮，细节看 git log。

→ 这两种已见形态（base64 列表 / `params` 对象）生成链会**确定性生成**
（`core/repair/content_shapes.py`），不再让模型写解码管线；模型只兜认不出的形态。

### 场景 2：漫画正文的写法谱系（`bookSourceType: 2`）

按「数据在哪」分五种，**先分型再写规则**：

| 形态 | 正文数据 | 写法要点 |
| :--- | :--- | :--- |
| A 静态图 | DOM 里的 `img` | `content: "#cp_img@html"` + `imageStyle: FULL` |
| B 静态+脏数据 | DOM 有，但重复/带版本号 | 选择器 + `@js:` 去重（`Array.from(new Set(...))`）、协议修正 |
| C 接口图 | JSON 里的地址数组 | `$.data[*].url` + `<js>` 包 `<img>`；地址有命名规律时可**批量拼**（见下） |
| D 加密地址 | 页面变量里的编码串 | 先解码（base64 / AES / 混淆）再包 `<img>`；密钥常在同页 |
| E 逐图加密 | 图片**字节**本身被打乱 | `ruleContent.imageDecode`：`result` 是图片 ByteArray，返回解密后的 bytes；**不要在 `content` 里解** |

`imageStyle` 是**显示属性**（`FULL` = 最大宽度）。图片书（`book.isImage`）没写时上游会**按 `FULL` 兜底**（见 `上游:model/ReadBook.kt` 取样式那段），所以它不是图片源的必填项，也不会让空正文变成有内容——**别把它当排错第一招**。

C 的批量拼法（地址有规律时比逐条解析稳）：

```js
var host = 'https://mhpic.example.com/comic/';
var original = result.match(/dr_original:"([^"]+)"/)[1];
var end = parseInt(result.match(/end_var:(\d+)/)[1]);
var html = '';
for (var i = 1; i <= end; i++) html += '<img src="' + host + original + i + '.jpg">\n';
html;
```

**图片请求头拼在地址上**，不是 `header` 字段：`<img src="url,{"headers":{"Referer":"..."}}">`，`Referer` 取 `baseUrl` 最省事。

→ 漫画正文先分型：A/B 是选择器问题、C 是接口问题、D/E 是解密问题；**解密只在「地址或字节确实被加密」时做**，否则是白花钱。

### 场景 3：`@webjs:` 内联触发（URL 不方便挂选项时）

`ruleContent.webJs` **必须**配合 URL 选项 `,{"webView":true}` 才执行（上游只在 WebView 分支里取它，否则静默忽略）。不想改 URL 时，把同一段脚本**内联进规则串**：

```
content: "选择器@webjs:你的脚本"
```

判据（`上游:model/analyzeRule/AnalyzeRule.kt` 的 `WebJS_PATTERN = @webjs:([\w\W]{5,})`，脚本至少 5 字符）：这一段的脚本会**直接起 `BackstageWebView` 执行，不依赖 URL 选项**；`result` 是这段拿到的值，`baseUrl` 是当前地址。写 `@@webjs:` 也能命中（正则从第二个 `@` 起匹配），但正写是单 `@`。

→ 两条路的差别不止「要不要改 URL」：`webJs` 字段在 WebView 里**导航到真实 URL**（GET），脚本看到的是渲染后的页面；`@webjs:` 用 `loadDataWithBaseURL` **加载已经抓到的那份 HTML**（不重新导航），脚本看到的是这份 HTML 渲染后的结果，另有 `result`（当前值的字符串）。返回空或 `null` 时两条路都会**每秒重跑**直到非空或超时，所以「没解好就返回空」是合法写法。

### 其余场景速查

| 现象 | 做法 |
| :--- | :--- |
| 地址是相对路径 `/static/...` | 在 `@js:` 里拼域名：`'https://站点域名' + x` |
| `data-original` 懒加载 | 规则写 `tag.img@data-original` |
| 协议相对 `//img.xxx.com/...` | `if (x.indexOf('//') === 0) x = 'https:' + x;` |
| 多域名 CDN | `params.images_domain \|\| (params.images_hosts && params.images_hosts[0]) \|\| params.cdnurl` |
| 地址是 base64 | `java.base64Decode(x)` 还原（**Rhino 里没有 `atob`**，那是浏览器 API） |
| 需要登录 | `header` 带 Cookie，或用源的登录配置 |
| **Cloudflare 挑战** | 默认路径无解；可用 `loginCheckJs` + `java.startBrowserAwait` 让用户在手机上手动过盾（每次请求后都会执行该 JS，`result` 是响应对象，**末尾必须返回它**） |
| 图片**字节**被加密（打乱顺序/异或） | 用 `ruleContent.imageDecode` 处理 bytes，别在 `content` 里解 |
| 搜索列表 DOM 为空（AJAX） | F12 → Network 找返回 JSON 的请求 → `searchUrl` 换成接口地址 + JSONPath（同 §二 接口站模板） |
| `C_DATA` 深度混淆（如 COLAMANGA） | 密钥混淆在站点 JS 里，**没破解就别硬做**：先用 `java.webView` 让页面自己解密，拿不到就换站 |

→ 判据只有一条：**数据在哪就读哪**——DOM 里有就读 DOM，在 JS 对象里就 `webJs` 读对象，
在接口里就走 JSONPath；**别自己实现站点的加密**（密钥会轮换、混淆会变）。

## 五、规则语法边界（本工具能判什么）

**权威是上游两份源码**：`上游:model/analyzeRule/AnalyzeRule.kt`（规则语言与解析）、
`上游:model/analyzeRule/AnalyzeUrl.kt`（URL 选项）。人读的完整教程：
[书源规则：从入门到入土](https://mgz0227.github.io/The-tutorial-of-Legado/Rule/source.html)。
本节只收**与工具判定相关**的子集——工具（候选 / 命中回填 / 一键填充）只对
**Default 简写**成立；其它族的源一律「交给引擎验收、工具不判」，这不是缺陷是边界。

### 四族规则语言

| 前缀 | 语言 | 本工具 |
| :--- | :--- | :--- |
| （无前缀） | Default 简写（jsoup） | **产与判都支持**（candidates / matched / autofill） |
| `@css:` | CSS 选择器 | 不判——引擎验收 |
| `@XPath:` 或 `//` | XPath | 不判——引擎验收 |
| `@json:` 或 `$.` | JSONPath | 模板支持（§二 接口站），候选不产 |

### Default 简写全表（写与读都要认得）

- `@` 分段，每段三截：**类型.名称.位置**——`class.odd.0`（第 0 个）、`tag.a.-1`（倒数
  第一个）；不加位置取全部；`!` 排除指定位置（`tag.a!0`）。
- 列表倒序：整个规则最前面加 `-`（倒序目录站用）。
- 数组写法：`[0,2,4]` 取多个、`[!0]` 排除、`[start:end:step]` 区间（都支持负数）；
  索引可直接作段首（`head@[1]@text` 等价 `children[1]`）。
- **连接符**（同族规则间）：`&&` 合并全部、`||` 取第一个命中（**备用选择器最常见写法**）、
  `%%` 轮流逐条取。js 与正则不参与连接。
- **正则三形态**：`##正则##替换`（净化，循环替换，跟在规则后）；
  `##正则##替换###`（OnlyOne，只取第一处，独立使用）；
  `:正则` 开头（AllInOne，列表整页正则，只能用于搜索/发现/目录列表）。
- 取值末段：`text` / `textNodes` / `ownText` / `html` / `all` / 属性名（`href`、`src`…）。

### 变量系统（复杂源靠它跨段传值）

- 非 js 规则里：`@put:{bid:"选择器"}` 存、`@get:{bid}` 取。
- js 里：`java.put("bid", v)` 存、`java.get("bid")` 取（js 里用不了 `@get:`）。
- `{{}}`：搜索/发现 URL 里**只能用 js**（`{{java.base64Encode(key)}}`）；其余位置的
  `{{}}` 默认 js，用其它规则要带前缀（`{{@@class.x@text}}`、`{{$.data.x}}`）。
- `{}`（单花括号）：阅读 2.0 遗留，只认 JSONPath——别在新源里用。

### URL 选项全字段（`url,{...}` 里的 `{...}`）

`method` / `charset` / `headers` / `body`（POST）/ `webView` / `type` / `js`
（请求前执行，可改 `java.url`、`java.headerMap`）/ `retry`（重试次数）。
**请求头里可写代理**：`{"proxy":"socks5://127.0.0.1:1080@用户名@密码"}`（http 同形）——
这个键不是请求头，会被上游单独解析。完整定义 `上游:model/analyzeRule/AnalyzeUrl.kt`。

→ **写新源只用 Default 简写 + `{{key}}`/`{{page}}` + 本节的 URL 选项**——工具能判，
链路全程有材料；读别人的源遇到其它族，别改写成简写再验（改写可能引入新错），
直接交引擎。

## 六、Legado JS 引擎兼容性

JS 跑在 **Rhino** 上，能用的语法**随 App 版本变**：版本由上游 `RhinoScriptEngine` 显式设 `Context.VERSION_ES6`（`上游:modules/rhino/src/main/java/com/script/rhino/RhinoScriptEngine.kt`），不同构建可能不同。所以：**别按某个版本的语法表写，让引擎判。**

```json
"webJs": "var imgs = document.querySelectorAll('容器 img'); var urls = []; for (var i = 0; i < imgs.length; i++) { var u = imgs[i].src || imgs[i].getAttribute('data-original') || ''; if (u && u.indexOf('http') === 0) urls.push(u); } result = urls.join('\\n');"
```

→ 两条与版本无关的硬约束：**`fetch` / `TextDecoder` 不是 Rhino 的宿主 API**（要发请求用
`java.ajax` / `java.get`，见 §七）；**`async`/`await` 与展开 `...` 在旧版 Rhino 上会直接报错**，
而 `for` 循环 + `var` 任何版本都对。规则写完先在本机引擎上验一次——语法通不通由它说，
不靠这张表猜。

## 七、调试与常用 API

### 看解密后的字段名

`result = JSON.stringify(Object.keys(params));`（在 `webJs` 里跑，看 `params` 到底有哪些键）

### 常用 API 与 js 变量

要记的只有这几个：`java.ajax(url[, timeout])`（第二参数是**超时毫秒**，不是请求头）、
`java.get(url, headers[, timeout])` / `java.post(url, body, headers)`（`headers` 是**必填**的
Map）、`java.connect(url, header)`、`java.log` / `java.toast`、`baseUrl`、`result`
（`webJs` 的返回值）。**完整清单以 `上游:help/JsExtensions.kt` 为准**，别在这里维护第二份。

编码/加密类也在 `java` 上（`JsExtensions` 继承 `JsEncodeUtils`）：`java.base64Decode` /
`java.base64Encode` / `java.createSymmetricCrypto(transformation, key, iv)` /
`java.queryTTF` / `java.replaceFont`。**只写确认存在的函数**——编造 `java.getPageUrl()`
这类会让整段抛 `ScriptException`（实测 2026-10-30）。

js 里可用的**变量**（教程列的常用集）：`book`（书籍类）、`chapter`（当前章节类）、
`cookie`（CookieStore）、`cache`（CacheManager）、`title`（当前标题）、`src`（页面源码）——
方法签名看上游对应类，不在这里抄第二份。跨段传值用 `java.put` / `java.get`（见 §五）。

### 独立浏览器环境（`webView`）

**Legado 没有 `legado.browser.run`，也没有 `sleep`**。要拿渲染后的 DOM，用挂在 `java` 上的
两个：`java.webView(html, url, js)`（在 WebView 里跑 `js` 并返回字符串；`html` 与 `url` 至少
给一个）、`java.startBrowserAwait(url, title)`（开系统浏览器、等用户过验证码）。
`webView` 的真身是**URL 规则的选项**——写进 `ruleContent` 或写成 `legado.browser.*`
都会被静默丢掉。

### 图片处理进阶

- **多属性懒加载**按优先级取：`data-original` → `data-src` → `data-lazy-src` → `src`
- **`srcset`**：取第一段 —— `srcset.split(',')[0].trim().split(' ')[0]`
- **要滚动才加载**：`window.scrollTo(0, document.body.scrollHeight)` 之后再取

### 拿不到内容时的排查顺序

1. **换 UA**（`header` 里写 `User-Agent`）——最便宜，不改链路；
2. **加 `,{"webView":true}`**——SPA / JS 渲染 / 请求回来是空 HTML（在 `chapterUrl` 这类规则里
   要用 §四 场景 1 的 `##$##` 追加写法，别手写整串）；
3. **`loginCheckJs`**——验证盾；每次请求后都会执行，需要用户在手机上操作；
4. 仍不行再看重定向（`java.connect(url).raw().request().url()`）、字体反爬
   （`java.queryTTF` + `java.replaceFont`）、图片解密（`imageDecode`）。

→ 顺序按**改动成本**排，不按可能性：换 UA 不动链路，`webView` 会变慢，`loginCheckJs` 要用户在场。

→ 要用哪个 `java.*` 先查 `上游:help/JsExtensions.kt`；**没有 `sleep`、没有 `browser`** 这两条
最容易写错（写了不报错、只是拿不到东西）。

## 八、书源元数据与配置

| 字段 | 说明 |
| :--- | :--- |
| `bookSourceType` | 0=文本，1=音频，2=漫画，3=文件（枚举在 `core/models.py`） |
| `bookSourceGroup` | 分组名，**多个用逗号（或分号）分隔**——上游就按 `[,;，；]` 切
（`AppPattern.splitGroupRegex`）。`&&` 是 **`exploreUrl` 多项之间**的分隔，不是分组分隔符 |
| `enabledExplore` | 是否启用发现。**不要手写**：有 `exploreUrl` / `ruleExplore` 才算数，
由配置推导，缺这个键时导入链路会自己对齐 |
| `bookUrlPattern` | 书籍详情页 URL 的正则——**加网址时识别用哪个源**，可选但建议写 |
| `header` | 全局请求头，JSON 字符串（代理写法见 §五 URL 选项） |
| `charset` | GBK 页面需指定，如 `gbk` |

详情组的两个非选择器字段：`canReName`（用规则取到的书名重命名书籍，默认关）、
`replaceRegex`（正文**全文替换**——净化 `##` 只作用于规则取值，整章级的清洗写这里）。

→ 元数据里**能推导的别手写**（`enabledExplore` 由配置推导，见 AGENTS #13）；写完的源先用
「本机引擎」调试一次——与设备无关的那部分结论它就能给。
