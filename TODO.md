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
  落点表已有它（`core.url_rules.URL_RULES` 的 `nextContent` 条目），但复核要「跑**产出那个地址**的那一步、
  解析产出里有 webView」，而引擎现在**不产出下一页地址**——`StructuredResult` 的正文段
  只有 `content` 这一项，分页地址没有观察位。没闸的改动不进源，所以先不落并如实说
  （`verify_webview` 会报「引擎现在不产出这一步的地址」）。
约束：启用它要先给引擎加观察位（正文段多输出 `getStringList(nextContentUrl, isUrl=true)`
  的结果），再用一个**分页正文且要渲染**的活源验一遍。别在没有观察位的情况下先落——
  那正是「复核空转」那一类错。
验收：分页 JS 源上，正文段落点复核通过（产出的下一页地址里解析出 webView）。
指针：core/url_rules.py `URL_RULES`；backend/jobs/engine_verify.py `webview_verify_key`；appservice/test/io/legado/app/service/StructuredResult.kt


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


## 2 · 按需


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
  `core.quality.interstitial_marker`（一份判据），**不是**图片探活（打不开 ≠ 源坏）。「哪一步被拦」这个事实已经在 `core.debug_steps` 的
  `page_layer` 上判过，别再判第二遍。
验收：工作台能看到 `header` 行、AI 能提议、写入与读回都通；拦截页那一格给的是动作。
指针：frontend/src/utils/steps.js（RULE_FIELD_DEFS），core/autofill.py（FILL_SPECS），
core/debug_steps.py（page_layer）


