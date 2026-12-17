# AGENTS.md

本仓库是一个 Legado（阅读）书源管理工具链。给 agent 的核心约定如下。

## 硬性约定

1. **运行时数据都在 `data/`，不进版本库**（已 gitignore）。
   **管理库 `data/sources.sqlite3` 是唯一事实库，请单独备份**（`Store.backup()` 现成）。
   **启动器的参数文件也在 `data/`**（`data/app_probe/args.properties`，见
   `core.paths.ARGS_PARTS`）：批量校验/调试每次都重写它，拉起 Gradle 时用
   `LEGADO_APPSERVICE_ARGS` 把绝对路径交过去（`legado-gradle.bat` 会 `pushd` 进 App
   仓库，测试 JVM 的 CWD 是别人的目录，「相对 CWD 找」不成立）。
   `appservice/args.properties` 那条 ignore 只服务手工场景（启动器的第 2 候选）。
2. **SQLite 是管理库，JSON 是交付格式**。给 Legado 的 JSON 由
   `Store.export_json()` 生成，不要把 JSON 当作唯一事实来源。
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
7. **系统标签枚举只在后端定义**（`core/tags.py`、`core/models.py`），
   前端经 `GET /api/sources/tags/meta` 获取，不得再硬编码一份。
   两边各存一份必然漂移。调 `splitSystemUser()` **之前必须先 `await ensureTagMeta()`**：
   拆分结果是存下来的快照，枚举没到位就拆会把系统标签存成用户标签且不再纠正。
   （**改词表**比改这份下发更麻烦：存量 `group_name` 里存的是当时的词，见 #17。）
8. **校验参数的默认值与取值范围只在 `core/settings_store.py` 定义**
   （`DEFAULTS` / `LIMITS` / `PROBE_DEPTHS`）。前端经 `GET /api/settings` 拿值、
   拿 `limits` 渲染上下界，不得再硬编码一份。这种漂移靠「对齐数字」修不掉，
   只能靠**把数字从调用点删掉**。
9. **`sources.source_url` 唯一性只在「在用」行（`idx_sources_live_url ... WHERE deleted_at=''`），不加回 `UNIQUE`。**
   全表唯一会让「删旧+导新」撞回收站那行被判冲突（更新/清空/重来三条路全堵死）。
   在用每 URL 至多一行必须保住：App 用 `@Insert(REPLACE)`、键 `bookSourceUrl`，两条同 URL
   导出只留最后一条、另一条静默消失。回收站可留同 URL 多版本。
10. **文档也只有一个事实来源：一处写，别处只留指针。**
   | 性质 | 去哪 | 判据 |
   | :--- | :--- | :--- |
   | 一句话能说成规矩、违反有代价 | 本文件 | 「必须遵守」 |
   | 使用者需要知道 | `README.md` | 「他会碰到」 |
   | 还没做 | `TODO.md` | 「待办」 |
   | 症状、根因、当时的误判 | `git log` | 「想知道为什么」 |

   - 理由随提交信息走（`git log`/`git blame`），不两处写；**TODO 完成即删**，不追加历史。
   - 不往 README 塞坑。README 只写「是什么/怎么装/怎么用 + 接口配置 reference」；
     枚举与默认值给 `core/` 符号名，不抄值。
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

14. **变异窗口内绝不 `git add`。** 本仓库的测试惯例是变异验证（临时把源码改坏 →
    跑全量 → 确认变红 → 还原）。变异态只存活几秒，而 `git add` 抓的是**磁盘当时的内容**
    ——本仓库真的发生过一次：HEAD 上出现一个自相矛盾的提交（源码写着 `"detail"`，
    同一个提交里的测试断言它必须是 `"explore"`）。变异前先把当前状态提交成 WIP，
    或用 `git worktree` 隔离出干净副本；**变异窗口内不做任何 git 操作**。
    另：分支内容用 cherry-pick / 重做摘进主干后**立刻删掉那个分支**——它的提交不在历史里
    （`merge-base --is-ancestor` 为假），再 merge 会把落主干时的适配顶回去。
15. **弹窗/抽屉内部结构的样式，只能写在 scoped 之外。**
    el-dialog / el-drawer 是 **teleport 到 body** 的，组件内的 scoped 样式
    **够不到**它内部——写了不生效，而且不报错；**`:deep()` 也救不回来**：那个带前缀
    class 的元素身上根本没有 `data-v-*`。写法是组件里单开一个**不带 scoped** 的
    `<style>` 块、用 class 前缀限定；**只有跨组件共用的才上全局**
    `frontend/src/styles.css`（`.dot` 系列就是共用才上去的），单组件自己的规则别丢进去。

16. **界面由后端托管在 `/`**（`backend/app.py` 末尾把 `frontend/dist` 挂成静态目录，
    目录不存在时不挂并打提示）。所以**新增路由/中间件必须写在那个挂载之前**，
    否则会被静态托管吃掉。改了前端要重新 `cd frontend && pnpm build`
    （后端启动会提示 dist 落后于源码）；`pnpm dev` 的 5173 + 代理仍是开发态。

17. **状态词表改名必须配一次存量换词迁移——`sources.group_name` 存的是「当时的那个词」。**
    前端 `splitSystemUser` 认不出旧词时**降级成用户标签**（不是显示原样），映射表
    `core/tags.py::RETIRED_STATUS_TAG_RENAMES` 与旧分组回读共用一份。
    - **换名 ≠ 重算**：不调 `rebuild_system_tags()`——它按 `checks` 推导，「从未校验」的源
      会被压成「待验证」抹掉导入态。换名只换词（锁定行也照换）；重建时跳过锁定行。
    - **合并判据**：下一步动作是否相同（删/修/重测/翻墙/人工过验证），不是名字像。版本轴见 #5b。
    - **兜底档名必须否定式**（「异常」会把没发过请求的新源标坏）。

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

23. **长期文档默认不收**：先答「不写它，下一个 agent 会做错哪一步」，答不出具体的错就不写。
    三条不收：① 第一次不收（踩的坑先写提交信息，第二次才立规矩）；② 读得出来的不收（接口/字段/
    枚举/参数只写符号名）；③ 有保质期的不收（进度/计数/「尚未支持」→ TODO，误判经过 → `git log`）。
    落位见 #10；入库前要能指认它**替换或合并**了哪条旧内容。
    skills 与注释的判据：文档标题按症状写、每节末一行 `→`；注释删掉后下一个人还能否写出同一行——
    能写就是复述，删。**观察（实测某日期/某站）不进注释**：新注释不写，存量随改动顺手清。
    引用只写符号名或仓库相对路径，不写 `文件:行号`/「相关文件」清单；指上游标 `上游:`。
    **定期直接删、不设闸门**：判据是「没有它会不会做错」，删错＝重新踩一次，比每次多背一段腐烂便宜。

24. **「下一步做什么」只有一处判据（`core/agent_plan.py`），界面一次只说一条。**
    五格（要什么/有什么/缺什么/怎么改/取证补足）由它判、界面只渲染：① 缺口唯一（下一步动作
    不同的先做）；② 改源与引擎取证分栏，取证不占主动作位；③ 规则为空是全局前置，跑调试也
    读不出；④ 后端只出缺口码与动作种类（`core/agent_plan`/`core/agent_actions`），取词在消费侧
    （契约 `tests/test_agent_plan.py`）。判据分散＝同一件事说三遍、动作互相覆盖。
    `primary_action` 是界面唯一主动作（后端合并 fix / ai / probe / 阻塞原因），前端只渲染它。

25. **运行观测只有一条读法：状态与事件从一个生产者出，界面不许自己取数。**
    `GET /api/jobs/{id}/timeline`（拉）与 `/stream`（SSE）渲染**同一帧**；事件与失败是
    运行目录里的两本账（行号即游标），**成功清场只清执行产物、这两本账必须留**——删了它，
    跑成功的批就永远看不到时间线。任务行是唯一状态源（调试也进 jobs 表：进程内登记活不过
    一次刷新）；前端每个任务一条流，组件里不许再写取数定时器（本地时钟与断流兜底除外）。

26. **单测保护可观察行为，不按覆盖率扩张。** 复用现有测试文件，每个用例聚焦一个公共行为/契约、
    主路径与关键边界；不单测纯访问器/日志/配置/纯委托。Mock 只隔离网络/时间/随机数/文件系统等
    外部边界，优先真实领域对象。新增用例通常 ≤3、修 bug ≤1；超了说明独立风险。提交前删重复/脆弱/
    无断言/无关的测试。

27. **生成经验只有一处权威：`knowledge/lessons.json`（进版本库，改数据不改代码）。**
    字段与命中判据在 `core/repair/knowledge.py`，注入在 `suggest._sec_lessons`
    （marker 命中才给、重试轮不给）。
    - 每条**自足**：`tip`（给模型）/ `why`（没有它会在哪步做错，并附一句观察依据）/
      `status` / `retired_reason` 随条目一起存改；**不指向 commit 或外部文档**。
    - `scripts/distill_lessons.py` 从账本挖候选 → `knowledge/proposed/`（`status: proposed`），
      **人工审 + 引擎 A/B 后才手动移入** `lessons.json`，不自动生效（#3、#11）。
    - 新增经验只进本文件；`KNOWN_ENCODINGS` 存量不动。
28. **单段执行只有一份（`backend/jobs/stage_runner.run_stage`）。** 生成链与编辑页 AI 补全
    只定起跑顺序/地址；材料→补全→落规则→引擎复跑验收→重试→webView/请求头落源都走它。
    所有段必须 `_debug_once` + `segment_usable` 验收，`fill.verified` 不算通过；
    `replace_existing` 先清本段 `FIELD_RULE_PATH` 旧字段并继承旧 URL 选项；任务只收当前草稿源。
    AI 补全只有一个任务入口（`backend/jobs/stage_assistant_job.py`，`kind="stage_assistant"`）：
    补字段还是整段替换由后端按草稿与调试事实决定，结果体统一 `{ok, stage, reason, source?,
    changes[], fields[], attempts, budget}`，进度事件统一 `assistant.*`；前端不再分两条链。

29. **新书源壳只有一处构造（`core.build.new_source_shell`）：四组空规则 + 默认 `header`。**
    缺默认 header 时 App 与本地验收各补各的 UA，验收用的请求头不等于保存后发出去的；
    已有草稿重新生成规则以源壳打底再覆盖原字段，保留用户自己的 `header`。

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
