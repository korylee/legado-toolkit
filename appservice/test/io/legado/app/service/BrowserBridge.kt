package io.legado.app.service

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.File
import java.net.ServerSocket
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * 浏览器桥（S3-4）：把「页面渲染」这一步交给本机已装的 Edge / Chrome。
 *
 * **为什么这样接**：App 的 `BackstageWebView` 只替换**取数那一步**——加载页面、
 * 执行 JS、把渲染后的 DOM 当响应体返回。而 App 的解析层
 * （`BookList.analyzeBookList` / `BookChapterList` / `BookContent.analyzeContent`）
 * 都收 `body: String?`，所以**不需要 shadow WebView**：我们自己拿渲染后的 HTML，
 * 再喂给同一套解析器即可。同为「零入侵」，且少一层易碎的影子实现。
 *
 * 协议：CDP over WebSocket。流程最短的一条是
 * `PUT /json/new` 开页签 → 连它的 webSocketDebuggerUrl → `Page.enable` →
 * `Page.navigate` → 等 load → `Runtime.evaluate('document.documentElement.outerHTML')`。
 *
 * **专用 user-data-dir**：新版 Chromium 在默认 profile 上禁用远程调试（安全加固），
 * 必须给非默认目录；好处是那个 profile 里能放 cookie（对登录墙后的源有帮助）。
 */
object BrowserBridge {

    /** 浏览器二进制候选（本机实测 Edge 存在；Chrome 作兜底）。 */
    private val CANDIDATES = listOf(
        "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
        "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
        "C:/Program Files/Google/Chrome/Application/chrome.exe",
        "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    )

    //: **两个客户端，别混用**。WebSocket 不能有读超时（`readTimeout(0)` = 无限），
    //: 而 CDP 的 HTTP 端点（/json/version、/json/new）必须**有**超时——共用一个
    //: 客户端的实测后果：端点不响应时永久阻塞，而 `ValidateService.browser()` 正
    //: 持有锁 → **整批源一起卡死**（jstack 定位：BrowserBridge.httpGet → launch）。
    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .build()

    private val wsClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)   // WebSocket 不能有读超时
        .build()

    /**
     * 渲染结果。`body` 是**取到的正文**——默认是渲染后的
     * `document.documentElement.outerHTML`；给了 `js` 参数时则是**那个 JS 的求值结果**
     * （S5-A2 起）。**原字段名是 `html`，改名是因为它不该被当 HTML 读**：名字说 html、
     * 里面装的却是 JS 返回值时，调用方会照着 HTML 去解析它（本仓库被这类误导性命名
     * 坑过多次）。
     */
    data class Result(val ok: Boolean, val body: String = "", val reason: String = "",
                      /** 落地地址（重定向后）。取不到时回退请求地址。 */
                      val url: String = "",
                      /** 这一页**实际发过的接口请求**（XHR / Fetch，有上界）。见 [collectNetwork]。
                       *  **必须是普通 Map / List**：侧车编码器（`ServiceJson.element`）只递归
                       *  List / Map，`org.json.JSONArray` 会落到 `toString()` 那支——于是侧车里
                       *  存的是一个**字符串**，Python 侧的形状闸门只会说「形状不对」。 */
                      val network: List<Map<String, Any?>>? = null,
                      /** 流过来的 `Network.*` 事件条数（诊断：0 = 域没启用或事件没到）。 */
                      val networkEvents: Int = 0,
                      /** 请求按类型的计数（`XHR=0,Document=1,…`）：让「没抓到接口」自解释。 */
                      val networkTypes: String = "",
                      /** 请求被响应材料闸门过滤的原因计数（`status=1,mime=2,…`）。 */
                      val networkDrops: String = "",
                      /** 这一份 `body` 是**嗅探命中的地址**（`sourceRegex` / `overrideUrlRegex`），
                       *  不是页面——上游 `SnifferWebClient` 命中时就是把那个 URL 当响应体返回。 */
                      val sniffed: Boolean = false,
                      /** 嗅探时因上界被丢掉的请求条数（>0 = 可能有命中被漏，不许静默）。 */
                      val sniffDrops: Int = 0,
                      /** 页面**安静下来了吗**（DOM 静默窗口 + readyState + 资源计数不再变化）。
                       *  false = 在上界内还在变，交回的 `body` 可能是填充中的快照——调用方要
                       *  据此**如实说**，不要把它当成「这就是内容」。 */
                      val settled: Boolean = true,
                      /** 等待期采样了几次（诊断）。 */
                      val settleSamples: Int = 1,
                      /** 未安静时最后一次变化的类目（mutation / resource / loading /
                       *  state_error…）；安静时为 quiet。 */
                      val settleReason: String = "",
                      /** 采样时距最后一次变化过去了多久（毫秒）：超时诊断用。 */
                      val settleIdleMs: Long = 0L,
                      /** 运行时形状采集（L3）：`runtimeProbe = true` 时在渲染完的页面上
                       *  多 evaluate 一个只读表达式，采 `params` 的**形状**（类型/键名/计数），
                       *  不采值——图片地址与密钥一律不进侧车。null = 没采（非正文页）；
                       *  表达式失败 / params 未就绪时返回**带 `fails` 键的 map**——失败原因
                       *  随侧车走到用户眼前（AGENTS #4），Python 侧 `runtime_map` 放行该键。
                       *  必须是普通 Map：侧车编码器（`ServiceJson.element`）只递归 List / Map
                       *  （同 [network] 的注释）。 */
                      val runtimeShape: Map<String, Any?>? = null)

    fun findBrowser(): String? = CANDIDATES.firstOrNull { File(it).isFile }

    /** 上一次清理的结果（给侧车诊断用）。**"没清理" 与 "清理失败" 必须分得开**——
     *  前者说明代码路径没走到，后者说明命令没杀掉，两件事的下一步完全不同。 */
    @Volatile
    var lastCleanupNote: String = "not_called"

    private fun freePort(): Int = ServerSocket(0).use { it.localPort }

    /** 常驻的浏览器进程 + 调试端口。批量跑时复用，别每个源起一个。
     *  @param tempProfile 非 null 时（自愈路径的 `-run<时间戳>` 专属 profile），
     *      [close] 会把它删掉。固定 profile **永远传 null**——它攒的 cookie
     *      是给登录墙后的源用的，删了每次都是冷启动。 */
    class Session(val process: Process, val port: Int, val profileDir: File,
                  private val exhaust: Exhaust,
                  private val tempProfile: Boolean = false) {
        /** 浏览器自己的输出尾部（启动失败时贴进原因里，省得靠猜）。 */
        fun tail(): String = exhaust.tail()

        fun close() {
            // **先走协议级关闭**：Chromium 的浏览器端点上有 `Browser.close`，它会
            // 优雅退出——连 profile 锁一起清干净（A3 复用固定 profile 攒 cookie 的前提）。
            // 免 shell、免引号、免进程树语义。
            val graceful = closeBrowser(this)
            // 兜底：协议没关掉（浏览器卡死 / 端点在但不响应）才动刀子。
            // `destroy()` 不杀树（实测一次渲染 15 个进程只剩 10 个），所以借
            // taskkill /T /F——它是**普通 exe**，不经过 shell 引号那一层。
            if (!graceful) killTree(process)
            lastCleanupNote = if (graceful) "graceful" else "killtree_fallback"
            runCatching { exhaust.stopped = true }
            // 等进程真退出了才能删：Windows 上文件被占着删不动
            if (tempProfile) runCatching { profileDir.deleteRecursively() }
        }
    }

    /**
     * 用 CDP 的 `Browser.close` 优雅关掉这个浏览器会话。
     *
     * 返回是否**确认已退出**，判据是「调试端口不再应答」——`Browser.close` 通常不回
     * 响应就断开连接，所以**别等应答**，等端口消失才可靠。
     */
    private fun closeBrowser(session: Session): Boolean {
        val info = httpGet("http://127.0.0.1:${session.port}/json/version") ?: return false
        val wsUrl = runCatching { JSONObject(info).optString("webSocketDebuggerUrl") }
            .getOrNull()?.takeIf { it.isNotBlank() } ?: return false
        val inbox = LinkedBlockingQueue<String>()
        val ws: WebSocket = wsClient.newWebSocket(
            Request.Builder().url(wsUrl).build(),
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) { inbox.offer(text) }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    inbox.offer("""{"__error":"${t::class.simpleName}"}""")
                }
            })
        return try {
            ws.send(JSONObject().put("id", 1).put("method", "Browser.close").toString())
            val deadline = System.currentTimeMillis() + 8000
            var gone = false
            while (System.currentTimeMillis() < deadline && !gone) {
                gone = httpGet("http://127.0.0.1:${session.port}/json/version") == null
                if (!gone) Thread.sleep(200)
            }
            gone
        } catch (e: Throwable) {
            false
        } finally {
            runCatching { ws.close(1000, "closing") }
        }
    }

    /**
     * **必须把子进程的输出读掉**：`redirectErrorStream(true)` 只是把 stderr 并进
     * stdout，管道缓冲（几 KB）写满后**子进程会阻塞在写日志上**——表现是
     * 「进程活着，但调试端口一直不出来」，手工跑（重定向到 /dev/null）却一切正常。
     * 保留最后 40 行，失败时贴进原因里。
     */
    class Exhaust(private val stream: java.io.InputStream) {
        @Volatile var stopped = false
        private val lines = ArrayDeque<String>()

        fun start(): Exhaust {
            val th = Thread {
                runCatching {
                    stream.bufferedReader().useLines { seq ->
                        for (line in seq) {
                            if (stopped) break
                            synchronized(lines) {
                                lines.addLast(line.take(200))
                                while (lines.size > 40) lines.removeFirst()
                            }
                        }
                    }
                }
            }
            th.isDaemon = true
            th.start()
            return this
        }

        fun tail(): String = synchronized(lines) { lines.joinToString(" | ").take(600) }
    }

    /**
     * 启动浏览器（headless + 调试端口）。失败时第二个返回值说明缺什么。
     * @param tempProfile 自愈路径的专属 profile 才置 true——close 时删目录。
     */
    fun launch(profileDir: File, timeoutMs: Long = 20000,
               tempProfile: Boolean = false, proxy: String = ""): Pair<Session?, String> {
        val exe = findBrowser() ?: return null to "browser_unavailable: 没找到 Edge/Chrome"
        profileDir.mkdirs()
        val port = freePort()
        val cmd = listOf(
            exe,
            "--headless=new",
            "--remote-debugging-port=$port",
            "--user-data-dir=${profileDir.absolutePath}",
            "--no-first-run", "--no-default-browser-check",
            "--disable-gpu", "--disable-extensions",
            "--window-size=1280,900",
        ) + proxyArg(proxy) + listOf(
            "about:blank",
        )
        val proc = ProcessBuilder(cmd).redirectErrorStream(true).start()
        val exhaust = Exhaust(proc.inputStream).start()
        val deadline = System.currentTimeMillis() + timeoutMs
        var starterExited = false
        while (System.currentTimeMillis() < deadline) {
            if (httpGet("http://127.0.0.1:$port/json/version") != null) {
                return Session(proc, port, profileDir, exhaust, tempProfile = tempProfile) to ""
            }
            // **`!proc.isAlive` 只记下来，不作为判定**（2026-09-20 实测踩坑）：
            // Chromium 启动后会把活**移交给另一个进程**，我们 ProcessBuilder 起的那个
            // 随即退出——但浏览器是好的、调试端口也在。原实现看到进程没了就当场判
            // 「浏览器进程已退出」并 return，于是：① 明明是好的却报不可用（A2 从
            // 「能渲染」变成「一直 browser_unavailable」就是这个）；② **失败路径直接
            // return，把一棵浏览器树漏在后台**（实测一次漏 16 个进程、还占着调试端口）。
            // 真正的判据只有一个：**端口有没有起来**。
            if (!proc.isAlive) starterExited = true
            Thread.sleep(300)
        }
        // 没起来才是真失败——**必须把自己起过的东西收掉**，不能留泄漏
        killTree(proc)
        return null to ("browser_unavailable: 调试端口 $port 在 ${timeoutMs}ms 内没起来" +
            (if (starterExited) "（启动器进程已退出，浏览器没接住）" else "") +
            "（${exhaust.tail()}）")
    }

    /** 杀一棵进程树（Windows 上 `destroy()` 不杀树，实测留 10 个孤儿）。 */
    private fun killTree(proc: Process) {
        val pid = runCatching {
            org.robolectric.util.ReflectionHelpers.callInstanceMethod<Long>(proc, "pid")
        }.getOrNull()
        if (pid != null) {
            runCatching {
                ProcessBuilder("taskkill", "/PID", pid.toString(), "/T", "/F")
                    .redirectErrorStream(true).start().waitFor(5, TimeUnit.SECONDS)
            }
        }
        runCatching { proc.destroyForcibly() }
    }

    private fun httpGet(url: String): String? = runCatching {
        http.newCall(Request.Builder().url(url).build()).execute().use { r: Response ->
            if (r.isSuccessful) r.body?.string() else null
        }
    }.getOrNull()

    private fun httpPut(url: String): String? = runCatching {
        val body = okhttp3.RequestBody.create(null, ByteArray(0))
        http.newCall(Request.Builder().url(url).put(body).build()).execute().use { r: Response ->
            if (r.isSuccessful) r.body?.string() else null
        }
    }.getOrNull()

    /**
     * 渲染一个 URL，取回正文。
     *
     * 默认取 `document.documentElement.outerHTML`；**传了 `js` 就取那个 JS 的求值结果**
     * ——那正是 App 的 `BackstageWebView` 干的事（加载页面 → 在渲染结果上执行 `js` 选项），
     * S5-A2 的 shadow 要的就是它。
     *
     * `jsRetryTimes > 0` 时按 **App 的重试纪律**处理空结果：求值返回空 → 等
     * `jsRetryIntervalMs` 再来一次，直到非空或用完次数。**不是「渲染一次拿 outerHTML
     * 交差」**——对 `xhr_mode` 类源（页面用 XHR 拉图、DOM 里没有地址）那会得到空页，
     * 判成「源取不到」而真机是好的（假阴性）。App 那边是 1 秒 × 最多 30 次。
     *
     * 浏览器不可用 / 超时 / 求值为空都**显式返回原因**（`browser_unavailable` /
     * `render_timeout` / `js_empty`），调用方据此判 unknown——不静默退回「空壳」结论。
     */
    fun render(session: Session, url: String, timeoutMs: Long = 30000,
               waitAfterLoadMs: Long = 800,
               js: String? = null,
               jsRetryTimes: Int = 0,
               jsRetryIntervalMs: Long = 1000,
               challengeWaitMs: Long = CHALLENGE_WAIT_MS,
               /** 非 null = **渲染这份 HTML**（上游 `loadData` / `loadDataWithBaseURL` 的对应物），
                *  不去取 `url`。配合 `url` 用：空 = 无 baseUrl（`loadData`），非空 = 按它作
                *  帧地址与来源（`loadDataWithBaseURL(url, html, …, url)`）。 */
               content: String? = null,
               /** 嗅探（S2）：命中就**返回那个地址本身**当响应体（上游 `SnifferWebClient`）。 */
               sourceRegex: String? = null,
               overrideUrlRegex: String? = null,
               /** L3 运行时形状采集：true 时页面稳定后多 evaluate 一个只读表达式（见
                *  [RUNTIME_SHAPE_EXPR]），结果进 [Result.runtimeShape]。只有正文页传 true。 */
               runtimeProbe: Boolean = false,
               /** 页面稳定窗口（毫秒）：渲染后要求 DOM 静默、readyState=complete 且资源计数
                *  不再增长，安静满窗口才算稳定。0 = 不等待。上界到了如实交回手里这份并
                *  带上最后变化原因与已静止时长。 */
               settleWaitMs: Long = SETTLE_WAIT_MS): Result {
        // 正则**先编译**：无效正则要显式失败，不能静默跳过（AGENTS #4）
        val sourceRe = sourceRegex?.takeIf { it.isNotBlank() }?.let {
            runCatching { Regex(it) }.getOrElse { e ->
                return Result(false, reason = "sniff_regex_invalid: sourceRegex / ${e.message?.take(80)}")
            }
        }
        val overrideRe = overrideUrlRegex?.takeIf { it.isNotBlank() }?.let {
            runCatching { Regex(it) }.getOrElse { e ->
                return Result(false, reason = "sniff_regex_invalid: overrideUrlRegex / ${e.message?.take(80)}")
            }
        }
        // **复用启动时那个 about:blank 页签**（/json/list 的第一个 page），
        // 不每次 `/json/new`：少一个端点就少一类失败（实测 /json/new 偶发拿不到页签），
        // 而且只有一个页签时，渲染天然是串行的——不必再操心多页签互相干扰。
        // 页签级互斥由 [renderLock] 保证。
        val page = pageTarget(session) ?: return Result(false, reason = "cdp_error: 没有可用的页签")
        val wsUrl = page.optString("webSocketDebuggerUrl")
        if (wsUrl.isEmpty()) return Result(false, reason = "cdp_error: 页签没有调试地址")

        // **把流过的每条 CDP 消息顺手抄一份**：三个 helper（send / awaitEvent / eval）各自
        // 都只认自己那条应答、其余一律丢掉，而网络事件（`Network.*`）正是「其余」那一类。
        // 抄在这里是**零侵入**：不去改那三个 helper 的匹配语义（它们的行为一个字没动）。
        val tapped = java.util.Collections.synchronizedList(mutableListOf<String>())
        val tapQueue = object : LinkedBlockingQueue<String>() {
            override fun offer(e: String): Boolean {
                tapped.add(e)
                return super.offer(e)
            }
        }
        val ws: WebSocket = wsClient.newWebSocket(
            Request.Builder().url(wsUrl).build(),
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    tapQueue.offer(text)
                }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    tapQueue.offer("""{"__error":"${t::class.simpleName}: ${t.message}"}""")
                }
            })
        try {
            if (!send(ws, 1, "Page.enable", null, tapQueue, timeoutMs)) {
                return Result(false, reason = "cdp_error: Page.enable 无响应")
            }
            // 网络域：默认**开着**（上界很小，见 NET_* 常量）。为什么不设开关：这个开关要
            // 一路穿过 App 的 `AnalyzeUrl` → `BackstageWebView`，那几层不是我们的代码；
            // 而抓包本身很便宜（只留 XHR / Fetch、条数与字节都有上界）。
            send(ws, 3, "Network.enable", null, tapQueue, timeoutMs)
            val params = JSONObject().put("url", url)
            // **读导航应答，被拒绝就立刻说**：CDP 对相对地址/无效地址的 navigate 会回
            // 命令级 `error`（如「Cannot navigate to invalid URL」）。原实现发完不读、
            // 只等 load 事件——那种导航的事件永远不来，等满渲染预算才说 render_timeout
            // （实测 2026-09-26：`--` 重跑的相对地址 + webView 白等 60s、75.5s 才 fail）。
            // 判据纯函数化钉在 WebViewNavigationTest；加载期失败（DNS / 连接拒绝）不在这
            // 一层管——Chromium 会渲染错误页并照常发 load 事件，由「不是站点」的判据处置。
            if (content == null) {
                val nav = sendForResult(ws, 2, "Page.navigate", params, tapQueue, timeoutMs)
                navigationFailure(nav)?.let {
                    return Result(false, reason = "navigation_failed: $it")
                }
            } else if (url.isBlank()) {
                // 上游 `loadData(html, "text/html", enc)`：没有 baseUrl、不联网。
                // `setDocumentContent` 与它语义一致（文档塞进当前页签，origin 不透明）。
                val frame = sendForResult(ws, 4, "Page.getFrameTree", null, tapQueue, timeoutMs)
                    ?.optJSONObject("result")?.optJSONObject("frameTree")
                    ?.optJSONObject("frame")?.optString("id").orEmpty()
                if (frame.isEmpty()) return Result(false, reason = "cdp_error: 取不到 frameId")
                if (!send(ws, 5, "Page.setDocumentContent",
                          JSONObject().put("frameId", frame).put("html", content),
                          tapQueue, timeoutMs)) {
                    return Result(false, reason = "cdp_error: Page.setDocumentContent 无响应")
                }
            } else {
                // 上游 `loadDataWithBaseURL(url, html, "text/html", enc, url)`：**帧地址与来源
                // 都得是 `url`**，而且一个真实请求都不该发。同时满足这两条的只有 Fetch：
                // 暂停这次导航、用我们的 HTML 满足它。`<base href>` 只能补相对地址解析，
                // 补不了 origin——规则里的 XHR 会因此跨域被拦或取到别的站点。
                if (!send(ws, 6, "Fetch.enable", JSONObject().put("patterns",
                        org.json.JSONArray().put(JSONObject()
                            .put("urlPattern", url).put("requestStage", "Request"))),
                          tapQueue, timeoutMs)) {
                    return Result(false, reason = "cdp_error: Fetch.enable 无响应")
                }
                try {
                    // **发出去不等应答**：请求被暂停时 `Page.navigate` 的应答不会来（见 sendNoWait），
                    // 先拿暂停事件、把这条请求满足掉，事后再核命令级错误。
                    sendNoWait(ws, 2, "Page.navigate", params)
                    var fulfilled = false
                    val deadline = System.currentTimeMillis() + timeoutMs
                    while (!fulfilled && System.currentTimeMillis() < deadline) {
                        val ev = findEvent(tapped.toList(), "Fetch.requestPaused") { p ->
                            p.optJSONObject("request")?.optString("url") == url
                        }
                        if (ev == null) {
                            Thread.sleep(50)
                            continue
                        }
                        val rid = ev.optJSONObject("params")?.optString("requestId").orEmpty()
                        if (rid.isEmpty()) break
                        fulfilled = send(ws, 7, "Fetch.fulfillRequest", JSONObject()
                            .put("requestId", rid).put("responseCode", 200)
                            .put("responseHeaders", org.json.JSONArray().put(JSONObject()
                                .put("name", "Content-Type")
                                .put("value", "text/html; charset=utf-8")))
                            .put("body", java.util.Base64.getEncoder()
                                .encodeToString(content.toByteArray(Charsets.UTF_8))),
                            tapQueue, timeoutMs)
                    }
                    if (!fulfilled) {
                        return Result(false, reason = "content_fulfill_timeout: " +
                            "${timeoutMs}ms 内没等到导航请求")
                    }
                    // 应答到了才核：没到不算失败（后面还有 load 等待与超时兜底）
                    findResponse(tapped.toList(), 2)?.let {
                        navigationFailure(it)?.let { why ->
                            return Result(false, reason = "navigation_failed: $why")
                        }
                    }
                } finally {
                    // **用完必须 detach**：页签是复用的，留着这个域会把**下一次渲染**的导航
                    // 也暂停住，表现成偶发渲染超时（极难归因）。
                    runCatching { send(ws, 9, "Fetch.disable", null, tapQueue, 2000) }
                }
            }
            // `setDocumentContent` 不是导航，**不保证发 load 事件**；照下面那样等会白等满
            // 渲染预算（现场看起来就是一个假的 render_timeout）。真导航（含 Fetch fulfill）仍等。
            if (content == null || url.isNotBlank()) {
                val loaded = awaitEvent(tapQueue,
                                        setOf("Page.loadEventFired", "Page.domContentEventFired"),
                                        timeoutMs)
                if (!loaded) {
                    return Result(false, reason = "render_timeout: ${timeoutMs}ms 内没有 load 事件")
                }
            }
            if (waitAfterLoadMs > 0) Thread.sleep(waitAfterLoadMs)
            // 等文档真的 complete 再取 HTML（SPA 常有二次渲染）
            val end = System.currentTimeMillis() + 5000
            while (System.currentTimeMillis() < end) {
                if (eval(ws, 10, "document.readyState", tapQueue, 5000) == "complete") break
                Thread.sleep(200)
            }
            // 求值表达式：给了 js 就用它，否则仍是整页 outerHTML（原有行为）
            val expr = js?.takeIf { it.isNotBlank() } ?: "document.documentElement.outerHTML"
            var body = eval(ws, 11, expr, tapQueue, timeoutMs)
            // App 的重试纪律：**空结果要重试**，而不是收工（理由见函数注释）
            var tries = 0
            while (body.isNullOrEmpty() && tries < jsRetryTimes) {
                tries++
                Thread.sleep(jsRetryIntervalMs)
                body = eval(ws, 11 + tries, expr, tapQueue, timeoutMs)
            }
            // **反爬拦截页要等它自己再来一次导航**（Cloudflare 那类 JS 挑战）：挑战页的
            // `load` 与 `document.readyState == complete` **都成立**，照上面那条路会稳定取到
            // 「挑战页那一刻」的 DOM——实测（2026-09-21）18read.net 连取两次都是「请稍候…」、
            // www.banxia.cc 两次都是 Attention Required。解完挑战的页面会自己 reload，
            // 所以：识别到挑战页就等下一次 `Page.loadEventFired`，再取一次；有上界，等不到
            // 就把手里这份**如实交回去**。
            // 判它是什么的权力**不在这一侧**（权威是 `core/quality.interstitial_marker`），
            // 这里只决定「要不要再等一等」：先问 App 那一句（`CF_CHALLENGE_PROBE`），
            // 再退回那张通用词表。两侧逐词/逐表达式比对钉在
            // `tests/test_jvm_debug_contract.py::TestChallengeMarkerParity`。
            // 正常页零代价：多一次求值（几毫秒），不进循环。
            var waitedMs = 0L
            var seq = 20
            // 判据并上：先问 App 那一句（页面里的真实状态），再退回词表（通用）
            fun stillChallenge(): Boolean {
                val probe = runCatching { eval(ws, seq++, CF_CHALLENGE_PROBE, tapQueue, 3000) }
                    .getOrNull().orEmpty()
                return isChallenge(body.orEmpty(), probe)
            }
            while (js == null && waitedMs < challengeWaitMs && stillChallenge()) {
                val t0 = System.currentTimeMillis()
                val again = awaitEvent(tapQueue, setOf("Page.loadEventFired"),
                                       challengeWaitMs - waitedMs)
                waitedMs += System.currentTimeMillis() - t0
                if (!again) break                    // 它不再加载了：别再耗着
                // 挑战通过后的那次加载同样可能有二次渲染，等 complete 再取
                val end2 = System.currentTimeMillis() + 5000
                while (System.currentTimeMillis() < end2) {
                    if (eval(ws, seq, "document.readyState", tapQueue, 5000) == "complete") break
                    Thread.sleep(200)
                }
                seq++
                body = eval(ws, seq, expr, tapQueue, timeoutMs)
                seq++
            }
            // ---- 嗅探（S2）：上游 `SnifferWebClient` 命中时返回的是**那个地址本身** ----
            // 放在这里（页面稳定之后）而不是「命中即中止」：返回的材料完全相同，而上游 destroy
            // 只是为了省时间。晚一点扫还能覆盖 load 之后才发出的请求（XHR 那类）。
            if (sourceRe != null || overrideRe != null) {
                val (lines, dropped) = requestLines(tapped.toList())
                val hit = sniffHit(lines, sourceRe, overrideRe, navigationAllowed = content == null)
                if (hit != null) {
                    val sniffed = collectNetwork(ws, tapped.toList(), tapQueue, 5000)
                    return Result(true, body = hit, url = url, sniffed = true,
                        network = sniffed.entries,
                        networkEvents = networkEventCount(tapped.toList()),
                        networkTypes = networkTypeCount(tapped.toList()),
                        networkDrops = sniffed.drops,
                        sniffDrops = dropped)
                }
            }
            // 落地地址：App 的 buildStrResponse 用的是 WebView 跳转后的地址（`res.url`），
            // 事件流里的 `≡获取成功:<URL>` 就是它——不取这个的话，重定向的站点会报
            // 请求前的地址。取不到就退回请求地址（只是少一点信息，不判失败）。
            // **id 取 900**：20 起那些 id 归挑战等待循环用，别撞上（CDP 的应答按 id 过滤）
            val finalUrl = runCatching { eval(ws, 900, "location.href", tapQueue, 5000) }
                .getOrNull()?.takeIf { it.isNotBlank() } ?: url
            if (isBrowserError(finalUrl, body.orEmpty())) {
                // **交出去的是失败，不是页面**：错误页当站点用比「没拿到」更糟
                // （下游会拿它的 DOM 去配规则，而它一个字的站点内容都没有）
                return Result(false, reason = "browser_error: 浏览器自己报的错页（" +
                    finalUrl.take(60) + "），不是站点", url = finalUrl)
            }
            // ---- 等页面**安静下来**：渲染完成 ≠ 内容到位 ----
            // 做法：注入 MutationObserver 记最后一次 DOM 变化时间，再结合 readyState 与
            // performance 资源计数变化判「还有没有在动」；安静满窗口才算稳定。上界到了
            // 如实交回手里这份，并带回最后一次变化原因与已静止时长（AGENTS #4）。
            var settled = true
            var settleSamples = 1
            var settleReason = ""
            var settleIdleMs = 0L
            if (settleWaitMs > 0 && !body.isNullOrEmpty()) {
                settled = false
                val installed = runCatching {
                    eval(ws, 905, PAGE_QUIET_INSTALL_EXPR, tapQueue, 3000)
                }.getOrNull()
                if (installed == null || !installed.startsWith("ok")) {
                    settleReason = "state_error"
                } else {
                    val deadline = System.currentTimeMillis() + settleWaitMs
                    while (true) {
                        val raw = runCatching {
                            eval(ws, 906, PAGE_QUIET_STATE_EXPR, tapQueue, 3000)
                        }.getOrNull()
                        val now = System.currentTimeMillis()
                        if (raw == null) {
                            settleReason = "state_error"
                            settleIdleMs = 0L
                        } else {
                            settleSamples++
                            val sample = quietSampleOf(raw)
                            if (sample == null) {
                                settleReason = "state_error"
                                settleIdleMs = 0L
                            } else {
                                settleReason = sample.reason
                                settleIdleMs = sample.sinceChangeMs.coerceAtLeast(0L)
                                if (isQuietPage(sample, SETTLE_QUIET_MS)) {
                                    settled = true
                                    settleReason = "quiet"
                                    settleIdleMs = sample.sinceChangeMs
                                    break
                                }
                            }
                        }
                        if (now >= deadline) break
                        Thread.sleep(minOf(SETTLE_POLL_MS, maxOf(1L, deadline - now)))
                    }
                    if (settled) {
                        // 安静了再取一次整页：**手里这份可能是替换中的快照**
                        body = eval(ws, 922, expr, tapQueue, timeoutMs) ?: body
                    }
                }
            }
            return when {
                !body.isNullOrEmpty() -> {
                    val capture = collectNetwork(ws, tapped.toList(), tapQueue, 5000)
                    // L3 形状采集：只读表达式、页面上多一次求值（正常页几毫秒）。
                    // 采不到时**原因进 fails 键**（AGENTS #4：失败原因要走到用户眼前，
                    // Python 侧 runtime_map 随键带出）——「不是正文页」（空 map）、
                    // 「params 未就绪」「表达式抛错」三件事在侧车上分得开。
                    val shape: Map<String, Any?>? = if (runtimeProbe) {
                        if (!settled) {
                            val settleLabel = settleReason.ifEmpty { "unknown" }
                            mapOf("fails" to listOf(
                                "页面未稳定（$settleLabel），未采运行时形状"))
                        } else try {
                            runtimeShapeOf(eval(ws, 910, RUNTIME_SHAPE_EXPR, tapQueue, 5000))
                                ?: mapOf("fails" to listOf("形状解析不了：params 未就绪或不是对象"))
                        } catch (e: Throwable) {
                            mapOf("fails" to
                                listOf("形状表达式没跑成（${e::class.simpleName}: ${e.message?.take(80)}）"))
                        }
                    } else null
                    Result(true, body = body, url = finalUrl,
                        settled = settled, settleSamples = settleSamples,
                        settleReason = settleReason, settleIdleMs = settleIdleMs,
                        network = capture.entries,
                        networkEvents = networkEventCount(tapped.toList()),
                        networkTypes = networkTypeCount(tapped.toList()),
                        networkDrops = capture.drops,
                        runtimeShape = shape)
                }
                jsRetryTimes > 0 -> Result(false, reason = "js_empty: 求值 $tries 次仍为空",
                                           url = finalUrl)
                else -> Result(false, reason = "render_empty: 渲染后 DOM 为空", url = finalUrl)
            }
        } finally {
            runCatching { ws.close(1000, "done") }
        }
    }

    //: 渲染是**串行**的：只有一个页签，两个源同时 Page.navigate 会互相把页面顶掉。
    private val renderLock = Any()

    /** 挑战页最多等多久（毫秒）。实测 Cloudflare 的 JS 挑战在真浏览器里几秒内过掉。 */
    private const val CHALLENGE_WAIT_MS = 8000L
    /** 渲染后等页面**安静下来**的上界（毫秒）：DOM 静默 + 不再有新资源完成。
     *  给 10 秒余量，超了如实交回手里那份并标记没稳定——不假装成功（AGENTS #4）。 */
    internal const val SETTLE_WAIT_MS = 10_000L
    /** 页面要连续安静多久才算稳定（毫秒）。 */
    internal const val SETTLE_QUIET_MS = 800L
    /** 安静观测的采样间隔（毫秒）。 */
    private const val SETTLE_POLL_MS = 200L

    /**
     * **App 自己那一句**：上游判 Cloudflare 挑战用的就是这个表达式
     * （`ui/browser/WebViewRouteScreen.kt` 的 `onPageFinished` 里
     * `evaluateJavascript("!!window._cf_chl_opt")`，为真即「还在挑战页」，挑战解完它自己翻回假）。
     *
     * 为什么照抄而不是自己造：它是**页面里的真实状态**，比拿 HTML 匹配字符串精确——
     * 不会误伤正文里出现的词（实测「请稍候」在正常漫画页里出现 60 次）。两个判据是**并上**，
     * 不是替换：这句只管 Cloudflare，非 CF 的验证码墙仍靠词表。
     * 表达式由契约测试钉住（`tests/test_jvm_debug_contract.py::TestChallengeMarkerParity`）。
     */
    private const val CF_CHALLENGE_PROBE = "!!window._cf_chl_opt"

    /**
     * L3 运行时形状采集的**只读表达式**：采页面里**所有可能装着数据的全局值**的形状。
     *
     * **不猜变量名**（2026-10-22 实测的教训）：上一版写死 `params` + `chapter_images`，
     * 而 `params` 根本不是 App 的约定（上游 `WebJsExtensions.getInjectionString` 只注入
     * `cache / source / java`）——它是**那个站点自己挂的全局变量**。换站点即失效，
     * 后面「AI 判哪个键是图片」就全部无从谈起。
     *
     * 遍历用 `Object.getOwnPropertyNames(window)` 再按 typeof 过滤，**不用 `for..in`**：
     * 实测 `for..in` 会把 `window/self/document/onclick/onscroll…` 上百个内置属性混进来，
     * 还带上原型链；过滤 Object/Array 之后只剩真正被赋值的那些（实测：chrome + 6 个候选）。
     * `var x = …` 与**非严格模式的隐式全局** `x = …` 都能拿到；`let/const` 拿不到
     * （它们在脚本的声明式环境里，不在 window）——这个缺口如实体现在结果里，不假装。
     *
     * **只采形状不采值**：数组只给长度，对象只给键名，元素值一律不进侧车（签名会过期、
     * 密钥不属界面，采了只会诱导人硬编码进书源）。
     *
     * `params` 仍在（存在时照旧采 `params_type` / `keys` / `chapter_images` 五键）——
     * 兼容现有消费方，等 `globals` 的消费方长齐再谈退役。
     *
     * 字段名与 Python 闸门（`core.debug_steps.runtime_map`）逐词比对钉在
     * `tests/test_jvm_debug_contract.py::TestRuntimeParity`。
     */
    /** 一次安静观测的采样结果。 */
    internal data class QuietSample(val ready: String, val reason: String,
                                    val sinceChangeMs: Long)

    /** 解析 [PAGE_QUIET_STATE_EXPR] 的 JSON 应答；解析不了返回 null。 */
    internal fun quietSampleOf(raw: String?): QuietSample? {
        if (raw.isNullOrBlank()) return null
        val o = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        return QuietSample(
            ready = o.optString("ready"),
            reason = o.optString("reason").ifEmpty { "unknown" },
            sinceChangeMs = o.optLong("since_change_ms", 0L),
        )
    }

    /** 页面是否已安静：加载完成且距最后一次 DOM/资源变化满了安静窗口。 */
    internal fun isQuietPage(sample: QuietSample?, quietMs: Long): Boolean =
        sample != null && sample.ready == "complete" && sample.sinceChangeMs >= quietMs

    /** 注入安静观测：MutationObserver 记 DOM 变化、PerformanceObserver + 轮询资源计数，
     *  状态挂在 `window.__legadoQuiet`；返回 `ok` 或 `error:原因`。 */
    internal val PAGE_QUIET_INSTALL_EXPR = """
        (function () {
          try {
            var previous = window.__legadoQuiet;
            if (previous) {
              try { if (previous.observer) previous.observer.disconnect(); } catch (e) {}
              try { if (previous.resourceObserver) previous.resourceObserver.disconnect(); } catch (e) {}
            }
            var state = {
              last: Date.now(),
              reason: 'install',
              mutations: 0,
              resourceCount: -1,
              observer: null,
              resourceObserver: null
            };
            var touch = function (reason) {
              state.last = Date.now();
              state.reason = reason;
            };
            var resourceCount = function () {
              try { return performance.getEntriesByType('resource').length; }
              catch (e) { return -1; }
            };
            state.resourceCount = resourceCount();
            if (typeof MutationObserver !== 'undefined') {
              try {
                state.observer = new MutationObserver(function (records) {
                  state.mutations += (records && records.length) ? records.length : 1;
                  touch('mutation');
                });
                state.observer.observe(document.documentElement || document, {
                  childList: true, subtree: true, attributes: true, characterData: true
                });
              } catch (e) { state.observer = null; }
            }
            if (typeof PerformanceObserver !== 'undefined') {
              try {
                state.resourceObserver = new PerformanceObserver(function () {
                  var n = resourceCount();
                  if (n !== state.resourceCount) {
                    state.resourceCount = n;
                    touch('resource');
                  }
                });
                state.resourceObserver.observe({entryTypes: ['resource']});
              } catch (e) { state.resourceObserver = null; }
            }
            window.__legadoQuiet = state;
            return state.observer ? 'ok' : 'error:observer_unavailable';
          } catch (e) {
            return 'error:' + String(e);
          }
        })()
    """.trimIndent()

    /** 读当前安静状态：顺带用资源计数兜底判「还有资源完成」，返回 JSON 字符串。 */
    internal val PAGE_QUIET_STATE_EXPR = """
        (function () {
          try {
            var state = window.__legadoQuiet;
            if (!state) {
              return JSON.stringify({ready: String(document.readyState || ''),
                                     since_change_ms: 0, reason: 'state_missing',
                                     resources: -1, mutations: 0});
            }
            var n = -1;
            try { n = performance.getEntriesByType('resource').length; } catch (e) {}
            if (n >= 0 && n !== state.resourceCount) {
              state.resourceCount = n;
              state.last = Date.now();
              state.reason = 'resource';
            }
            if (document.readyState !== 'complete') {
              state.last = Date.now();
              state.reason = 'loading';
            }
            return JSON.stringify({
              ready: String(document.readyState || ''),
              since_change_ms: Math.max(0, Date.now() - state.last),
              reason: String(state.reason || 'unknown'),
              resources: n,
              mutations: state.mutations || 0
            });
          } catch (e) {
            return JSON.stringify({ready: '', since_change_ms: 0, reason: 'state_error'});
          }
        })()
    """.trimIndent()

    internal val RUNTIME_SHAPE_EXPR = """
        JSON.stringify((function() {
          var out = {globals: [], globals_total: 0, globals_dropped: 0};
          var KEY_MAX = 40;
          var names;
          try {
            names = Object.getOwnPropertyNames(window);
          } catch (e) {
            return {params_type: '[object Undefined]', globals: [],
                    globals_total: 0, globals_dropped: 0,
                    fails: ['枚举 window 失败：' + String(e)]};
          }
          var cands = [];
          for (var i = 0; i < names.length; i++) {
            var k = names[i];
            var v;
            try { v = window[k]; } catch (e) { continue; }
            var t = Object.prototype.toString.call(v);
            if (t !== '[object Object]' && t !== '[object Array]') continue;
            var rec = {name: String(k).slice(0, 60), type: t};
            if (t === '[object Array]') {
              rec.count = v.length;
            } else {
              try {
                var ks = Object.keys(v).slice(0, KEY_MAX);
                rec.keys = ks;
                // 自有键里**函数值**的个数：库/框架的方法袋与「装数据的对象」靠这个分。
                // 仍然只采形状（typeof 不取值），实测能自己掉出 CryptoJS / jQuery 这类。
                var fn = 0;
                for (var j2 = 0; j2 < ks.length; j2++) {
                  try { if (typeof v[ks[j2]] === 'function') fn++; } catch (e3) {}
                }
                rec.fn = fn;
                // **函数签名**：`[{name, arity}]`，最多 8 条。
                // 为什么：解密站的解密函数通常挂在页面全局（`CMS.chapter.decrypt`），
                // 结果不挂在变量上——这时 AI 必须**调用**它，而调用要知道参数个数。
                // 只采名字与形参个数（`fn.length`），不采函数体、不执行它。
                var fnames = [];
                for (var j3 = 0; j3 < ks.length && fnames.length < 8; j3++) {
                  try {
                    if (typeof v[ks[j3]] === 'function') {
                      fnames.push({name: String(ks[j3]).slice(0, 40),
                                   arity: v[ks[j3]].length || 0});
                    }
                  } catch (e8) {}
                }
                if (fnames.length) rec.functions = fnames;
              } catch (e2) { rec.keys = []; rec.fn = 0; }
            }
            cands.push(rec);
          }
          out.globals_total = cands.length;
          out.globals_dropped = Math.max(0, cands.length - 40);
          out.globals = cands.slice(0, 40);
          var params;
          try { params = window['params']; } catch (e) { params = undefined; }
          var pt = Object.prototype.toString.call(params);
          out.params_type = pt;
          if (pt === '[object Object]' || pt === '[object Array]') {
            try { out.keys = Object.keys(params).slice(0, KEY_MAX); } catch (e) { out.keys = []; }
            // **键值形状**（`page_vars`）：每个键给「类型 / 长度 / 首项前 80 字符」。
            // 为什么要有：只给键名时 AI 只能盲选——实测同一页 `chapter_images` 是 131 条
            // 真地址、`chapter_local_images` 是空数组、`images_base64` 是 `false`，
            // 三个键都在，选错也「能跑出内容」，事后验证分不出来（2026-10-23）。
            // 只采**首项**：整份体积实测约 +1.3KB（全量会到几十 KB）。
            // 不采值意味着**这不是真值快照**，消费方用到它时必须标「样例」。
            try {
              var pv = {};
              var pks = Object.keys(params).slice(0, KEY_MAX);
              for (var q = 0; q < pks.length; q++) {
                var pk = pks[q], pval;
                try { pval = params[pk]; } catch (e4) { continue; }
                var pvt = Object.prototype.toString.call(pval);
                var prec = {type: pvt};
                if (pvt === '[object Array]') {
                  prec.n = pval.length;
                  if (pval.length) {
                    var pf = String(pval[0] == null ? '' : pval[0]);
                    prec.first = pf.slice(0, 80);
                    prec.first_len = pf.length;
                  }
                } else if (pvt === '[object String]') {
                  var ps = String(pval);
                  prec.n = ps.length;
                  prec.first = ps.slice(0, 80);
                } else if (pvt === '[object Number]' || pvt === '[object Boolean]') {
                  prec.first = String(pval);
                } else if (pvt === '[object Object]') {
                  try { prec.n = Object.keys(pval).length; } catch (e5) {}
                }
                pv[pk] = prec;
              }
              out.page_vars = pv;
            } catch (e6) {}
            var imgs;
            try { imgs = params.chapter_images; } catch (e) { imgs = undefined; }
            if (imgs !== undefined && imgs !== null) {
              var it = Object.prototype.toString.call(imgs);
              var arr = (it === '[object Array]') ? imgs : [String(imgs)];
              var http = 0, blob = 0, host = '';
              for (var j = 0; j < arr.length; j++) {
                var s = String(arr[j] || '');
                if (s.indexOf('blob:') === 0) { blob++; continue; }
                if (s.indexOf('http') === 0) {
                  http++;
                  if (!host) { try { host = new URL(s).origin; } catch (e) {} }
                }
              }
              out.chapter_images = {type: it, count: arr.length, http: http,
                                    blob: blob, sample_host: host};
            }
          }
          return out;
        })())
    """.trimIndent()

    /** 把 [RUNTIME_SHAPE_EXPR] 的应答解析成侧车可编码的普通 Map；解析不了返回 null。 */
    internal fun runtimeShapeOf(raw: String?): Map<String, Any?>? {
        if (raw.isNullOrBlank()) return null
        val o = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        val out = LinkedHashMap<String, Any?>()
        out["params_type"] = o.optString("params_type")
        o.optJSONArray("keys")?.let { arr ->
            val keys = (0 until arr.length()).mapNotNull { i ->
                arr.optString(i).takeIf { it.isNotEmpty() }
            }
            if (keys.isNotEmpty()) out["keys"] = keys
        }
        // 全局候选数据源：**名字 + 形状**（数组给长度、对象给键名），不采值。
        // `globals_total` / `globals_dropped` 说明「还有多少没列出来」——截断必须自报，
        // 不能把「只列了 40 个」说成「页面只有 40 个」（AGENTS #4）。
        o.optJSONArray("globals")?.let { arr ->
            val items = (0 until arr.length()).mapNotNull { i ->
                val rec = arr.optJSONObject(i) ?: return@mapNotNull null
                val name = rec.optString("name")
                if (name.isEmpty()) return@mapNotNull null
                val item = linkedMapOf<String, Any?>(
                    "name" to name, "type" to rec.optString("type"))
                if (rec.has("count")) item["count"] = rec.optInt("count")
                if (rec.has("fn")) item["fn"] = rec.optInt("fn")
                rec.optJSONArray("keys")?.let { ks ->
                    item["keys"] = (0 until ks.length()).mapNotNull { j ->
                        ks.optString(j).takeIf { it.isNotEmpty() }
                    }
                }
                // 函数签名（名字 + 形参个数）：解密站的解法是**调用**页面上的解密函数，
                // 而调用要知道参数个数；只采签名，不采函数体、不执行。
                rec.optJSONArray("functions")?.let { arr2 ->
                    item["functions"] = (0 until arr2.length()).mapNotNull { j ->
                        val f = arr2.optJSONObject(j) ?: return@mapNotNull null
                        val fname = f.optString("name")
                        if (fname.isEmpty()) return@mapNotNull null
                        linkedMapOf<String, Any?>("name" to fname,
                                                  "arity" to f.optInt("arity"))
                    }
                }
                item
            }
            if (items.isNotEmpty()) out["globals"] = items
        }
        if (o.has("globals_total")) out["globals_total"] = o.optInt("globals_total")
        if (o.has("globals_dropped")) out["globals_dropped"] = o.optInt("globals_dropped")
        // 页面变量的**键值形状**：类型 / 长度 / 首项前 80 字符（不采全量值）。
        // 消费方两处：提示词（让模型选对键）、快验（注入成 params 验语法）。
        o.optJSONObject("page_vars")?.let { pv ->
            val vars = LinkedHashMap<String, Any?>()
            for (k in pv.keys()) {
                val rec = pv.optJSONObject(k) ?: continue
                val one = linkedMapOf<String, Any?>("type" to rec.optString("type"))
                if (rec.has("n")) one["n"] = rec.optInt("n")
                if (rec.has("first")) one["first"] = rec.optString("first").take(80)
                if (rec.has("first_len")) one["first_len"] = rec.optInt("first_len")
                vars[k] = one
            }
            if (vars.isNotEmpty()) out["page_vars"] = vars
        }
        o.optJSONObject("chapter_images")?.let { ci ->
            out["chapter_images"] = linkedMapOf(
                "type" to ci.optString("type"),
                "count" to ci.optInt("count"),
                "http" to ci.optInt("http"),
                "blob" to ci.optInt("blob"),
                "sample_host" to ci.optString("sample_host"),
            )
        }
        o.optJSONArray("fails")?.let { arr ->
            val fails = (0 until arr.length()).mapNotNull { i ->
                arr.optString(i).takeIf { it.isNotBlank() }
            }
            if (fails.isNotEmpty()) out["fails"] = fails
        }
        return if (out.isEmpty()) null else out
    }

    /**
     * 浏览器走不走代理：`--proxy-server=<值>`（空 = 不加这个参数，行为与以前一字不差）。
     *
     * **为什么浏览器这一侧必须单独做**：App 的 OkHttp 与 App 的 WebView 是两条取数栈——
     * 前者靠源 header 里的 `proxy` 键（`AnalyzeUrl`），后者是**真浏览器**，只认启动参数。
     * 只做前者的话，L2–L4 的「换材料」在代理环境里仍然出不去，而且看不出原因（十-3）。
     */
    internal fun proxyArg(proxy: String): List<String> =
        proxy.trim().takeIf { it.isNotEmpty() }?.let { listOf("--proxy-server=$it") } ?: emptyList()

    /**
     * 反爬拦截页的特征词——**只用来决定「要不要再等一等」**，不下任何结论。
     *
     * 权威那一份是 `core/models.ANTI_BOT_MARKERS`（Python 侧判「这份材料是不是站点」），
     * 这里取的是其中的子集：**必须逐词出现在那一份里**，契约测试
     * `tests/test_jvm_debug_contract.py::TestChallengeMarkerParity` 按源码字面量比。
     *
     * **别往这里加通用词**（「请稍候」这类）：实测正常漫画页正文里它出现 60 次，
     * 按它判会让每个正常页都白等 8 秒（`core/models.py` 里「不要放裸 cloudflare」是同一类错）。
     */
    private val CHALLENGE_MARKERS = listOf(
        "验证码", "人机验证", "安全验证", "滑动验证",
        "__cf_chl", "captcha", "verify you are human",
    )

    /**
     * 挑战还在不在——**两个判据并上**：App 那句 JS 求值（精确、只管 CF）+ 我们的词表（通用）。
     *
     * `cfProbe` 是 `CF_CHALLENGE_PROBE` 的求值结果（`"true"` / `"false"` / 空 = 没求到）。
     */
    internal fun isChallenge(html: String, cfProbe: String = ""): Boolean {
        if (cfProbe.trim().equals("true", ignoreCase = true)) return true
        val low = html.lowercase()
        return CHALLENGE_MARKERS.any { low.contains(it.lowercase()) }
    }

    // ---------------------------------------------------------------- 网络抓包（L4 的材料）

    /** 最多记几条接口请求（这一页的 XHR / Fetch；超出的丢掉并记数）。 */
    private const val NET_LIMIT = 20
    /** 单条响应体的上限（字符）。整页 HTML 接口（有的站搜索页本身就是文档）也够用。 */
    private const val NET_BODY_LIMIT = 256 * 1024
    /** 只记「文本类」响应——图片 / 字体那些抓回来也没法当规则材料。 */
    private val NET_MIME_OK = listOf("json", "text/", "javascript", "xml", "html")

    /**
     * 从抓到的 CDP 消息里**挑出这一页实际发过的接口请求**：XHR / Fetch，配成
     * `{url, method, body?, status, mime, requestId}`。
     *
     * **为什么是「观察」而不是「读 JS 猜」**：2026-09-21 那一轮实测说明，需要这条路线的站，
     * 其接口地址往往在外部 bundle 里拼、带签名或 POST body——而且**页面 HTML 我们常常根本拿不到**
     * （403 / Cloudflare）。而浏览器真发出去的那条请求，地址、方法、body 都是现成的。
     *
     * 纯函数（只吃字符串列表），所以它有自己的单测；**取响应体**那一步要 CDP 往返，
     * 在 [collectNetwork] 里做。
     */
    /**
     * 抓到的请求按类型计数（`Document` / `XHR` / `Image`…）。
     *
     * **为什么要报这个**：`network` 空有两种意思——「这一页真没发接口」与「抓包没生效」，
     * 光看条数分不开（与 `dropped_payload` 同一条纪律：把看不见的事实报出来）。
     */
    internal fun networkTypeCount(messages: List<String>): String {
        val counter = LinkedHashMap<String, Int>()
        for (msg in messages) {
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optString("method") != "Network.requestWillBeSent") continue
            val type = o.optJSONObject("params")?.optString("type").orEmpty().ifEmpty { "Other" }
            counter[type] = (counter[type] ?: 0) + 1
        }
        return counter.entries.sortedByDescending { it.value }
            .joinToString(",") { "${it.key}=${it.value}" }
    }

    internal fun networkEventCount(messages: List<String>): Int {
        var n = 0
        for (msg in messages) {
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optString("method").startsWith("Network.")) n++
        }
        return n
    }

    internal fun networkRequests(messages: List<String>, limit: Int = NET_LIMIT,
                                 onDrop: ((String) -> Unit)? = null): List<Map<String, Any?>> {
        val sent = LinkedHashMap<String, MutableMap<String, Any?>>()
        for (msg in messages) {
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            val params = o.optJSONObject("params") ?: continue
            when (o.optString("method")) {
                "Network.requestWillBeSent" -> {
                    val req = params.optJSONObject("request") ?: continue
                    val id = params.optString("requestId")
                    if (id.isEmpty() || sent.containsKey(id)) continue
                    // **只留 XHR / Fetch**：文档 / 图片 / 脚本不是「接口」，留着只会把上限挤掉
                    val type = params.optString("type")
                    if (type != "XHR" && type != "Fetch") continue
                    if (sent.size >= limit) {
                        onDrop?.invoke("limit")
                        continue
                    }
                    val hdr = req.optJSONObject("headers")
                    val headers = LinkedHashMap<String, String>()
                    if (hdr != null) {
                        for (k in hdr.keys()) headers[k] = hdr.optString(k, "")
                    }
                    val item = mutableMapOf<String, Any?>(
                        "requestId" to id,
                        "url" to req.optString("url"),
                        "method" to req.optString("method", "GET"),
                        "post_data" to req.optString("postData", ""),
                        "headers" to headers,
                        "status" to 0,
                        "mime" to "",
                    )
                    sent[id] = item
                }
                "Network.responseReceived" -> {
                    val id = params.optString("requestId")
                    val item = sent[id] ?: continue
                    val resp = params.optJSONObject("response") ?: continue
                    item["status"] = resp.optInt("status", 0)
                    item["mime"] = resp.optString("mimeType", "")
                }
            }
        }
        return sent.values.map { it as Map<String, Any?> }
    }

    /**
     * 取回上面挑出来的请求的响应体，附在 `body` 字段上（只取文本类，有上界）。
     *
     * `Network.getResponseBody` 必须在响应还在内存里时问（页面导航 / 清缓存之后就没了），
     * 所以这一步紧跟在渲染之后做。
     */
    internal data class NetworkCapture(val entries: List<Map<String, Any?>>, val drops: String)

    internal fun networkDropReason(status: Int, mime: String): String? = when {
        status !in 200..399 -> "status"
        NET_MIME_OK.none { mime.lowercase().contains(it) } -> "mime"
        else -> null
    }

    private fun collectNetwork(ws: WebSocket, messages: List<String>,
                               inbox: LinkedBlockingQueue<String>,
                               timeoutMs: Long): NetworkCapture {
        val out = mutableListOf<Map<String, Any?>>()
        val drops = LinkedHashMap<String, Int>()
        fun drop(reason: String) { drops[reason] = (drops[reason] ?: 0) + 1 }
        var id = 700
        for (item in networkRequests(messages, onDrop = ::drop)) {
            val mime = item["mime"] as? String ?: ""
            val status = (item["status"] as? Int) ?: 0
            val dropReason = networkDropReason(status, mime)
            if (dropReason != null) {
                drop(dropReason)
                continue
            }
            val rid = item["requestId"] as? String ?: continue
            val got = runCatching {
                evalJson(ws, id++, "Network.getResponseBody",
                         JSONObject().put("requestId", rid), inbox, timeoutMs)
            }.getOrNull()
            if (got == null) {
                drop("response_body")
                continue
            }
            val raw = got.optString("body", "")
            val encoded = got.optBoolean("base64Encoded", false)
            val text = if (encoded) {
                try {
                    String(java.util.Base64.getDecoder().decode(raw), Charsets.UTF_8)
                } catch (_: IllegalArgumentException) {
                    drop("body_decode")
                    continue
                }
            } else raw
            if (text.isEmpty()) {
                drop("empty_body")
                continue
            }
            val row = LinkedHashMap<String, Any?>()
            for ((k, v) in item) if (k != "requestId") row[k] = v
            row["body"] = text.take(NET_BODY_LIMIT)
            row["truncated"] = text.length > NET_BODY_LIMIT
            out.add(row)
        }
        return NetworkCapture(out, drops.entries.joinToString(",") { "${it.key}=${it.value}" })
    }

    /** 发一条 CDP 命令并取回它的 `result` 对象（抓包用：`Network.getResponseBody`）。 */
    private fun evalJson(ws: WebSocket, id: Int, method: String, params: JSONObject,
                         inbox: LinkedBlockingQueue<String>, timeoutMs: Long): JSONObject? {
        ws.send(JSONObject().put("id", id).put("method", method).put("params", params).toString())
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val msg = inbox.poll(200, TimeUnit.MILLISECONDS) ?: continue
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optInt("id", -1) != id) continue
            return o.optJSONObject("result")
        }
        return null
    }

    /**
     * 交回来的**不是站点、而是浏览器自己那张错误页**吗（连不上 / 被重置 / DNS 失败）。
     *
     * 实测（2026-09-22）：`www.banxia.cc` 有一回返回的是 Edge 的「无法访问此页面」
     * （**317642 字节**，标题就是域名，一个反爬词都没有）——只按词表判会把它当成站点，
     * 于是下游拿它的 DOM 去配规则（选得中、选中的是错误页）。判据是**结构性的**，两条：
     * 落地地址变成 `chrome-error://…`（Chromium 错误页的地址），或 DOM 里出现
     * `main-frame-error`（错误页自己的容器 id）。**都不依赖语言**（错误页文案会本地化）。
     */
    internal fun isBrowserError(finalUrl: String, html: String): Boolean {
        if (finalUrl.trim().startsWith("chrome-error")) return true
        return html.contains("main-frame-error")
    }

    /** 顺便把整段渲染也锁起来（页签是共享资源）。 */
    fun renderSerial(session: Session, url: String, timeoutMs: Long = 30000,
                     waitAfterLoadMs: Long = 800,
                     js: String? = null,
                     jsRetryTimes: Int = 0,
                     jsRetryIntervalMs: Long = 1000,
                     content: String? = null,
                     sourceRegex: String? = null,
                     overrideUrlRegex: String? = null,
                     runtimeProbe: Boolean = false): Result =
        synchronized(renderLock) {
            render(session, url, timeoutMs, waitAfterLoadMs, js, jsRetryTimes, jsRetryIntervalMs,
                   content = content, sourceRegex = sourceRegex, overrideUrlRegex = overrideUrlRegex,
                   runtimeProbe = runtimeProbe)
        }

    /**
     * 渲染**我们自己给的 HTML**（上游 `loadData` / `loadDataWithBaseURL` 的对应物）：
     * `baseUrl` 空 = 无 baseUrl 的本地文档；非空 = 帧地址与来源都是它，且**不发真实请求**。
     */
    fun renderContent(session: Session, html: String, baseUrl: String? = null,
                      timeoutMs: Long = 30000, waitAfterLoadMs: Long = 800,
                      js: String? = null, jsRetryTimes: Int = 0,
                      jsRetryIntervalMs: Long = 1000,
                      sourceRegex: String? = null,
                      overrideUrlRegex: String? = null,
                      runtimeProbe: Boolean = false): Result =
        renderSerial(session, baseUrl?.trim().orEmpty(), timeoutMs, waitAfterLoadMs, js,
                     jsRetryTimes, jsRetryIntervalMs, content = html,
                     sourceRegex = sourceRegex, overrideUrlRegex = overrideUrlRegex,
                     runtimeProbe = runtimeProbe)

    /**
     * 读浏览器 profile 里**这个 URL 适用的 cookie**（CDP `Network.getCookies`）。
     *
     * 为什么走 CDP 而不是在页面里读 `document.cookie`：**HttpOnly 的 cookie 只有 CDP 看得到**，
     * 而登录态大多正是 HttpOnly（实测 8 条里 BAIDUID 这类都在）。
     *
     * 实测（2026-09-20，`BrowserCookieProbeTest`）：**不需要先导航、也不需要开 `Network`
     * 域**，直接问就是 profile 的 cookie 库——于是「预热登录一次、之后按 URL 读」成立，
     * 批量校验不必为每条源渲染一遍。
     *
     * 返回 `(cookie 串, 原因)`：**空串 = 这个域没有 cookie**，与「读失败」分开报
     * （后者带 `cdp_error:` 前缀）。调用方据此决定注入还是跳过——不静默。
     *
     * **不进 [renderLock]**：这是只读查询，CDP 支持多客户端；把它排在渲染后面只会让批量
     * 的每条源都去等渲染。
     */
    fun cookies(session: Session, url: String, timeoutMs: Long = 5000): Pair<String, String> {
        if (url.isBlank()) return "" to "no_url"
        val page = pageTarget(session) ?: return "" to "cdp_error: 没有可用的页签"
        val wsUrl = page.optString("webSocketDebuggerUrl")
        if (wsUrl.isEmpty()) return "" to "cdp_error: 页签没有调试地址"
        val inbox = LinkedBlockingQueue<String>()
        val ws: WebSocket = wsClient.newWebSocket(
            Request.Builder().url(wsUrl).build(),
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) { inbox.offer(text) }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    inbox.offer("""{"__error":"${t::class.simpleName}: ${t.message}"}""")
                }
            })
        return try {
            val params = JSONObject().put("urls", org.json.JSONArray().put(url))
            ws.send(JSONObject().put("id", 1).put("method", "Network.getCookies")
                .put("params", params).toString())
            val deadline = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < deadline) {
                val text = inbox.poll(300, TimeUnit.MILLISECONDS) ?: continue
                val o = runCatching { JSONObject(text) }.getOrNull() ?: continue
                if (o.optInt("id", -1) != 1) continue
                o.optJSONObject("error")?.let { return "" to "cdp_error: ${it.optString("message")}" }
                val arr = o.optJSONObject("result")?.optJSONArray("cookies")
                    ?: return "" to "cdp_error: 应答里没有 cookies"
                val parts = (0 until arr.length()).mapNotNull { i ->
                    val c = arr.optJSONObject(i) ?: return@mapNotNull null
                    val name = c.optString("name")
                    if (name.isEmpty()) null else "$name=${c.optString("value")}"
                }
                return parts.joinToString("; ") to ""
            }
            "" to "cdp_error: ${timeoutMs}ms 内没有应答"
        } finally {
            runCatching { ws.close(1000, "done") }
        }
    }

    /** 取文档里第一个 `type == "page"` 的页签。 */
    private fun pageTarget(session: Session): JSONObject? {
        val list = httpGet("http://127.0.0.1:${session.port}/json/list") ?: return null
        val arr = runCatching { org.json.JSONArray(list) }.getOrNull() ?: return null
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            if (o.optString("type") == "page") return o
        }
        return null
    }

    /**
     * 从 `Page.navigate` 的应答里取**失败原因**；返回 null = 导航被受理、可以等 load 事件。
     *
     * 只判**命令级错误**（CDP 应答里的 `error`）。加载期失败（DNS / 连接拒绝）不算：
     * Chromium 会自己渲染错误页并照常发 load 事件，那种交回错误页 DOM、由「不是站点」
     * 的判据处置（实测 2026-09-22：错误页 317KB 照样取回）。**别把 result.errorText
     * 也判进来**——ERR_ABORTED 那类会误杀「马上被 JS 重定向」的正常页。
     */
    internal fun navigationFailure(navResponse: JSONObject?): String? {
        if (navResponse == null) return "Page.navigate 无响应"
        val error = navResponse.optJSONObject("error") ?: return null
        return error.optString("message").ifBlank { "被 CDP 拒绝" }
    }

    /** 发一条命令并按 id 等它的**应答对象**；超时/无应答返回 null。其余消息照旧留在队列里。 */
    private fun sendForResult(ws: WebSocket, id: Int, method: String, params: JSONObject?,
                              inbox: LinkedBlockingQueue<String>, timeoutMs: Long): JSONObject? {
        val obj = JSONObject().put("id", id).put("method", method)
        if (params != null) obj.put("params", params)
        ws.send(obj.toString())
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val msg = inbox.poll(200, TimeUnit.MILLISECONDS) ?: continue
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optInt("id", -1) == id) return o
        }
        return null
    }

    private fun send(ws: WebSocket, id: Int, method: String, params: JSONObject?,
                     inbox: LinkedBlockingQueue<String>, timeoutMs: Long): Boolean {
        return sendForResult(ws, id, method, params, inbox, timeoutMs)?.has("error") == false
    }

    private fun awaitEvent(inbox: LinkedBlockingQueue<String>, names: Set<String>,
                           timeoutMs: Long): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val msg = inbox.poll(200, TimeUnit.MILLISECONDS) ?: continue
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (names.contains(o.optString("method"))) return true
        }
        return false
    }

    /**
     * 发一条命令**不等应答**。
     *
     * 为什么需要它：`Page.navigate` 在请求被 `Fetch` 暂停时，**应答会一直等到那条请求被满足**
     * ——先等应答再 fulfill 是死锁（实测 2026-10-09：等满 60s，报
     * `navigation_failed: Page.navigate 无响应`）。命令级错误事后再从 `tapped` 里核。
     */
    private fun sendNoWait(ws: WebSocket, id: Int, method: String, params: JSONObject?) {
        val obj = JSONObject().put("id", id).put("method", method)
        if (params != null) obj.put("params", params)
        ws.send(obj.toString())
    }

    /** 从全量副本里取某条命令的应答（`id` 匹配）。 */
    private fun findResponse(messages: List<String>, id: Int): JSONObject? =
        messages.asSequence()
            .mapNotNull { runCatching { JSONObject(it) }.getOrNull() }
            .firstOrNull { it.optInt("id", -1) == id }

    /** 嗅探用的请求上限：只留 URL 与类型，比 L4 材料那条（`NET_LIMIT`）宽得多。 */
    internal const val NET_SNIFF_LIMIT = 500

    /** 一页发出过的请求（只留 URL 与类型），**按时间顺序**。 */
    internal data class RequestLine(val url: String, val type: String)

    /** 取请求序列；返回值第二项 = 因上界被丢掉的条数（不许静默，命中可能正落在被丢的那段）。 */
    internal fun requestLines(messages: List<String>, limit: Int = NET_SNIFF_LIMIT):
        Pair<List<RequestLine>, Int> {
        val out = ArrayList<RequestLine>()
        var dropped = 0
        for (msg in messages) {
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optString("method") != "Network.requestWillBeSent") continue
            val p = o.optJSONObject("params") ?: continue
            val req = p.optJSONObject("request") ?: continue
            if (out.size >= limit) {
                dropped++
                continue
            }
            out.add(RequestLine(req.optString("url"), p.optString("type")))
        }
        return out to dropped
    }

    /**
     * 第一个命中的地址；没有命中返回 null。
     *
     * 判据照上游两个回调：`overrideUrlRegex` 只看**导航**（`shouldOverrideUrlLoading`，上游
     * `StrResponse(url!!, requestUrl)`），`sourceRegex` 看**任何资源**（`onLoadResource`）；
     * 按时间顺序，先命中先算。**全串匹配**（Kotlin `matches`），与上游 `it.toRegex()` +
     * `requestUrl.matches(...)` 一致，不是 `find`。
     *
     * `navigationAllowed = false`（正在渲染我们自己给的那份 HTML）时跳过导航判据：那种形态
     * 上游走 `loadDataWithBaseURL`，**不会**触发 `shouldOverrideUrlLoading`，我们那次合成
     * 导航请求若参与判定就是假命中。
     */
    internal fun sniffHit(lines: List<RequestLine>, sourceRegex: Regex?, overrideUrlRegex: Regex?,
                          navigationAllowed: Boolean): String? {
        for (line in lines) {
            if (line.type == "Document" && navigationAllowed && overrideUrlRegex != null
                && overrideUrlRegex.matches(line.url)) {
                return line.url
            }
            if (sourceRegex != null && sourceRegex.matches(line.url)) return line.url
        }
        return null
    }

    /**
     * 在**全量消息副本**里找一条事件。
     *
     * 为什么不从队列里等：`sendForResult` 等自己的应答时会把**不匹配的消息直接丢掉**，
     * 而 `Fetch.requestPaused` 往往比 `Page.navigate` 的应答先到——从队列里等就永远等不到
     * （实测 2026-10-09：`content_fulfill_timeout: 60000ms 内没等到导航请求`）。
     * `tapped` 抄的是每一条流过的消息，不受这个消费顺序影响。
     */
    private fun findEvent(messages: List<String>, method: String,
                          match: (JSONObject) -> Boolean): JSONObject? {
        for (msg in messages) {
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optString("method") != method) continue
            val p = o.optJSONObject("params") ?: continue
            if (match(p)) return o
        }
        return null
    }

    /** `Runtime.evaluate` 一个表达式，取回字符串结果。 */
    private fun eval(ws: WebSocket, id: Int, expr: String,
                     inbox: LinkedBlockingQueue<String>, timeoutMs: Long): String? {
        val params = JSONObject().put("expression", expr).put("returnByValue", true)
        val obj = JSONObject().put("id", id).put("method", "Runtime.evaluate")
            .put("params", params)
        ws.send(obj.toString())
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val msg = inbox.poll(200, TimeUnit.MILLISECONDS) ?: continue
            val o = runCatching { JSONObject(msg) }.getOrNull() ?: continue
            if (o.optInt("id", -1) != id) continue
            val result = o.optJSONObject("result") ?: return null
            val value = result.opt("result")
            return if (value is JSONObject && value.has("value")) value.get("value") as? String
            else null
        }
        return null
    }
}
