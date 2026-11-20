package io.legado.app.service

import io.legado.app.data.entities.BookSource
import io.legado.app.data.entities.SearchBook
import io.legado.app.help.http.StrResponse
import io.legado.app.model.analyzeRule.AnalyzeUrl
import io.legado.app.model.analyzeRule.RuleData
import io.legado.app.model.webBook.BookList
import kotlinx.coroutines.currentCoroutineContext

/**
 * 搜索请求 + **同一次请求的响应**一起返回。
 *
 * `WebBook.searchBookAwait` 只回书籍列表；失败后要判「登录墙/反爬/空壳」时，
 * 只能再发一次请求拿页面——两次请求可能落在不同状态上，判据就不可信。
 * 这里照抄 `WebBook.searchBookAwait` 的解析链，但把 `StrResponse` 留在返回体里，
 * 让判定只使用**产生这次空结果的那份响应**。
 */
object SearchAttempt {

    data class Outcome(
        val books: ArrayList<SearchBook>,
        val response: StrResponse,
    )

    /** 登录墙有正面证据时的分类结果；`state` 直接对应 checks 的状态名。 */
    data class Verdict(
        val state: String,
        val reason: String,
        val marker: String = "",
    )

    suspend fun search(source: BookSource, key: String): Outcome {
        val ruleData = RuleData()
        val analyzeUrl = AnalyzeUrl(
            mUrl = source.searchUrl.orEmpty(),
            key = key,
            page = 1,
            baseUrl = source.bookSourceUrl,
            source = source,
            ruleData = ruleData,
            coroutineContext = currentCoroutineContext(),
        )
        var response = analyzeUrl.getStrResponseAwait()
        source.loginCheckJs?.let { checkJs ->
            if (checkJs.isNotBlank()) {
                response = analyzeUrl.evalJS(checkJs, response) as StrResponse
            }
        }
        val books = BookList.analyzeBookList(
            bookSource = source,
            ruleData = ruleData,
            analyzeUrl = analyzeUrl,
            baseUrl = response.url,
            body = response.body,
            isSearch = true,
            isRedirect = response.raw.priorResponse?.isRedirect == true,
        )
        return Outcome(books, response)
    }

    /**
     * 搜索为空时**只根据本次响应**分类。
     *
     * `login_wall` 是正面证据：200 + 登录词 + 源本身有登录入口/cookieJar。
     * 149 字节的 JS 跳转壳、HTTP 非 200、或没有登录词，都只能是 `unstable` /
     * `no_result`——不能把一次搬运失败写成「需登录」。
     */
    fun classifyEmpty(source: BookSource, response: StrResponse): Verdict {
        val body = response.body.orEmpty()
        val login = SourceCookies.loginMarkerOf(body)
        val antiBot = SourceCookies.antiBotMarkerOf(body)
        val status = response.code()
        val redirected = response.raw.priorResponse?.isRedirect == true
        val shell = body.length < 1000 && body.contains("window.location", ignoreCase = true)

        if (antiBot.isNotEmpty()) {
            return Verdict(
                "human_check",
                "搜索为空，响应是反爬/验证页（出现「$antiBot」）→ 本机过不去，需人工过一次验证",
                antiBot,
            )
        }
        val mayLogin = !source.loginUrl.isNullOrBlank() || !source.loginUi.isNullOrBlank() ||
            source.enabledCookieJar == true
        if (status == 200 && login.isNotEmpty() && mayLogin && !shell) {
            return Verdict(
                "login_wall",
                "搜索为空，本次搜索页出现「$login」→ 需登录",
                login,
            )
        }
        if (status != 200) {
            return Verdict(
                "unstable",
                "搜索为空，但本次响应 HTTP $status，不能判登录墙；稍后复验",
            )
        }
        if (shell) {
            return Verdict(
                "unstable",
                "搜索为空，响应是 ${body.length} 字节的 JS 跳转壳（redirect=$redirected），未得到实际页面；稍后复验",
            )
        }
        return Verdict("no_result", "搜索成功但无结果")
    }
}
