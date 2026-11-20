# TODO

> **分工**：本文件只放**要做什么**（动作 + 够动手用的依据）；机制与理由不在这里复述，
> 要看就翻代码与 `git log`。**已完成的事项从这里删掉**（AGENTS #10）。
>
> **结构由机检守着**：五档状态、四段分区、必填字段、P0 上限四条在
> `tests/test_todo_structure.py`（跟全量测试一起跑）。手改本文件前先看它。
>
> **历史批次（S1–S4、文案批 1、S5-A 的 A1–A4）不在这里复述**——机制看代码，
> 细节看 `git log`。本文件只留：还没做的 + 动手前的判据。

条目格式：`### 条目：<ID> · <标题>`，随后是行首锚定的字段行（值可续行，续行缩进 2 空格）。
必填 `状态：` `依赖：` `优先级：` `背景：` `约束：` `验收：` `指针：`；`open` 另须
`子项：`，`blocked` 另须 `阻塞于：`。指针只接受**路径 / git commit**。

---

## 0 · 现在做

> 后续调试体验主线：“入口降噪 → 工作台闭环 → 证据前置 → 编辑能力合入 → DOM 意图化生成”。

---

## 1 · 排队

### 条目：next-content-webview · 正文分页要渲染时还没有落点
状态：todo
依赖：无
优先级：P2
背景：落 `webView` 的六条落点里，`ruleContent.nextContentUrl` 是唯一**故意没启用**的：
  落点表已有它（`core.autofill.STEP_URL_RULE`），但复核要「跑**产出那个地址**的那一步、
  解析产出里有 webView」，而引擎现在**不产出下一页地址**——`StructuredResult` 的正文段
  只有 `content` 这一项，分页地址没有观察位。没闸的改动不进源，所以先不落并如实说
  （`verify_webview` 会报「引擎现在不产出这一步的地址」）。
约束：启用它要先给引擎加观察位（正文段多输出 `getStringList(nextContentUrl, isUrl=true)`
  的结果），再用一个**分页正文且要渲染**的活源验一遍。别在没有观察位的情况下先落——
  那正是「复核空转」那一类错。
验收：分页 JS 源上，正文段落点复核通过（产出的下一页地址里解析出 webView）。
指针：core/autofill.py `STEP_URL_RULE`；backend/jobs/debug_materials.py `_VERIFY_TARGET`；appservice/test/io/legado/app/service/StructuredResult.kt

### 条目：material-json-live · JSON 材料要拿真实接口站验一遍
状态：todo
依赖：无
优先级：P2
背景：JSON 材料（`MATERIAL_JSON`）的链路已通：整页能解析成 JSON 就认作 `json_body`，
  `json_outline` 给出 `$.` 形状，提示词按材料分派写 JSONPath，`rule_shape` 认
  `$.` / `$[` / `@json:`，快验用 `@js:result` 当条目内探测规则（空 `item_rule` 的缺省
  `text` 对 JSON 恒空，那是 DOM 口径）。合成响应体上已实测：`book_list='$.data.list[*]'`
  能收下、`name` / `author` 给出正确的 `$.` 路径。**缺的是真实站点那一步**。
剩下一件事：拿一个活的接口站（`searchUrl` 指向 `/api/...`）走完 搜索 → 详情，
确认 AI 给的 JSONPath 落源后引擎 `structured.items` 真有值。
约束：**验收代码不该需要改动**——JSON 与 DOM 共用同一份 `structured` 判据。若真站点上
  发现要改验收，说明当初「拿引擎 structured 当判据」的前提有问题，那要先停下来说明。
验收：真实接口站的搜索段补全后 `verdict=pass` 且 `structured.items` 非空。
指针：core/jvm_debug.py `MATERIAL_JSON`；core/repair/evidence.py `json_outline`；core/rule_try.py `rule_shape`

### 条目：jvm-range-disabled-source · 校验时把「已停用」与「不存在」分开说
状态：todo
依赖：无
优先级：P2
背景：勾到停用源时只报「一条都没匹配上（可能已删除，或 URL 改过）」，分不出是停用还是不
  存在。表格已经能显示「已停用」（`tagCellsOf` 从 `enabled` 派生），缺的是提交时的具体提示。
约束：确切的停用 URL 要单独查一次——导出结果里它与「不存在」长得一样；不要为了提示把停用
  写进 `group_name`。停用源是否纳入显式勾选的范围要先定，筛选 / 全量仍跳过。
验收：勾一条停用源时，界面说的是哪几条已停用、不会被校验。
指针：backend/api/jvm.py，backend/jobs/jvm_exec.py

### 条目：import-preview-conflict-count · 预览里的冲突数不该随策略变
状态：todo
依赖：无
优先级：P2
背景：`POST /api/import/preview` 的 conflict 与 update 是 `elif` 互斥分支：选「保留现有的」
  时同一批显示「规则冲突 N」，切到「用导入的覆盖」就变成「将覆盖 N」、「规则冲突」显示 0
  ——同一个文件在两种策略下冲突数不同，覆盖时看不出有几条是冲突、会被覆盖。
约束：冲突计数与策略解耦（冲突永远计，覆盖时另加 update），覆盖的正当性正是建立在「预览
  已把冲突摊开」之上；口径只改这一处，不动 `POST /api/import` 的判定。
验收：同一次预览在两种策略下「规则冲突」数一致；覆盖策略下两个数字同时可见，各有断言。
指针：backend/api/imports.py，frontend/src/components/ImportDialog.vue

### 条目：step-quick-verify · 「快验」整组：一次调用跑一组规则
状态：todo
依赖：无
优先级：P1
背景：编辑页现在的快验是**一条字段一次调用**（改哪条验哪条）。整步一遍（`快验` 按钮）若照
  N 条并发，同一份页面会被解析 N 次；一段十几条规则时这是纯粹的重复功。上面的动作条
  已经按步骤组织，缺的只是「一次调用跑一组」这条后端能力。
约束：`core/rule_try.py` 的 daemon 调用已经是两段式（容器切条目 + 逐条目取），把入参从
  单条规则换成一组规则即可，不要让前端改成并发拼结果——那样判据会分散到两侧。
验收：一次调用能把某一步的可验字段全跑完，逐字段回结论（含各自的 `unfaithful` 码）。
指针：core/rule_try.py（`single` / `list`），backend/api/rules.py（rule-try）

### 条目：edit-workbench-narrow · 合并后的一屏在窄屏与实机上走一遍（P5）
状态：todo
依赖：无
优先级：P2
背景：编辑与调试已合成一屏（`RuleWorkbench.vue`），两栏断开阈值 1040px 落在它自己的
  scoped 样式里。剩下的是**验收**而不是功能：窄屏（<=1040px 堆叠、<=720px 移动端布局）
  与实机手工过一遍——改字段自动重验、AI 补全落框、单步调试（按钮按步骤取名）、跑整链、看这次任务、
  证据四档。
约束：无浏览器实机点验的条件下，用 `vite build` + 组件模板绑定扫描代替；别为它新增状态。
验收：窄屏下两栏正确堆叠、右栏两个表不横向硬挤；上述动作各走通一次。
指针：frontend/src/components/RuleWorkbench.vue、EvidencePanel.vue

## 2 · 按需

### 条目：s5a-a1 · A1 唯一没做完的验收：与设备 WS 逐事件对拍
状态：todo
依赖：无
优先级：P2
背景：结构同构已由契约测试保证；逐事件对拍需要手机开着 Web 服务，等设备在场时补。
约束：对拍要逐事件，不接受「结构同构」代替。
验收：设备在场时跑一次逐事件对拍，差异逐条有归因。
指针：tests/test_jvm_debug_contract.py

### 条目：source-edges · 源关系边表：合并 / 换址 / 忽略记成一张账
状态：todo
依赖：无
优先级：P2
背景：Legado 拿 `bookSourceUrl` 当身份，整理动作其实都在回答「这几行 URL 是不是
  同一个源、现在哪个地址算数」。用一张边表把**人确认过**的关系存下来（取代原
  dup-keep，吸收其「忽略也要持久化」的诉求）：
  `source_edges(from_url, to_url, kind, decided_at, note)`，kind = merged_into /
  superseded_by / ignored。撤销 = 删一条边；行生命周期不动（软删 / 回收站照旧），
  列表与导出按「没有出边的行 = 正典行」过滤。
约束：边只由人点确认写入，机器测算的疑似关系不进表（AGENTS #11：派生关系要
  可追溯）；**别塞 settings**——`POST /api/settings/reset` 会静默清掉，「用户对
  数据的决定」一律存库；「在用 URL 唯一」不受影响（AGENTS #9）。换址替换
  （superseded_by）是新动词：旧的下岗、用户标签跟到新条、继承关系留档。
验收：三种动词各能写入并撤销一条边；重启与 settings reset 后边还在；列表与
  导出正确过滤正典行，软删 / 回收站行为不变。
指针：core/store.py，services/merge_sources.py

### 条目：webview-material · 设备不在场时的运行时 DOM 材料（原 webview-material-fallback）
状态：todo
依赖：agent-layer-router, agent-action-schema
优先级：P1
背景：设备不在场时，撞 WebView 能力边界的源要能拿到**渲染后的运行时 DOM** 材料——CDP 桥本来就在渲染、`EngineHtmlCollector` 本来就在收整页，几乎零新基建。同族还差两处：撞边界而 App 通道不可用时那个按钮点了没用；`matched`（命中回填）阶段的缺口只影响证据、不影响结论，不该占首屏判据位。
约束：**只出材料、不判结论**（判定仍回 App 或交人工 / AI）；材料口径用 `MATERIAL_KINDS` 的 `runtime_dom`，不新造第三种语义；不许把「材料」说成「验证」；App 通道不可用时改给「本机渲染取材料」或明说原因，不给点了没用的动作（判据 context 里已有 `capabilities`）；`matched` 阶段缺口只进证据区提示；判据仍然只有 `core/agent_plan` 一处；运行时 DOM、命中片段和框选高亮必须来自同一份运行时材料，不能把静态补抓冒充 App 页面；静态网页视图不能框选时给出**取证**动作，不许写成解决方案（口径见 AGENTS #24）。
验收：设备不在场时，撞边界的源仍能拿到渲染后的运行时 DOM 材料，界面明确标这是取证而不是结论；撞边界且 App 通道不可用时，界面给的是能执行的动作或明确原因；`matched` 阶段缺口不出现在五格主动作位；若取得运行时 DOM，命中源码与框选高亮使用同一份材料。
指针：core/js_hints.py，frontend/src/utils/webviewCapability.js，tests/test_page_layer.py，
skills/legado-book-source/SKILL.md

### 条目：webview-render-fidelity · 渲染自有 html 时上游语义还没对齐的几处
状态：todo
依赖：无
优先级：P2
背景：`render(content=…)` 的两条分支里，**无 baseUrl 那一支（`Page.setDocumentContent`）没法声明编码**：CDP 这个命令没有 charset 参数，而 html 自带 `<meta charset="gbk">` 时浏览器会按 gbk 解析我们送去的 UTF-8 字节 → 乱码。`Fetch` 那一支不受影响（响应头 `Content-Type: …; charset=utf-8` 在 HTML 的编码判定里优先于 meta）。同主题还有三处上游语义没对齐，都是**所有渲染共用**的老缺口、不是这次引入：`blockNetworkImage = true`（上游拦图片）、UA 取自 `headerMap`、`cacheFirst` 的缓存优先。
约束：修编码要**始终按 UTF-8 送**并用前 1024 字节内的 `<meta charset="utf-8">` 强制解析——照搬 `encode` 去转码反而会把已解码的字符串弄坏；图片/UA/缓存三处要么照上游实现、要么在注释里写明是近似，别让人读成「已完全对齐」。
验收：一个自带 gbk 声明的 html 走无 baseUrl 分支，取回的文本与原文逐字一致；另三处各自有明确的「实现或标注为近似」的结论。
指针：appservice/test/io/legado/app/service/BrowserBridge.kt，上游 `BackstageWebView.kt`

## 3 · 待决策

### 条目：batch-condition-axis · 结论行记录当次执行条件
状态：todo
依赖：无
优先级：P2
背景：结论行今天**没有任何「当次条件」轴**：`keyword_used` / `webview_stripped` / UA 都只在
  引擎侧产出，`core/jvm_health.checks_row` 落库时丢掉了——历史结论与新结论不是同一口径却看不出来
  （AGENTS #5b）。两个下游都在等它：① JVM 搜索对单关键词跑，某源没结果可能是「没这本书」，
  源自带的 `checkKeyWord` 被采纳但没落库，结论行分不出这次用的是哪个词（实测 2026-10-09：
  1100/3761 条声明了 `checkKeyWord`；库里 359 条是「搜索真跑过、没命中」，health=pending 且
  `search_probed=1`）；② UA 要与设备对齐，得先把当次实际用那条记进结论。
约束：**记录轴 ≠ 改值**——加轴不改变任何请求条件，UA 取值仍不动（改值会让站点返回的页面变，
  与库里已有结论不可比）；轴新增或编号含义平移都要 bump `CACHE_VERSION`（AGENTS #5b）；
  落库只加列、不改判词。
验收：结论行能记下当次关键词与 UA（以及 `webview_stripped`），新旧口径可区分；在此之上做一次
  `no_result` 复核批次——单关键词无结果的源经多词复核后才判坏。
指针：AGENTS.md #5b，core/jvm_health.py

### 条目：xa-1111 · XPath 规则在引擎侧的结论
状态：todo
依赖：无
优先级：P2
背景：本地回放器退场后，XPath 是否被支持**只由 App 引擎决定**：`//` 开头的规则在
  `AnalyzeRule` 上是走 XPath 还是被当成 CSS 失败，要给一条实测结论。
约束：别在 Python 侧再补一个 XPath 判断（那正是这次删掉的东西）；结论以引擎实测为准，
  取不到时原因要一路走到用户眼前（AGENTS #4）。
验收：一条带 `//` 规则的源在本机引擎下的实测结论 + 界面上的归因。
指针：core/jvm_debug.py

### 条目：explore-depth · 批量校验要不要加「发现页」深度档
状态：todo
依赖：无
优先级：P2
背景：上游校验有五开关（搜索/发现/详情/目录/正文，`checkDiscovery` 级联到发现页
  第一个分类）；本机引擎的 depth 只有 search/toc/content 三档，死在发现页的源
  （exploreUrl 配错/失效）验不出来。
约束：`PROBE_DEPTHS` 是「只增不减、编号含义稳定」的轴，加档必须 bump
  `CACHE_VERSION`（AGENTS #5b）；失败归因走 root_kind/health_for 那一份，引擎侧
  别另造判词；先实测「库里带 exploreUrl 且搜索通过」的源规模，没有数量就不值得加。
验收：给出一次实测的规模数字 + 用户拍板；若做，新档位有正反例测试与
  `ServiceJson` 形状钉，结论行的 `stage` 词表同步扩。
指针：appservice/test/io/legado/app/service/ValidateService.kt，core/settings_store.py，
AGENTS.md #5b，core/settings_store.py

### 条目：structured-provenance · structured 材料的请求来源记进侧车
状态：todo
依赖：无
优先级：P2
背景：structured 二次解析用的规则可能带 `@js:`，里面的 `java.ajax` 会**新发请求**——
  structured 的值可能来自事件流之外的另一次抓取，与「用引擎手上那页」的注释承诺
  有出入，侧车里没有记录材料来自哪次请求。
约束：失败纪律同 matched（只记 fails 不动判定）；不要为了记录去改上游 Debug 流。
验收：侧车里能看出 structured 各段的页是事件流那次还是另发的请求；出现第一例
  「structured 值与事件对不上」时这条是排查入口。
指针：appservice/test/io/legado/app/service/DebugService.kt（runStructuredWithPhase），
StructuredResult.kt，core/app_debug.py

### 条目：sidecar-per-page-render-facts · 侧车按页记渲染事实
状态：todo
依赖：无
优先级：P2
背景：侧车只记「最后一次渲染」的 url / js_len / reason（`shadow_last_*`），所以除末页外
  每一步的 `material_kind` 都是 `unknown`；`core.rule_try.unfaithful_reason` 因此只能
  「说不清就照跑」——快验在非正文步无法收紧，页面脚本材料漏判的那一档也拦不住。
约束：**只加键**（`shadow_render_calls`：每次调用的 url / js_len / ok / reason 列表），
  旧引擎读不到就沿用「最后一次」那一档；`_annotate_render` 由按单地址匹配改成按列表匹配；
  键名与形状两侧由契约测试钉住（同 AGENTS #22）。
验收：同一源同一页，非末页也能拿到 `rendered` / `render_js`；`unfaithful_reason` 的
  unknown 档可收紧为「拒绝」并补用例；`material_kind` 的四档在新侧车下各有实测例。
指针：core/jvm_debug.py（_annotate_render），appservice/test/io/legado/app/service/DebugService.kt，
tests/test_jvm_debug_contract.py

### 条目：source-header-has-no-landing · `header` 是源级字段，工作台里没有它的落点
状态：todo
依赖：无
优先级：P2
背景：`header`（上游 `BookSource.header` / `BaseSource.getHeaderMap`）是源级请求头，反爬
  常只拦某一段——它是「这个站要带特定头才放行」的唯一可靠事实。但工作台的字段词表
  `RULE_FIELD_DEFS` 与后端的 `FILL_SPECS` 里都没有它：提示词里教模型写 `header`，模型
  也没有可落的行，写完读不回来。
约束：三件一起做才作数——前端加字段行、写入落到 `BookSource.header`、结果里能读回；
  已有过一版只加提示词段落（`_sec_header`），因为无落点已撤掉。触发它的事实要用
  `core.quality.interstitial_marker`（一份判据），**不是**图片探活（打不开 ≠ 源坏）。「哪一步被拦」这个事实已经在 `core.app_debug` 的
  `page_layer` 上判过，别再判第二遍。
验收：工作台能看到 `header` 行、AI 能提议、写入与读回都通；拦截页那一格给的是动作。
指针：frontend/src/utils/steps.js（RULE_FIELD_DEFS），core/autofill.py（FILL_SPECS），
core/app_debug.py（page_layer）

### 条目：human-verification-is-the-only-app-only-gap · 人机校验本机无解
状态：todo
依赖：无
优先级：P2
背景：本机通道**唯一真验不了**的一类，是要求人在浏览器里点选 / 认图形验证码的源
  （上游 `BrowserRequiredException`，归因码 `core.jvm_health.CAUSE_BROWSER`）：本机无人
  可等。其余三类都只是我们自己的覆盖度，不是「必须连 App」——① webJs 规则要用页面环境
  （侧车已有一条真浏览器 shadow，现在是 `recordUnsupported("unsupported_is_rule")` 显式
  拒绝）② 登录态（shadow 已会注入 cookie，缺的是 cookie 来源；而**登录态在源上是可配的**，
  用户自己填 `header`/`loginUrl` 就能覆盖，不需要我们做）③ 补抓依赖模板/JS 的 POST body
  （交给引擎求值即可，只影响材料补抓）。
约束：不要把「换通道（连 App）」当成默认答案——只有人机校验这一类成立。判据用
  `CAUSE_BROWSER`，不要在别处再判一遍「要不要连 App」。
验收：某段真撞上人机校验时，界面给的是「连 App 过这一次」，不是「去改规则」。
指针：core/jvm_health.py（CAUSE_BROWSER），core/agent_plan.py（换通道那一档）
