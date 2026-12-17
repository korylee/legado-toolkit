# -*- coding: utf-8 -*-
"""由 services/add_source.py 拆分而来。"""

import copy

from core.constants import *
from core.fetch import make_search_url_template


def new_source_shell(source_url: str = "", source_name: str = "",
                     source_type: int = 0, group: str = "") -> dict:
    """空书源壳：新源与整源重写的唯一构造入口。

    ``header`` 必须写进源壳：源缺 UA 时 App 与本地校验各补各的默认 UA，
    验收时的请求头就会与保存后发出去的不同。已有草稿重写时由调用方以它打底
    再覆盖原字段，保留用户自己的 ``header``。
    """
    return {
        "bookSourceName": str(source_name or ""),
        "bookSourceType": int(source_type or 0),
        "bookSourceUrl": str(source_url or ""),
        "bookSourceGroup": str(group or ""),
        "bookSourceComment": "",
        "searchUrl": "",
        "ruleSearch": {},
        "ruleBookInfo": {},
        "ruleToc": {},
        "ruleContent": {},
        "enabled": True,
        "enabledCookieJar": False,
        "enabledExplore": False,
        "loginCheckJs": "",
        "loginUrl": "",
        "concurrentRate": 1,
        "weight": 0,
        # **JSON**：App 用 GSON 解这个字段（`BaseSource.getHeaderMap`），行式串会被整块跳过
        "header": json.dumps({"User-Agent": DEFAULT_UA}, ensure_ascii=False),
        "jsLib": "",
        "customButton": False,
        "lastUpdateTime": 0,
        "respondTime": 0,
        "customOrder": 0,
        "exploreUrl": "",
        "ruleExplore": {},
        "variableComment": "",
        "eventListener": False,
    }


def seed_source_shell(base=None, *, source_url: str = "", source_name: str = "",
                      source_type: int = 0, group: str = "") -> dict:
    """以空书源壳打底合并草稿：原字段/header 优先，缺 UA 时补上默认 UA。

    验收时 `request_headers()` 会给缺 UA 的源补 `DEFAULT_UA`，补进源里才能保证
    验收与保存后的请求头一致；已配置的请求头（包括自定义 UA）原样保留。
    """
    from core.fetch import merge_header_text, parse_source_header

    source = new_source_shell(source_url, source_name, source_type, group)
    if isinstance(base, dict) and base:
        source.update(copy.deepcopy(base))
    raw = source.get("header")
    headers, why = parse_source_header(raw)
    if not why:
        if any(k.lower() == "user-agent" for k in headers):
            if isinstance(raw, dict):
                # 对象形态的 header 不是 Legado 字段要的字符串：原样值序列化，不丢 UA。
                source["header"] = json.dumps(headers, ensure_ascii=False)
        else:
            merged, merge_why = merge_header_text(raw, {"User-Agent": DEFAULT_UA})
            if not merge_why:
                source["header"] = merged
    return source


def build_source(url: str, keyword: str, analysis: dict,
                 source_name: str, source_type: int,
                 group: str = "📖新增源") -> dict:
    """组装 Legado 书源 JSON。"""
    domain = urllib.parse.urlparse(url).netloc
    source = new_source_shell("https://" + domain, source_name, source_type, group)
    source["bookSourceComment"] = (
        f"由 add_source.py 自动生成\n搜索URL: {url}\n"
        f"[自动推断] {analysis['note']}".strip()
    )
    source["searchUrl"] = make_search_url_template(url, keyword)
    source["ruleSearch"] = {
        "bookList": analysis["bookList"],
        "name": analysis["name"],
        "bookUrl": analysis["bookUrl"],
        "author": analysis["author"],
        "coverUrl": analysis["coverUrl"],
        "intro": analysis["intro"],
    }
    # 漫画源要满宽显示：上游 `ContentRule.imageStyle` 默认「居中」、`FULL` 才是最大宽度，
    # 而条漫图窄一分就难读。这是**按类型可推导的配置**（不是规则，AI 不必提议），
    # 所以在这里按 `bookSourceType` 补，不进 `FILL_SPECS`（AGENTS #13）。
    source["ruleContent"] = {"imageStyle": "FULL"} if source_type == 2 else {}
    return source
def load_sources(path: str) -> list:
    """读取书源 JSON（文件可能是数组，也可能带 sources 键）。"""
    if not path or not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("sources"), list):
        return data["sources"]
    return []


def save_sources(path: str, sources: list) -> None:
    """写回书源 JSON（保持数组格式，缩进 2）。"""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sources, f, ensure_ascii=False, indent=2)

