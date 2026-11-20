// 规则原文 → 可在材料里搜索的词。
//
// 「点规则框 → 看页面上的选择器」只做一个可搜的提示：规则里 <js> / JSONPath
// 不产生选择器；Legado 简写 class.x / id.x / tag.x / text.x 取点号后面的词，
// 其余取第一段选择器。找不到够长的词返回空串（调用侧据此不跳转）。
export function selectorSearchTerm(rule) {
  const raw = String(rule == null ? "" : rule).trim();
  if (!raw || raw.startsWith("<js>") || raw.startsWith("@js:") || raw.startsWith("$.")) return "";
  const first = raw.split("@")[0].split("##")[0].trim();
  if (!first) return "";
  const m = /^(?:class|id|tag|text)\.(.+)$/.exec(first);
  const term = (m ? m[1] : first).trim();
  return term.length >= 2 ? term : "";
}
