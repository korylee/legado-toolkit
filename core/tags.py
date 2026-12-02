# -*- coding: utf-8 -*-
"""标签规范化、系统标签判定、系统/用户标签拆分。"""

from __future__ import annotations

import re
from typing import Iterable, List, Tuple

# 类型标签与 Legado 的 bookSourceType 一一对应（0/1/2/3），不含任何未定义类型
SYSTEM_TYPE_TAGS = {"📖小说", "🎧听书", "🎨漫画", "📥下载"}
# 有序定义：下发给 Web 前端与界面渲染都按这个顺序（set 无序，不能直接下发）。
# set 由元组派生，保证判定与展示用的是同一份定义。
#: 状态标签的顺序（结果轴：可用 / 待验证 / 已失效）。**只留结果**：站点拒绝
#: 或不稳定不再单独成档——访问条件（需翻墙 / 需登录）是 `attempts` 的派生事实，
#: 见 `SYSTEM_REQUIREMENT_TAG_ORDER`，不混进健康结果。旧写法由
#: `_is_legacy_system_segment` / `RETIRED_STATUS_TAG_RENAMES` 继续认（认不出的旧
#: 系统标签会被当用户标签固化，见下）。
#:
#: ⚠️ **它是判定表，不只是展示表**：`is_system_tag` 直接查它的派生 set，漏一个的
#: 后果不是"少显示一个标签"，而是那个标签被当成**用户标签**写进 `user_tags`
#: （用户可见、可编辑，且源修好之后不会自动清掉，导出分组会变成
#: 「📖小说,可用,证书问题」这种自相矛盾的状态）。`organizer.STATUS_GROUP_NAMES`
#: 是写出去的那一侧，两张表必须同集合——`tests/test_tags.py` 有一致性用例钉着。
SYSTEM_STATUS_TAG_ORDER: Tuple[str, ...] = (
    "可用",
    "待验证",
    "已失效",
)
RULE_INCOMPLETE_TAG = "规则不完整"
SYSTEM_QUALITY_TAG_ORDER: Tuple[str, ...] = (RULE_INCOMPLETE_TAG,)
#: 访问要求标签（来自 attempts 的派生事实；与结果状态并列）。
SYSTEM_REQUIREMENT_TAG_ORDER: Tuple[str, ...] = ("需翻墙", "需登录")
SYSTEM_STATUS_TAGS = set(SYSTEM_STATUS_TAG_ORDER)
SYSTEM_REQUIREMENT_TAGS = set(SYSTEM_REQUIREMENT_TAG_ORDER)
SYSTEM_QUALITY_TAGS = set(SYSTEM_QUALITY_TAG_ORDER)
SYSTEM_TAGS = (SYSTEM_TYPE_TAGS | SYSTEM_STATUS_TAGS
               | SYSTEM_REQUIREMENT_TAGS | SYSTEM_QUALITY_TAGS)

#: 已退役的状态标签词 → 现役词。**旧分组回读与存量迁移共用这一份。**
#:
#: 2026-09 档位重设计改了 AUTH / GFW 的措辞（「待验证 / 需验证」一字之差分不清）。
#: 与「合并档位」不同，这是**同一个状态的另一个写法**——所以凡是遇到旧词，
#: 就地换名即可，不需要（也不该）重新推断状态。
#:
#: 两个用途：
#:   - 存量 `sources.group_name` 的旧词已在当前管理库外部完成换名。
#:     不换的话前端 `splitSystemUser` 认不出（它拿的是新词表）→ 旧词会以
#:     **用户标签**的身份出现在标签列里，可编辑、可导出。
#:   - `_is_legacy_system_segment`：旧分组里的这些词不许漏成用户标签。
#:     「代理复检」这个裸形式是旧分组真出现过的写法，单列一条。
RETIRED_STATUS_TAG_RENAMES = {
    #: 2026-09-20 撤「证书问题」一档：校验收成 App 引擎之后它**产不出来**了——
    #: App 侧要么直接通过（它不校验证书信任链），要么报 TLS 阻断（→ 需翻墙）。
    #: 站点本身的问题仍在（`err_desc("cert")` 那句留作失败原因），只是不再单独成档。
    "证书问题": "待验证",
    "需验证": "待验证",
    "需登录": "待验证",
    "需翻墙": "待验证",
    "被墙": "待验证",
    "需代理复检": "待验证",
    "代理复检": "待验证",
}

# 用户标签别名映射：新源带进来的别名先归一，再按已有标签过滤。
# key 使用小写，值使用标准标签名。按需继续补充。
USER_TAG_ALIASES = {
    "h漫": "R18",
    "h漫画": "R18",
    "18禁": "R18",
    "18x": "R18",
    "成人": "R18",
    "涩图": "R18",
    "涩漫": "R18",
    "🔞": "R18",
    "精品排版": "精排",
    "排版好": "精排",
}

#: 系统默认用户标签：不依赖库内容就成立的用户标签白名单。
#: 外部导入只保留「这些 + 库里已有的用户标签（Store.known_user_tags()）」，
#: 其余直接清掉。用户手动编辑不受此限。
#: 顺序即默认展示顺序；增删要同步导入过滤的测试。
DEFAULT_USER_TAGS: Tuple[str, ...] = ("R18", "正版")

# 用户标签分隔符：逗号、分号、竖线
_USER_SPLIT_RE = re.compile(r"[,，;；|]+")
# 历史分组还可能用空格、斜杠、加号、& 作为分隔符
_LEGACY_SPLIT_RE = re.compile(r"[,，;；\s|+/&]+")
_STAR_RE = re.compile(r"[★☆]+")


def _clean(tag) -> str:
    return str(tag or "").strip().strip(",，;；|")


def _dedupe(items: Iterable[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in items:
        tag = _clean(raw)
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
    return out


def normalize_tags(value) -> List[str]:
    """规范化用户标签输入，保序去重。"""
    parts: List[str] = []
    if isinstance(value, (list, tuple, set)):
        for item in value:
            parts.extend(_USER_SPLIT_RE.split(str(item or "")))
    else:
        parts.extend(_USER_SPLIT_RE.split(str(value or "")))
    return _dedupe(parts)


def canonical_tag(tag: str) -> str:
    """把单个标签按别名表归一。"""
    clean = _clean(tag)
    if not clean:
        return ""
    return USER_TAG_ALIASES.get(clean.lower(), clean)


def canonical_tags(value) -> List[str]:
    """把标签列表规范加别名映射，保序去重。"""
    return _dedupe(canonical_tag(tag) for tag in normalize_tags(value))


def parse_group_tags(group: str) -> List[str]:
    """解析历史分组字符串，兼容空格/斜杠/星标等旧格式。"""
    return _dedupe(_LEGACY_SPLIT_RE.split(str(group or "")))


def is_system_tag(tag: str) -> bool:
    return _clean(tag) in SYSTEM_TAGS


def _is_legacy_system_segment(segment: str) -> bool:
    tag = _clean(segment)
    if not tag:
        return True
    if tag in SYSTEM_TAGS:
        return True
    stripped = _STAR_RE.sub("", tag).strip()
    stripped = stripped.strip("✅❌🌐🔒❓")
    if stripped in SYSTEM_TAGS:
        return True
    # 遗留系统标签写法：现役词表改名/收编后，旧分组字符串里还会遇到。
    # 漏认的后果不是显示错，而是被 `extract_user_tags_from_group` 当成
    # 用户标签写进 user_tags 且不再纠正。「需登录/需翻墙」虽已是现役名，
    # 也可能是旧数据里的写法，一并留在遗留集合。
    if stripped in {"失效", "需登录", "需翻墙", "被墙"} | set(
        RETIRED_STATUS_TAG_RENAMES
    ):
        return True
    if any(tag.startswith(prefix) for prefix in SYSTEM_TYPE_TAGS):
        return True
    if tag.startswith(("✅", "❌", "🌐", "🔒", "❓")):
        return True
    if all(ch in "✅❌🌐🔒❓★☆ " for ch in tag):
        return True
    return False


def split_system_user(tags) -> Tuple[List[str], List[str]]:
    """把标签列表拆成系统标签和用户标签。"""
    if isinstance(tags, str):
        tags = parse_group_tags(tags)
    ordered = _dedupe(tags or [])
    system: List[str] = []
    user: List[str] = []
    for tag in ordered:
        if is_system_tag(tag):
            system.append(tag)
        else:
            user.append(tag)
    return system, user


def merge_group(system_tags, user_tags) -> str:
    """合并系统标签和用户标签，保序去重。"""
    ordered = _dedupe(
        list(normalize_tags(system_tags)) + list(normalize_tags(user_tags))
    )
    return ",".join(ordered)


def extract_user_tags_from_group(group: str) -> List[str]:
    """从历史分组中提取非系统标签，兼容旧白名单标签。"""
    out: List[str] = []
    for segment in _LEGACY_SPLIT_RE.split(str(group or "")):
        tag = _clean(segment)
        if not tag or tag.startswith("命中"):
            continue
        tag = canonical_tag(tag)
        if tag and not _is_legacy_system_segment(tag):
            out.append(tag)
    return _dedupe(out)


def normalize_group(group: str) -> str:
    """把任意历史分组规范化为系统标签在前、用户标签在后。"""
    system, user = split_system_user(parse_group_tags(group))
    return merge_group(system, user)
