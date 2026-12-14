# -*- coding: utf-8 -*-
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from core.llm_store import DEFAULT_TIMEOUT


class SourceOut(BaseModel):
    id: int
    source_url: str
    name: str = ""
    source_type: int = 0
    group_name: str = ""
    user_tags: str = ""
    system_tags_locked: int = 0
    enabled: int = 1
    fingerprint: str = ""
    result: str = "none"
    proxy_required: Optional[int] = None
    login_required: Optional[int] = None
    checked_at: Optional[str] = None
    probe_depth: Optional[int] = None
    toc_complete: Optional[int] = None
    content_ok: Optional[int] = None
    search_hit: Optional[str] = None
    #: 来源阶梯（S2）：最近一批 JVM 校验的结论。state 取 ok/no_result/
    #: empty_js_shell/login_wall/timeout/error/invalid，空串 = 没跑过。hit 是**命中的条数**
    #: （命中条数，不是命中率）。
    #: 这一行的结论**是谁判的**（`checks.engine`：jvm / device）。
    #: 界面用它标出处——藏"选择"不藏"证据来源"。
    #: **Optional**：没有 checks 行的源这一列是 NULL（同 health），
    #: 声明成 `str` 会让「从未校验过的源」把整页的出参校验带走（AGENTS #22）
    #: 校验失败的原因（`checks.error`）：引擎归因后给用户看的那句判词
    #: （「连接被重置(典型被墙特征)」这类）。空串 = 通过或没有结论。
    #: **Optional**：视图 LEFT JOIN，没有 checks 行的源这一列是 NULL（同 health），
    #: 声明成 `str` 会把「从未校验过的源」的整页出参校验带走（AGENTS #22）
    check_error: Optional[str] = None
    engine: Optional[str] = None
    jvm_state: str = ""
    #: 结论跑到的最深一段（search/toc/content）。列表 tooltip 按它决定展示哪几行：
    #: 「跑到搜索」的行不该显示「目录：未验证」——那是**没跑**，不是**跑了没过**
    jvm_stage: str = ""
    #: 超时归因（闭集，`core.jvm_health.TIMEOUT_KINDS`）：budget = 我们的每源预算用尽
    #: （动作：调参数 / 单步重跑）；app = App 内部请求超时（动作：源慢，连 App 试或换章）。
    #: 非超时行为空；认不出的取值原样下发（不在这里改写成「未知」）。
    jvm_timeout_kind: str = ""
    jvm_hit: Optional[int] = None
    jvm_toc_count: Optional[int] = None
    jvm_toc_ok: Optional[bool] = None
    jvm_content_len: Optional[int] = None
    jvm_content_ok: Optional[bool] = None
    #: 正文偏短的附注（**不改结论**）：阈值与措辞都来自 `core.quality` 那一份，
    #: 这里只是显示。空串 = 没有附注
    jvm_content_note: str = ""
    #: A3：这次跑带上了多少字符的 cookie（0 = 没带：该域没登录过，或浏览器不可用）。
    #: **它是「这次的条件」，不是源的结论**——判断「需登录」时先看它
    jvm_cookie_len: Optional[int] = None
    jvm_batch: str = ""
    #: 结论是否经浏览器渲染（S3-4）：None=未走浏览器 / True=渲染成功 / False=渲染失败
    jvm_rendered: Optional[bool] = None
    jvm_render_reason: str = ""


class SourcePage(BaseModel):
    total: int
    items: List[SourceOut]


class TagPatch(BaseModel):
    urls: List[str] = Field(default_factory=list)
    add: List[str] = Field(default_factory=list)
    remove: List[str] = Field(default_factory=list)


class SourceDeleteIn(BaseModel):
    """批量软删除的请求体。

    urls 走 body 而不是查询串。**阈值实测**（库副本 + uvicorn）：约 1600 条 / 57KB
    通过，2000 条 / 72KB 被服务端以 400 拒绝，而全库 3850 条拼起来约 139KB——
    「全选全部」正好落在会撞上的那一档。形状与既有的 ``POST /sources/restore`` 一致。
    """
    urls: List[str] = Field(default_factory=list)
    reason: str = ""


class TagRename(BaseModel):
    old: str
    new: str


class TagMerge(BaseModel):
    sources: List[str] = Field(default_factory=list)
    target: str


class TagDelete(BaseModel):
    tag: str


class SourceSave(BaseModel):
    source: Dict[str, Any]
    user_tags: List[str] = Field(default_factory=list)
    lock_system_tags: bool = False


class ImportUrlRequest(BaseModel):
    url: str


class RepositoryBrowseRequest(BaseModel):
    query: str = Field(default="", max_length=120)
    page: int = Field(default=1, ge=1, le=10000)


class RepositoryDetailsRequest(BaseModel):
    ids: List[str] = Field(min_length=1, max_length=20)


class RepositoryCollectionRequest(BaseModel):
    collection_id: str = Field(min_length=1, max_length=128)
    collection_url: Optional[str] = Field(default=None, max_length=2048)


class ImportBody(BaseModel):
    content: str = ""
    source: str = ""
    #: 同 URL 但规则不同时怎么办（**只对"在用的那行"有意义**）：
    #:   "keep"      保留现有，导入的那份进 conflicts/ 待查（默认，安全）
    #:   "overwrite" 用导入的覆盖在用的那行（用户标签不会被清掉：
    #:               upsert 的 DO UPDATE 不含 user_tags）
    #: 注意**回收站里的同 URL 历史版本与此无关**——它们不在用，不构成冲突，
    #: 导入会直接新建一行在用的。
    conflict_strategy: str = "keep"


class JvmRunRequest(BaseModel):
    """跑一批 JVM 校验（S5-A 第二期：支持只跑选中的几条）。

    `urls` 是**书源 URL 列表**（列表页勾选的那几条，前端给的是归一化过的 `source_url`）。
    空 = 全部在用源；**给了它范围就由它的条数决定**——不会再有别的上限去截断它。

    **两侧都必须归一 URL 再比**（AGENTS #5 的坑）：前端给的是库里归一化过的值，而导出
    的是源 JSON 里的原文——不归一就一条都对不上，而且**不报错**（跑出一批空结论）。
    """

    urls: List[str] = Field(default_factory=list)
    #: 当前筛选（列表页的查询条件，形状同 `POST /api/export` 的 `filter`）。
    #: **urls 优先**：勾选是明确意图，筛选是「这一屏里的」。
    #: 有它才做得到「只重跑待验证那批」——全量一次十几分钟，而站点是按 IP 认人的。
    filter: Dict[str, Any] = Field(default_factory=dict)
    #: **本次批量校验的参数**（keyword / timeout / concurrency / depth）。
    #: 与本地校验的 `check: {...}` 同形：只作用于这一次，**不写回全局设置**——
    #: 这些是"这次怎么跑"，不是"这台机器的配置"（配置只有环境目录那几项）。
    #: 每个键都过 `settings_store.coerce`，取值范围仍然只有后端那一份（AGENTS #8）。
    params: Dict[str, Any] = Field(default_factory=dict)
    #: 跳过校验结论缓存，强制重跑本次范围。
    force: bool = False


class GenerateSourceRequest(BaseModel):
    """一键生成源：给一个搜索页地址，四段逐步补全与验收。

    与 `JvmDebugRequest` 的区别是**只给地址与关键词**：源从空壳开始长出来，
    而那条路要求先有一份源。`bookSourceUrl` 由地址的域名推（源的身份 = 站点根）。
    """

    #: 搜索页完整地址（带 query，如 `https://站/statics/search.aspx?key=绍宋`）
    url: str
    #: 关键词。留空时从 `url` 的 query 里取（判据在 `core.fetch.extract_keyword`）
    keyword: str = ""
    #: 站点根（`bookSourceUrl`）。留空按 `url` 的 scheme+netloc 推
    site_url: str = ""
    book_source_name: str = ""
    #: 0=文本 1=听书 2=漫画 3=文件
    book_source_type: int = 0
    timeout: int = 120


class JvmDebugRequest(BaseModel):
    """在本机引擎里跑一次调试（S5-A4）：不填 IP、不推送，直接出分段结果。

    `source` 里的 ``bookSourceUrl`` 有两个用途：源的身份（JVM 侧解析）与 **cookie
    注入的键**（A3）——登录态是从我们自己的浏览器 profile 按这个 URL 读出来注进去的，
    所以它不能空、也不该被规范化（与连 App 那条同一个理由：那是源的身份原文）。
    """

    source: Dict[str, Any]
    #: 调试入参两选一：``target`` + ``query``（语义化，key 由 `core.debug_keys`
    #: 拼装——App 的 key 语法只有那一份，前端不再各抄一遍）；``key``（App 语法
    #: 原文，手工覆盖口，脚本直调用）。**``key`` 非空时优先**。
    target: str = "search"
    query: str = ""
    key: str = ""
    #: 强制渲染形态（本机渲染）：仍是 jvm 通道，只是给 key 拼上 ``,{"webView":true}``
    #: （`core.debug_keys.render_key`）。此时 ``query`` 必须是那一步的 URL 原文；
    #: 与 ``key`` 互斥（两者都给要 400，不能静默二选一）
    render: bool = False
    #: 这次调试的墙钟预算（秒）。**不给就按段取**：指定了具体步骤吃
    #: ``debug.stage_timeout[那一段]``，跑整链吃 ``debug.chain_timeout``（默认值只在
    #: `core/settings_store`，前端不再写死 60——它曾与桥的渲染上限同为 60 而互相
    #: 掐死）；显式给要落在 ``LIMITS["debug_stage_timeout"]`` 区间内，越界 400 不静默夹
    timeout: Optional[int] = None
    #: 手工注入的一条 cookie（可选）。不给就按源 URL 从浏览器 profile 读——
    #: 登录墙的源要先在同一个 profile 里登录一次（`scripts/jvm_login.py`）
    cookie: str = ""


class AppDebugRequest(BaseModel):
    """连 App 调试（借阅读 App 内建的调试 WebSocket 跑一次完整链路）。

    `source` 里的 ``bookSourceUrl`` 会被后端**直接当调试 tag 用**——它必须是
    导入原文（详情接口返回的源对象就是原文，前端不用做任何转换）；
    换成列表里的 ``source_url``（规范化过）App 会查不到源而静默无响应。
    """

    source: Dict[str, Any]
    #: 与 ``JvmDebugRequest`` 同一约定：``target`` + ``query`` 语义化入参，
    #: ``key`` 是手工覆盖口（App 语法原文），**``key`` 非空时优先**。
    target: str = "search"
    query: str = ""
    key: str = ""
    host: str = ""
    #: 0 = 用默认端口（App 的 HTTP 端口 1122 + 1 = 1123）
    port: int = 0
    #: 调试前先把源推送到 App。**会改动用户 App 里的书源数据**（新增或覆盖），
    #: 所以必须由用户显式触发，不要在流程里默认打开
    push: bool = False


class AppHostRequest(BaseModel):
    """只需要 host 的 App 侧操作（预检 / 推送）。"""

    source: Dict[str, Any]
    host: str = ""
    port: int = 0


class CandidatesRequest(BaseModel):
    """从已抓到的 HTML 里找候选规则（交互候选面板）。

    启发式的唯一一份在 `core/candidates`；前端只在换页/换步时调一次
    （不逐键），点选与逐键高亮仍在前端做。
    """

    html: str = ""
    kind: str = ""
    #: 最多返回几条；越界由 core.candidates 夹住（纯排序问题，不值得 400）
    limit: int = 6




class CandidateVerifyRequest(BaseModel):
    """用本机真实引擎验收一条候选规则。

    只接受完整源的内存副本和一个规则字段；接口不会保存源，也不会推送到 App。
    """

    source: Dict[str, Any]
    field: str
    rule: str
    target: str = "search"
    query: str = ""
    timeout: Optional[int] = None


class LLMProfileIn(BaseModel):
    """一套模型配置：与 ``core.llm_store`` 的五个字段一一对应。

    ``base_url`` / ``model`` 必填——没有协议无关的默认地址，猜出来只会发错地方。
    """

    id: str = ""
    protocol: Literal["openai", "responses", "anthropic"] = "openai"
    base_url: str = Field(min_length=1)
    api_key: str = ""
    model: str = Field(min_length=1)
    timeout: float = DEFAULT_TIMEOUT


class LLMProfilePatch(BaseModel):
    protocol: Optional[Literal["openai", "responses", "anthropic"]] = None
    base_url: Optional[str] = Field(default=None, min_length=1)
    api_key: Optional[str] = None
    model: Optional[str] = Field(default=None, min_length=1)
    timeout: Optional[float] = None




class JvmSettingsPatch(BaseModel):
    """JVM 校验服务的**环境**设置（core.settings_store.DEFAULTS["jvm"] 里的环境键）。
    同 CheckSettingsPatch 的约定：收敛全部交给 settings_store.coerce。

    **批量校验那五个参数（keyword / check_timeout / concurrency / depth / limit）不在这里**：
    它们由 `settings_store` 的常量定默认值与区间、由 `JVM_RUN_PARAMS` 允许本次覆盖，
    没有「改永久默认值」这个动作——所以这里不设字段。Pydantic 默认忽略未声明的键，
    提交 `{"jvm": {"keyword": …}}` 会被静默丢弃（等价于没传）；要改这次的搜索词就在
    批量校验弹框里改（`CheckJvmForm`），那才是它唯一的作用面。
    """

    app_repo: Optional[str] = None
    android_sdk_dir: Optional[str] = None
    #: daemon 端口窗口起点（0 = 自动按 data 目录推导）。收敛在 settings_store.coerce。
    daemon_port: Optional[int] = None


class NetworkSettingsPatch(BaseModel):
    """这台机器怎么出去（`settings_store.DEFAULTS["network"]`）。

    同「校验参数」那条老约定：全部 Optional、只提交显式给出的键，**这里不做校验或收敛**
    （区间 clamp / 类型 / 非法回落一律由 ``settings_store.coerce`` 负责）——
    在本模型上再写一份 rules 就是同一口径的第二个出处，必然漂移。
    """

    proxy: Optional[str] = None
    #: 代理策略：``auto`` = 代理可用且源需要才走；``off`` = 一律不走。
    #: 收敛（只认这两个值、其余回落 ``auto``）交给 ``settings_store.coerce``
    proxy_mode: Optional[str] = None


class DebugSettingsPatch(BaseModel):
    """调试设置（core.settings_store.DEFAULTS["debug"]）。收敛交给 coerce。"""

    #: 整链墙钟上限（秒）——没指定具体步骤时用
    chain_timeout: Optional[int] = None
    #: 单步按段预算：**只改提交里出现的段**，其余段保住原值（`_to_stage_timeouts`
    #: 做逐段收敛，不做整段替换）
    stage_timeout: Optional[Dict[str, int]] = None


class SettingsPatch(BaseModel):
    """按 section 分组，与 settings_store 的文件结构一一对应（不做映射层）。"""

    network: Optional[NetworkSettingsPatch] = None
    jvm: Optional[JvmSettingsPatch] = None
    debug: Optional[DebugSettingsPatch] = None


class JobCreate(BaseModel):
    kind: str = Field(description="任务类型：check / add / jvm_run")
    payload: Dict[str, Any] = Field(default_factory=dict)


class NameRule(BaseModel):
    id: str = Field(default="", max_length=80)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    pattern: str = Field(min_length=1, max_length=500)
    replacement: str = Field(default="", max_length=200)
    flags: str = ""
    enabled: bool = True
    confidence: float = Field(default=0.85, ge=0, le=1)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("规则名称不能为空")
        return value.strip()


class NameRulesPreviewIn(BaseModel):
    rules: List[NameRule] = Field(default_factory=list, max_length=50)
    sample: str = Field(default="", max_length=500)


class NamePreviewIn(BaseModel):
    """名称清洗的预演请求。

    urls 为空 = 全库未删除的源。**只读**：预演不改任何数据。
    """
    urls: List[str] = Field(default_factory=list)


class NameChange(BaseModel):
    """一对待应用的改名（apply 传"新名"，undo 传"旧名"）。"""
    url: str
    name: str


class NameApplyIn(BaseModel):
    changes: List[NameChange] = Field(default_factory=list)


class NameUndoIn(BaseModel):
    prev: List[NameChange] = Field(default_factory=list)


class MergeIn(BaseModel):
    """合并一组重复源。判据由后端重算（跨站点 / 规则不同一律拒绝）。"""
    keep: str
    drop: List[str] = Field(default_factory=list)
    merge_tags: bool = True
    merge_comment: bool = False
    dry_run: bool = False


class MergeUndoIn(BaseModel):
    """撤销一次合并——四个字段全部来自 merge 的返回体，不需要调用方自己推算。"""
    keep: str
    restore_urls: List[str] = Field(default_factory=list)
    tags_added: List[str] = Field(default_factory=list)
    prev_comment: str = ""


class AgentPlanRequest(BaseModel):
    """首屏五格决策（现状 / 解决 / 取证 / AI 补足）的输入：**前端已观测到的事实**。

    判据一份在 `core/agent_plan`；这里只转交事实，不收也不产文案——中文句子在消费侧按
    缺口码取词，两侧逐项比对见 `tests/test_agent_plan.py`。
    """

    layer: str = ""
    target: Dict[str, Any] = Field(default_factory=dict)
    step: Dict[str, Any] = Field(default_factory=dict)
    page: Dict[str, Any] = Field(default_factory=dict)
    channel: str = ""
    replay: Dict[str, Any] = Field(default_factory=dict)
    signals: Dict[str, Any] = Field(default_factory=dict)
    candidates: List[Dict[str, Any]] = Field(default_factory=list)
    capabilities: Dict[str, bool] = Field(default_factory=dict)
    runtime: Dict[str, Any] = Field(default_factory=dict)
    network: List[Dict[str, Any]] = Field(default_factory=list)
    #: 这一步的页面撞过本机未覆盖的 WebView 能力（`webviewUnsupportedForStep` 的结论）。
    #: **必须在这里声明**：少了它，前端带上来的这条事实会被模型忽略，判据永远走不到
    #: 「换通道取证」那一档（服务端静默丢事实）
    webview_unsupported: bool = False
    model_available: bool = False


class AutofillRunRequest(BaseModel):
    """一键填充 / AI 补全的输入：**只报引用，不传材料**。

    材料在后端：本机引擎调试的 steps/pages 存在任务行 ``result_json``
    （``get_job(job_id)``），按 ``job_id + step`` 取；前端只传任务号与步骤。
    """

    job_id: str = ""
    step: str = "bookUrl"
    #: AI 段开关：false 只出免费段（不发模型请求），true 才进 Agent 循环。
    #: **默认 false**：花钱动作必须由调用方显式传 true（用户点击触发，与
    #: `/app-push` 那条花钱的边界一致）——省略 = 不花钱，不许「忘传就花钱」。
    use_ai: bool = False
    #: 只提议这些字段（FILL_SPECS 的蛇形键，如 ``["author"]``）。空 = 整组。
    #: 单字段「AI 重议」用：一颗按钮只影响一个字段的行。
    fields: Optional[List[str]] = None
    #: 复核要重跑整链时**从搜索起跑用的关键词**。单步调试（如只跑正文）的任务行里
    #: key 就是那一步的 URL，没有关键词——不带这份，正文/目录步的 webView 改动
    #: 整链复核必失败（「没有可用的搜索关键词」），改动就永远落不进源。
    #: 前端把「调试选项」里此刻的关键词带上（那是用户刚用过的真事实）。
    keyword: str = ""
    #: 手动 loop 的**上一轮** ``agent_loop`` 任务号：重试时据此从它的**结果体 attempts**
    #: 重建负样本（``attempts[field].tried`` 里试过、引擎没选中的规则 + observed），
    #: 让这一轮的提示词与上一轮不同。空 = 首轮（无反馈）。重建判据只在后端
    #: ``agent_loop_job._rejected_from_prev_job``。
    prev_job_id: str = ""


class OutlineRequest(BaseModel):
    """DOM 大纲的输入：**只报引用**（同 `/rule-try`）——材料从任务行取。"""

    job_id: str = ""
    step: str = "bookUrl"


class ImageProbeRequest(BaseModel):
    """图片地址能力探测：前端把已抽好的图片地址交上来，后端统一走代理/header/合并。"""

    source: Dict[str, Any] = Field(default_factory=dict)
    urls: List[str] = Field(default_factory=list)
    page_url: str = ""
    force: bool = False
    #: `/rules/apply-header` 要写进源的头（探测给出的 `required_header`）。
    required_header: Dict[str, str] = Field(default_factory=dict)


class RepairRequest(BaseModel):
    """提交一次修复任务：给源+stage+调试任务号，后台跑诊断/候选/复核并出事件。"""

    source: Dict[str, Any] = Field(default_factory=dict)
    stage: str = ""
    debug_job_id: str
    keyword: str = ""
    timeout: int = 0
    cookie: str = ""
    proxy: str = ""


class RuleTryRequest(BaseModel):
    """轻量验证（rule_try）的输入：**只报引用**——材料从任务行取（同 `/agent-loop`）。

    试一条建议规则：引擎在该步的整页 HTML 上直跑它（不跑调试链），返回取到的值。
    它只回答「选不选得中」，不替代整步验收（AGENTS #3）。
    """

    job_id: str = ""
    step: str = "bookUrl"
    #: 哪一行（`FILL_SPECS` 的蛇形键）。字段族由 `core.autofill.field_kind` 判（判据一份）：
    #: 页面脚本那一路要拿 `page_vars` 合成 `params` 才能验（`core.rule_try.refusal_code`）。
    field: str = ""
    rule: str = ""
