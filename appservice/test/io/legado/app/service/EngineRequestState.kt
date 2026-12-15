package io.legado.app.service

/**
 * 一次引擎请求（批量校验或单次调试）的共享运行态起点。
 *
 * ShadowBackstageWebView / ShadowSourceVerification 都是进程级静态状态，常驻 daemon 会
 * 跨请求保留；不清的话上一轮的计数、armed 标志和 lastMode 会冒充本轮结果。
 * 只在请求/批次入口调用一次，不要在并发源循环里调。
 */
object EngineRequestState {
    fun begin(timeoutSec: Long) {
        ShadowSourceVerification.budgetSec = timeoutSec
        ShadowBackstageWebView.reset()
        ShadowSourceVerification.reset()
    }
}
