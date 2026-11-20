package io.legado.app.service

import io.legado.app.data.entities.BookSource
import io.legado.app.help.http.StrResponse
import org.junit.Assert.assertEquals
import org.junit.Test

/** 搜索失败分类：只用本次响应，不能把跳转壳判成登录墙。 */
class SearchAttemptTest {

    private fun source() = BookSource().apply {
        bookSourceUrl = "https://example.com"
        enabledCookieJar = true
    }

    @Test
    fun js_redirect_shell_is_unstable_not_login_wall() {
        val body = "<script>window.location.href='/search?key=x';</script>"
        val got = SearchAttempt.classifyEmpty(source(), StrResponse("https://example.com/search", body))
        assertEquals("unstable", got.state)
    }

    @Test
    fun normal_page_without_books_is_no_result() {
        val body = "<html><body>" + "无结果".repeat(300) + "</body></html>"
        val got = SearchAttempt.classifyEmpty(source(), StrResponse("https://example.com/search", body))
        assertEquals("no_result", got.state)
    }

    @Test
    fun login_marker_with_cookie_jar_is_login_wall() {
        val body = "<html><body><p>请登录后继续</p></body></html>"
        val got = SearchAttempt.classifyEmpty(source(), StrResponse("https://example.com/search", body))
        assertEquals("login_wall", got.state)
        assertEquals("请登录", got.marker)
    }

    @Test
    fun anti_bot_page_is_human_check() {
        val body = "<html><body>请输入验证码后继续</body></html>"
        val got = SearchAttempt.classifyEmpty(source(), StrResponse("https://example.com/search", body))
        assertEquals("human_check", got.state)
    }
}
