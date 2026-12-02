# -*- coding: utf-8 -*-
import collections
from typing import Any, List, Optional

import regex as re
from fastapi import APIRouter, Depends, HTTPException, Query

from core.loader import _normalize_url
from core.jvm_health import access_facts
from core.quality import SHORT_CONTENT_CHARS, short_content_note
from backend.deps import get_store
from backend.schemas import (MergeIn, MergeUndoIn, NameApplyIn, NamePreviewIn, NameRulesPreviewIn,
                             NameUndoIn, SourceDeleteIn, SourcePage, SourceSave, TagDelete,
                             TagMerge, TagPatch, TagRename)

router = APIRouter()


def _jvm_field(value: Any, kind: type, field: str, url: str) -> Any:
    """把 JVM 结论里的原始值收敛到 response_model 声明的类型：对不上就 None + **出声**。

    为什么需要这一道：这些值来自**另一个语言的 NDJSON**（Kotlin 侧一行一个 map），
    而这里的类型是给 `SourcePage` 校验用的。直接透传的后果不是「这一行显示不对」，
    是 **`GET /api/sources` 整页 500**——它们只是列表上的装饰字段。

    实证（2026-09-20）：`content_ok` 曾被写成字符串 `"null"`（Kotlin 侧少了 null
    分支，`Any?.toString()` 的产物），`SourceOut.jvm_content_ok: Optional[bool]`
    校验不过，整个列表打不开。生产端已修（`ServiceJson`：null → JSON null），
    但**跨语言的形状不一致要在这里被拦下**：AGENTS #4「显式返回原因」在这里的形态
    就是「降级成 None + 一行日志」——不静默，也不让整页挂掉。
    """
    if value is None or isinstance(value, kind):
        return value
    print("[list_sources] JVM 结论字段 %s 类型不符（%s，收到 %r）——按 None 处理"
          % (field, url, value), flush=True)
    return None


def _jvm_content_note(ok: Any, length: Any) -> str:
    """正文「通过、但有内容、且短得可疑」时给一句附注。**不改结论**。

    判据不在这里发明：阈值与措辞都来自 `core.quality` 那一份（AGENTS #8 的同一条——
    一个阈值两处各存一份必然漂）。Kotlin 侧**刻意不做这件事**：那边只报事实
    （`content_len` 是几），解释放在这一侧，免得两个语言各写一句会漂的话。

    三个条件同时成立才给：通过、有内容、短于阈值。`content_len == 0` 是**没有内容**
    （`content_ok` 与 `reason` 已经说清），不是「内容短」——在这儿再说一遍是噪声。

    只用 `content_len`，不用 `content_sample`：sample 只有 60 字，拿它去匹配
    `CONTENT_NOISE_MARKERS` 会漏（那边那条规则本来是拿全文匹配的）。
    """
    if ok is not True or not isinstance(length, int) or length <= 0:
        return ""
    if length >= SHORT_CONTENT_CHARS:
        return ""
    return short_content_note(length)


def _attach_jvm_fields(items: list[dict], st) -> None:
    """给列表每行贴最近一批本机引擎结论（`jvm_*` / `check_error`），**原地修改**。

    两条来源都保留：`checks.engine` 说这一行健康/星级是谁判的，这里的 `jvm_*` 是逐段
    明细。超时归因优先取 meta 的 jvm_check（字段最全），没有再退回 checks 那一行——
    529 条超时结论只落在 checks 里（实测 2026-09-20），只取前者界面上连「哪一段超时、
    哪一边断的」都显示不出来（AGENTS #4）。

    整个回填是**装饰性**的：任何异常都只留痕、不让 `GET /api/sources` 整页失败——
    这些字段挂了，用户丢的是几列附注，不是书源列表本身。
    """
    # 来源阶梯（S2）：给每行附上最近一批本机引擎结论（无则缺省）。
    # **`checks` 那边现在也由本机引擎写**（B1，2026-09-20）——两条路都留着出处：
    # `checks.engine` 说这一行的健康/星级是谁判的，这里的 `jvm_*` 是逐段明细。
    try:
        jvm = st.latest_jvm_conclusions()
        for it in items:
            url = _normalize_url(str(it.get("source_url", "") or "")).rstrip("/")
            j = jvm.get(url) or {}
            # 每个字段都过 `_jvm_field`：**类型不对就 None**，不让一行坏数据把整页拖走。
            # 谁的值是什么类型，以 `SourceOut` 的声明为准（那边是 response_model 的口径）
            it["jvm_state"] = (_jvm_field(j.get("state"), str, "jvm_state", url)
                               or str(it.get("state") or ""))
            it["jvm_stage"] = (_jvm_field(j.get("stage"), str, "jvm_stage", url)
                               or str(it.get("stage") or ""))
            #: 超时归因（S3-4）：**两条路都留着**——最近一批的逐段明细（meta 的
            #: jvm_check JSON）字段最全；没有就退回 `checks` 那一行。529 条超时结论
            #: 只落在 checks 里（实测 meta 里 0 条），只取前者的话界面上这些源连
            #: 「哪一段超时、哪一边断的」都显示不出来（AGENTS #4）。
            it["jvm_timeout_kind"] = (
                _jvm_field(j.get("timeout_kind"), str, "jvm_timeout_kind", url)
                or str(it.get("timeout_kind") or ""))
            it["jvm_hit"] = _jvm_field(j.get("hit"), int, "jvm_hit", url)
            it["jvm_toc_count"] = _jvm_field(j.get("toc_count"), int, "jvm_toc_count", url)
            it["jvm_toc_ok"] = _jvm_field(j.get("toc_complete"), bool, "jvm_toc_ok", url)
            it["jvm_content_len"] = _jvm_field(j.get("content_len"), int, "jvm_content_len", url)
            it["jvm_content_ok"] = _jvm_field(j.get("content_ok"), bool, "jvm_content_ok", url)
            #: 正文偏短的附注（**派生**，不落库）：结论照旧是「通过」，这句只提示可疑
            it["jvm_content_note"] = _jvm_content_note(
                it.get("jvm_content_ok"), it.get("jvm_content_len"))
            it["jvm_batch"] = _jvm_field(j.get("_batch"), str, "jvm_batch", url) or ""
            #: 这条结论是不是**经过浏览器渲染**得到的（S3-4）：
            #: None=没走浏览器，True=渲染成功，False=渲染失败（原因在 jvm_render_reason）
            it["jvm_cookie_len"] = _jvm_field(j.get("cookie_len"), int, "jvm_cookie_len", url)
            it["jvm_rendered"] = _jvm_field(j.get("rendered"), bool, "jvm_rendered", url)
            it["jvm_render_reason"] = _jvm_field(
                j.get("render_reason"), str, "jvm_render_reason", url) or ""
            #: 校验失败的原因：checks.error 经视图透出（字段解释在 SourceOut）
            it["check_error"] = str(it.get("check_error") or "")
            facts = access_facts(it.get("attempts_json"))
            it["proxy_required"] = facts.get("proxy_required")
            it["login_required"] = facts.get("login_required")
    except Exception as exc:
        # 静默吞掉的话，「为什么列表上看不到 JVM 结论」就永远查不出来——
        # 这里至少要留下痕迹（不接受静默失败）
        import traceback
        traceback.print_exc()
        print(f"[list_sources] JVM 结论回填失败: {exc!r}", flush=True)


@router.get("", response_model=SourcePage)
def list_sources(
    type: Optional[int] = Query(None, description="0小说 1听书 2漫画 3下载"),
    result: List[str] = Query(default=[]),
    tag: List[str] = Query(default=[]),
    q: str = "",
    only_enabled: bool = False,
    include_deleted: bool = False,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    order: str = Query("id", description="id/name/verified/checked_at，前缀 - 表示倒序"),
    st=Depends(get_store),
):
    # 服务端筛选 + 排序 + 分页：不要把 3700 行全量传给浏览器
    total = st.count_query(source_type=type, result=result, q=q,
                           only_enabled=only_enabled, include_deleted=include_deleted,
                           user_tag=tag)
    items = st.query(source_type=type, result=result, q=q,
                     only_enabled=only_enabled, limit=limit, offset=offset, order=order,
                     include_deleted=include_deleted, user_tag=tag)
    _attach_jvm_fields(items, st)
    return {"total": total, "items": items}


@router.get("/urls")
def list_source_urls(
    # 这里**不用 Query(...) 包默认值**：那样默认值是个 Query 对象，直接调端点函数
    # （本仓库的测试惯例，见 test_settings_api）时会被原样传进 SQL，报
    # 「int() argument must be ... not 'Query'」。校验需求（ge/le）也没有
    type: Optional[int] = None,     # 0小说 1听书 2漫画 3下载；None = 不筛
    result: List[str] = Query(default=[]),  # ok/dead/pending/none；可多选
    tag: List[str] = Query(default=[]),
    q: str = "",
    only_enabled: bool = False,
    st=Depends(get_store),
):
    """当前筛选下的**全部** URL，供「选中全部 N 条筛选结果」。

    参数与 ``list_sources`` 一致（因此共用同一套 ``Store._where`` 口径），但
    **不分页**——调用方的语义就是要全部，上限由库本身兜底（本地单用户，量级即全库）。

    **不接 include_deleted**：全选只能落在未删除范围内。留着那个口子，将来某个
    调用点顺手透传，回收站里的源就会被一起选进来——而这一步的下一步是删除。
    """
    urls = st.query_urls(source_type=type, result=result, q=q,
                         only_enabled=only_enabled, user_tag=tag)
    # total 与 urls 同源：前端拿它写「选中全部 N 条」。分头算的话两边可能对不上，
    # 而那个数字正是用户按下删除确认的依据
    return {"urls": urls, "total": len(urls)}


@router.get("/tags")
def list_tags(st=Depends(get_store)):
    return st.tags_overview()


@router.get("/tags/meta")
def tags_meta():
    """系统标签枚举的定义（唯一定义源是 core/tags.py 与 core/models.py）。

    前端不再自行维护这些枚举——两边各存一份必然漂移，历史上已经对不上过
    （书源类型一度把 3 当成视频、还编出了 Legado 不存在的 4）。
    """
    from core.constants import TYPE_MAP
    from core.models import (BOOK_SOURCE_TYPE_NAMES, HEALTH_NAMES,
                         HEALTH_NEEDS_ACTION, REQUIREMENT_NAMES)
    from core.tags import (
        SYSTEM_QUALITY_TAG_ORDER,
        SYSTEM_REQUIREMENT_TAG_ORDER,
        SYSTEM_STATUS_TAG_ORDER,
        USER_TAG_ALIASES,
    )

    # 数值 → 键名（`TYPE_MAP` 是键名 → 数值，这是它的反向）。键名是
    # `services/add_source.py` 的入参，前端提交「快速生成」任务时要给——它原来
    # 自己抄了一份 `TYPE_KEYS`，与 `core/constants.py` 那份是同一事实的两处定义，
    # 而书源类型这个枚举前端已经抄错过一次（把 3 当成视频、编出过 Legado 不存在的 4）
    key_of_type = {v: k for k, v in TYPE_MAP.items()}

    return {
        "source_types": [{"value": v, "tag": t, "key": key_of_type.get(v, "")}
                         for v, t in sorted(BOOK_SOURCE_TYPE_NAMES.items())],
        "status_tags": list(SYSTEM_STATUS_TAG_ORDER),
        "requirement_tags": [{"value": k, "tag": v}
                             for k, v in REQUIREMENT_NAMES.items()],
        "quality_tags": list(SYSTEM_QUALITY_TAG_ORDER),
        # 用户标签别名表。不下发的话，用户手输「精品排版」时界面显示原文，
        # 保存后被后端归一成「精排」，下次打开标签就"变了"——静默不一致
        "user_tag_aliases": dict(USER_TAG_ALIASES),
        # 健康度显示名（含 emoji）。这是前端那份副本的最后一处——不下发的话
        # 「✅可用」这类词要在 core/models 与 health.js 各改一遍，漂了就是
        # 同一档两个名字。顺序即 models 里的定义序，界面下拉沿用
        "health_names": [{"value": h, "label": n} for h, n in HEALTH_NAMES.items()],
        # 「需要动手」的档。与词表同理：前端要判「这次变坏了哪几条」，而「哪些档
        # 算坏」是语义、不是显示——前端另抄一份的话，多一个档就少报一批，且不报错
        "health_needs_action": list(HEALTH_NEEDS_ACTION),
    }


@router.get("/stats")
def stats(st=Depends(get_store)):
    return st.stats()


@router.get("/detail")
def get_detail(url: str, st=Depends(get_store)):
    src = st.get_source(url)
    if not src:
        raise HTTPException(404, "源不存在: %s" % url)
    return {"source": src, "last_check": st.last_check(url),
            "system_tags_locked": st.is_system_tags_locked(url)}


@router.get("/exists")
def source_exists(url: str, st=Depends(get_store)):
    """查域名是否已存在。新建书源保存前调用，用于阻止静默覆盖。

    比复用 /detail 再解析 404 错误串更稳（api/client.js 抛的是字符串错误）。
    """
    # get_source 内部会做 _normalize_url（去空白、去尾部斜杠、转小写），
    # 所以这里直接传原始 url 即可，https://a.com 与 https://A.com/ 会命中同一源。
    src = st.get_source(url)
    if not src:
        return {"exists": False, "name": ""}
    return {"exists": True, "name": str(src.get("bookSourceName", "") or "")}


@router.post("/save")
def save_source(body: SourceSave, st=Depends(get_store)):
    from core.sanitize import clean_source

    src = dict(body.source or {})
    url = str(src.get("bookSourceUrl", "") or "").strip()
    if not url:
        raise HTTPException(400, "bookSourceUrl 不能为空")
    clean_source(src)
    was_locked = st.is_system_tags_locked(url)
    st.upsert_sources([src])
    if body.lock_system_tags:
        st.set_system_tags_override([url], src.get("bookSourceGroup", "") or "")
    elif was_locked:
        st.clear_system_tags_override([url])
    st.set_user_tags([url], body.user_tags or [])
    return {"ok": True, "url": url}


@router.post("/tags")
def patch_tags(body: TagPatch, st=Depends(get_store)):
    # 加标签 / 去标签，绝不覆盖其他标签。
    added = st.add_user_tags(body.urls, body.add)
    removed = st.remove_user_tags(body.urls, body.remove)
    return {"added": added, "removed": removed}


@router.post("/tags/rename")
def rename_tag(body: TagRename, st=Depends(get_store)):
    n = st.rename_user_tag(body.old, body.new)
    if not n:
        raise HTTPException(400, "标签不存在、为空或不是用户标签")
    return {"updated": n}


@router.post("/tags/merge")
def merge_tags(body: TagMerge, st=Depends(get_store)):
    n = st.merge_user_tags(body.sources, body.target)
    if not n:
        raise HTTPException(400, "没有可合并的用户标签")
    return {"updated": n}


@router.post("/tags/delete")
def delete_tag(body: TagDelete, st=Depends(get_store)):
    n = st.delete_user_tag(body.tag)
    if not n:
        raise HTTPException(400, "标签不存在或不是用户标签")
    return {"updated": n}


@router.post("/tags/normalize")
def normalize_tags(st=Depends(get_store)):
    return {"updated": st.normalize_user_tags()}


@router.post("/delete")
def soft_delete_sources(body: SourceDeleteIn, st=Depends(get_store)):
    # 软删除：UI 永不硬删。软删的源不再进导出，可随时恢复；
    # 整条 raw_json 会追加到 data/backups/deleted.jsonl（一行一次删除操作），
    # 彻底删除由使用者在该文件层面处理。
    #
    # urls 从查询串换成 body：实测约 1600 条 / 57KB 通过、2000 条 / 72KB 被 400 拒绝，
    # 而全库 3850 条约 139KB——「全选全部」正好会撞上。批量数据本来也不该塞进 URL。
    # 旧的 DELETE /sources 直接替换掉、不留兼容层——唯一调用方是前端，同一次改动里一起改
    keys = [u.strip() for u in (body.urls or []) if u and u.strip()]
    n, snapshot = st.soft_delete(keys, body.reason)
    return {
        "deleted": n,
        "snapshot": snapshot,
        "hint": "已软删除（不会再导出到 App）。彻底删除请处理 deleted.jsonl 里对应的那条记录。",
    }


@router.post("/restore")
def restore_sources(body: dict, st=Depends(get_store)):
    """按**行 id** 恢复回收站里的行。

    粒度是行 id 而不是 URL：同一个 URL 在回收站里可以有多份历史版本，按 URL 恢复会含糊——恢复哪一份？

    返回体带 `blocked`：那些行对应的 URL 已经有**在用**的版本，得先删掉在用的
    那条才能恢复。不静默顶替。
    """
    return st.restore(body.get("ids") or [])


@router.post("/purge")
def purge_deleted(st=Depends(get_store)):
    """清空回收站——把里面的行**彻底删掉**（全仓唯一的硬删除路径）。

    删之前由 `Store.purge_deleted` 先落一份快照（含 group_name / user_tags 等，
    只存 raw_json 会丢这两样）。快照路径随返回体给出，界面上要显示出来——
    **这是不可逆操作，用户得知道回滚点在哪**。
    """
    return st.purge_deleted()


@router.get("/deleted")
def list_deleted(limit: int = Query(200, ge=1, le=1000),
                 offset: int = Query(0, ge=0), st=Depends(get_store)):
    return {"total": st.count_deleted(), "items": st.list_deleted(limit, offset)}


# ---------------------------------------------------------------- 名称清洗
# 三步走：preview（只读建议）→ apply（改名，返回旧名）→ undo（回写旧名）。
# 写路径**不共用 `save_source`**：那条会 `set_user_tags` 整组覆盖，漏传就把标签
# 清空。改名会同时更新 raw_json 与 fingerprint 列，
# 见 `Store.set_source_name`。清洗判据在 config/name_clean.json（core/name_clean 加载）。


@router.get("/names/rules")
def get_name_rules():
    from core.name_clean import load_config
    config = load_config()
    return {"config": config}


@router.post("/names/rules/preview")
def preview_name_rules(body: NameRulesPreviewIn, st=Depends(get_store)):
    from core.name_clean import clean_source_name, clean_sources, load_config

    try:
        rules = [rule.model_dump() for rule in body.rules]
        builtin = [rule for rule in load_config()["rules"] if rule.get("enabled", True)]
        sample = clean_source_name(body.sample, builtin + rules)
        pairs = st.name_pairs()
        matches = clean_sources(
            [{"bookSourceUrl": row["url"], "bookSourceName": row["name"]}
             for row in pairs], rules=rules)
        matched = [row for row in matches if row["changed"]]
        labels = {rule["id"]: rule["name"] for rule in rules}
        labels["no_safe_fallback"] = "清理结果为空，已保留原名称"
        return {"sample": sample, "matches": matched[:100],
                "match_count": len(matched), "reason_labels": labels}
    except (ValueError, re.error) as exc:
        raise HTTPException(400, str(exc))


@router.post("/names/preview")
def preview_names(body: NamePreviewIn, st=Depends(get_store)):
    """名称清洗预演：按项目配置中的正则规则只读生成建议。"""
    from core.name_clean import clean_sources, load_config

    rows = st.name_pairs(body.urls)
    config = load_config()
    items = clean_sources(
        [{"bookSourceUrl": r["url"], "bookSourceName": r["name"]} for r in rows],
        rules=config["rules"])
    changed = [i for i in items if i["changed"]]
    labels = {rule["id"]: rule["name"] for rule in config["rules"]}
    labels["no_safe_fallback"] = "清理结果为空，已保留原名称"
    final = collections.Counter(str(i["new_name"]).strip() for i in items)
    for item in changed:
        item["collides"] = final[str(item["new_name"]).strip()] > 1
    return {"items": changed, "total": len(rows), "changed": len(changed),
            "reason_labels": labels}


@router.post("/names/apply")
def apply_names(body: NameApplyIn, st=Depends(get_store)):
    """应用改名，返回 `prev`（旧名 + 地址）供撤销原样回写。

    名称为空的一律跳过：那会让列表上出现一条没有名字的源，而这是不可逆的观感损失。
    """
    prev, applied, missing = [], 0, 0
    for ch in body.changes:
        name = str(ch.name or "").strip()
        if not name:
            continue
        old = st.set_source_name(ch.url, name)
        if old is None:
            missing += 1
            continue
        prev.append({"url": ch.url, "name": old})
        applied += 1
    return {"applied": applied, "missing": missing, "prev": prev}


@router.post("/names/undo")
def undo_names(body: NameUndoIn, st=Depends(get_store)):
    """撤销改名：拿 `apply` 返回的 `prev` 回写旧名。只还原名字，不碰标签/备注。"""
    restored, missing = 0, 0
    for ch in body.prev:
        old = st.set_source_name(ch.url, str(ch.name or ""))
        if old is None:
            missing += 1
        else:
            restored += 1
    return {"restored": restored, "missing": missing}


# ---------------------------------------------------------------- 合并重复源
# 判据（同站点 + 行为指纹相同）在 services/merge_sources 里**重算**，不信前端传来的
# 分组：前端只是入口，而这一步是删源。跨站点 / 规则不同 → 400 并说明原因。


@router.post("/merge")
def merge_sources(body: MergeIn, st=Depends(get_store)):
    """合并一组重复源。`dry_run=true` 时只返回「将发生的三件事」，不写库。"""
    from services.merge_sources import MergeRejected, merge

    try:
        return merge(st, body.keep, body.drop, merge_tags=body.merge_tags,
                     merge_comment=body.merge_comment, dry_run=body.dry_run)
    except MergeRejected as e:
        raise HTTPException(400, str(e))


@router.post("/merge/undo")
def merge_undo(body: MergeUndoIn, st=Depends(get_store)):
    """撤销一次合并。四个字段全部来自 merge 的返回体，别让调用方自己推算。"""
    from services.merge_sources import undo

    return undo(st, body.keep, body.restore_urls, body.tags_added, body.prev_comment)


@router.get("/dups")
def list_dups(
    kinds: str = Query("mergeable", description="rules/mergeable/mirror/host/name，逗号分隔"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    st=Depends(get_store),
):
    """重复源分组（**只读**）。

    只有 `mergeable`（同站点 + 行为指纹相同）带动作，其余四档是给人判断的线索。
    分组与判据全部来自 `core.dups`——CLI 的 `dups` 命令用同一份，**不在前端重算**。

    每次请求都重算全库（实测 mergeable 档约 0.1s，加读库共半秒上下）：这类清单是
    「翻一遍做决定」用的，不值得为它加缓存层，而缓存一旦与实际库不同步，用户会照着
    过期的分组删源。
    """
    from core.dups import DUP_KINDS, find_groups, summarize_by_kind

    want = tuple(k.strip() for k in str(kinds or "").split(",") if k.strip())
    if not want:
        want = ("mergeable",)
    unknown = [k for k in want if k not in DUP_KINDS]
    if unknown:
        raise HTTPException(400, "未知的分组类型：%s（可选 %s）"
                            % ("、".join(unknown), "、".join(DUP_KINDS)))
    groups = find_groups(st.export_sources(), checks=st.checks_map(), kinds=want)
    return {"summary": summarize_by_kind(groups), "total": len(groups),
            "offset": offset, "groups": groups[offset:offset + limit]}
