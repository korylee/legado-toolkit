# AGENTS.md

本仓库是一个 Legado（阅读）书源管理工具链。给 agent 的核心约定如下。

## 硬性约定

1. **运行时数据都在 `data/`，不进版本库**（已 gitignore）。**管理库
   `data/sources.sqlite3` 是唯一事实库**（用 `Store.backup()` 备份）；给 Legado 的
   JSON 只是 `Store.export_json()` 生成的交付格式，不要当作事实来源。
   参数文件在 `data/app_probe/args.properties`（`core.paths.ARGS_PARTS`）；拉起
   Gradle 时用 `LEGADO_APPSERVICE_ARGS` 传绝对路径（不能依赖 CWD）。
3. **验证不接受模型自证，AI 只负责提议**：校验与生成验证由**本机引擎**
   （App 真源码）完成。AI 提议的候选**不做本地判定**：免费的初筛只拿候选自己
   报的样本与引擎实测值比对（`core/repair/suggest.preselect`，不跑规则、不调模型），
   能不能用一律由引擎验收。不接受「模型说通过」作为验收依据。
4. **不支持的规则语法要显式返回原因**，不能静默返回空——
   否则会把「无法验证」误判成「规则失效」。
   **同一条也管「原因被上层压掉」**：产生了原因却在中途被换成一句笼统文案
   （快速生成那条链曾把 8 种失败压成「生成失败」）、
   或者返回体里带着 `error` 而界面只显示状态名——那同样是静默失败，
   用户看到的仍然只有「工具坏了」。判据：**原因要能一路走到用户眼前**。
5. **URL 一律先规范化再用作 key**（`core/loader._normalize_url`）。
   这是迁移时踩过的真 bug：存了原始 URL 的源关联不上校验记录。
   跨表/跨库关联（如 `checks_map()` 与 `BookSourceRecord.url`）**两侧都要归一**。
   **前端也算一侧**：`GET /api/sources` 的 `source_url` 是库里归一化过的，而
   `result_json.items[].url` 来自 `build_record` 的**原文**——下游（就地回填、
   跳转、匹配）拿它当 key 时必须先归一，否则一条都对不上，且**不报错**。
5b. **结论行的版本轴**：每条校验结论带 `v`（`core/jvm_health.CACHE_VERSION`，由
   `core/jvm_health` 落库时写入）。判定口径一变——新增影响结论的探测维度，或
   `probe_depth`（`core/settings_store.PROBE_DEPTHS`，一根四档）的**编号含义**平移——
   必须 bump 一版：库里新旧口径的结论行长存（每源留最近一条），没有版本轴就分不出
   哪行是哪个口径判的，界面上看着一切正常。`checks.search_probed` 是先例：那根轴
   记的是「这一轮实际跑没跑搜索」。
10. **文档默认不收：一处写，别处只留指针。**
   | 性质 | 去哪 | 判据 |
   | :--- | :--- | :--- |
   | 一句话能说成规矩、违反有代价 | 本文件 | 「必须遵守」 |
   | 使用者需要知道 | `README.md` | 「他会碰到」 |
   | 还没做 | `TODO.md` | 「待办」 |
   | 症状、根因、当时的误判 | `git log` | 「想知道为什么」 |

   - 先答「不写它，下一个 agent 会做错哪一步」，答不出具体的错就不写。三条不收：
     ① 第一次不收（踩的坑先写提交信息，第二次才立规矩）；② 读得出来的不收
     （接口/字段/枚举/参数只写符号名）；③ 有保质期的不收（进度/计数/「尚未支持」→
     TODO，误判经过 → `git log`）。
   - 理由随提交信息走（`git log`/`git blame`），不两处写；**TODO 完成即删**，不追加历史。
   - 不往 README 塞坑。README 只写「是什么/怎么装/怎么用 + 接口配置 reference」；
     枚举与默认值给 `core/` 符号名，不抄值。
   - 引用只写符号名或仓库相对路径，不写 `文件:行号`/「相关文件」清单；指上游标 `上游:`。
     **定期直接删、不设闸门**：判据是「没有它会不会做错」。
11. **判定逻辑里不能放「我们自己写进去的结论」当输入。**
    `organizer` 按 `bookSourceType` 生成分组标签；凡是把分组当特征文本读的判据，
    都会「类型错 → 分组写成 📖小说 → 判据读到小说字样 → 再判成小说」——
    **错的标签自我固化，永远纠正不过来**。
    凡是「A 的输出被写回 A 的输入」，先问这个字段是**原始观测**还是**我们的结论**。
    判据要经得起一句反问：**把派生字段全清掉，结论还成立吗？**
    派生字段的候选：分组、缓存、指纹、报表、质量标签。
12. **读一个字段之前，先确认它真的存在。**
    `ruleContent.image` 是个**不存在的字段**（Legado 的 `ContentRule` 里没有），
    读它恒为空 → 那段「有图片规则就 +3 分」的逻辑**从未执行过**。
    危险不在算错（它算不出错），在于**读起来像一个存在的信号**——有人会照它去调权重。
    判一段代码死没死，**别靠读，去数**；删死分支时**必须同时处理那条钉着旧行为的
    断言**，否则死代码看起来是活的。反方向同一条：**判据读不到的地方别当成事实**
    （读不到材料 ≠ 材料里没有）。
13. **能由配置推导的状态，不要让用户手工维护。**
    `enabledExplore` 是个开关，而「有没有配发现规则」是**算得出来的**——实测它与配置
    大面积漂移（开着却没配置 → App 的发现页里是死项；有配置却关着 → 功能被静默关掉）。
    同类还有：调试要求手填本来能从 `exploreUrl` 取的下游
    URL、就地回填导致的筛选项/排序过期。
    **手工维护的状态一定会漂。算得出的一律推导，算不出的才让用户填。**

15. **弹窗/抽屉内部结构的样式，只能写在 scoped 之外。**
    el-dialog / el-drawer 是 **teleport 到 body** 的，组件内的 scoped 样式（含
    `:deep()`）**够不到**它内部，写了不生效也不报错。写法是组件里单开一个**不带
    scoped** 的 `<style>` 块、用 class 前缀限定；只有跨组件共用的才放
    `frontend/src/styles.css`。

17. **状态词表改名必须配一次存量换词迁移**：`sources.group_name` 存的是当时的词，
    映射表 `core/tags.py::RETIRED_STATUS_TAG_RENAMES` 与旧分组回读共用一份。
    **换名 ≠ 重算**（不调 `rebuild_system_tags()`，会抹掉未校验源的导入态）；
    合并判据是下一步动作是否相同，不是名字像；兜底档名必须是否定式。版本轴见 #5b。

20. **规则产出的 URL 发请求前必须剥尾部 `,{json}` 选项**（`core.urls.rule_url`：先
    `split_url_options` 再 `abs_url`）。选项是 App 才懂的（`webView`/`method`/`body`），带上必 404
    （实测同址带选项 404、剥掉 200）。危险在归因说反——`_probe_content` 写「正文请求失败」
    像源坏了，其实是我们拼错地址。凡是「规则→地址→发请求」的调用点都要走它（bookUrl/tocUrl/chapterUrl 都在内）。

21. **取值规则末段是「属性名或取值动作」，不是选择器。**
    `getResultList` → `getResultLast`：除 `text`/`textNodes`/`ownText`/`html`/`all` 外
    **一律取属性**。`title`/`style`/`label` 既是标签名又是常见属性名，按标签判 → 恒取空。
    **列表规则相反**：`getElements` 把每个 `@` 段都当选择器（`class.list@tag.a` 仍是选择器）。
    反过来，用 `getElements` 跑取值规则（末段是动作/属性）恒取空、带 `##` 会抛
    `SelectorParseException`——要那块 DOM 得先按末段判掉五个动作词（属性名/标签名同形，不许猜）。

22. **跨语言结论（Kotlin ⇄ Python）：编码只有一处，对端入口要有闸。**
    - 编码器**只写一遍**（`ServiceJson.kt`）：两处各写必在不报错那支分叉（`null` 被写成字符串
      `"null"` → 列表页整页 500 且无日志）。**改编码器/取值规则前先问「另一份在哪」。**
    - 对端入口**显式类型闸门**：`_jvm_field` 类型不符降级 `None` 并打日志，不许静默。
    - **不联网的钉子**：两侧各一条形状测试（`ServiceJsonTest` / `ListFillTypeGateTests`）。
    - **防御写在边界，不写在显示层**（前端把错洗成「未验证」＝藏错）。
    - **跨语言复制的词表/常量**要有逐词比对契约测试（`TestLoginMarkerParity`）；漂了不报错，
      是同一页面判出不同结论。

## 上游 App 源码（查证用）

代码注释里大量 `Xxx.kt:行号` 指向「阅读」App 的源码。本地在
`D:\Documents\GitHub\legado-with-MD3`——**不是本仓库的依赖**，只在查证时读它。

查的时候**认符号不认行号**：行号会随上游改动漂移，注释里通常同时给了函数名 /
异常名 / 注解 / 代码原文，用那个搜更可靠。引用前先确认该仓库当前版本。

| 要查什么 | 去哪（前缀 `app/src/main/java/io/legado/app/`）|
| :--- | :--- |
| 调试链路分派、`key` 形态 | `model/Debug.kt` |
| 规则解析（CSS / JSON / JS） | `model/analyzeRule/AnalyzeRule.kt` |
| URL 与 webView 处理 | `model/analyzeRule/AnalyzeUrl.kt` |
| 书源类型定义 | `constant/BookSourceType.kt` |
| 正文抓取与分页 | `help/book/BookContent.kt` |
| 校验口径 | `data/repository/BookSourceCheckRepository.kt` |
| 书源表结构 | `data/dao/BookSourceDao.kt` |
| Web 服务 HTTP 接口 | `web/KtorServer.kt`、`api/controller/BookSourceController.kt` |
| 调试 WebSocket | `web/socket/BookSourceDebugWebSocket.kt` |

## 技能文档（先读哪个）

写/改书源规则前先读 `skills/legado-book-source/SKILL.md`——工作流、规则模板、
坑表、语法边界（本工具只判 Default 简写，其它族交引擎）都在那里；
它引用的上游源码就是上表那几份。别在别处再抄一份规则语法。
