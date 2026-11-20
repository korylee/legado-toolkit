// `generate_source` 结果体的读法（明细弹窗用）。
//
// 键名取**源里的那个键**（`bookList` / `chapterName`…），不是我们的字段名——
// 用户要拿它对着源 JSON 看。表单落框那份在 `GenerateSourcePanel`，走的是
// `result.source` 整包替换，不经过这里（两处读的是同一次生成的不同侧面）。
import { STEP_LABELS } from "./steps.js";

const RULE_KEYS = {
  book_list: "bookList", book_url: "bookUrl", name: "name", author: "author",
  intro: "intro", cover_url: "coverUrl", kind: "kind", word_count: "wordCount",
  last_chapter: "lastChapter",
  chapter_list: "chapterList", chapter_name: "chapterName", chapter_url: "chapterUrl",
  content: "content", webJs: "webJs",
};

/** 四段的最终规则，铺平成 {step, key, rule} 行。结果体没到给空表。 */
export function generateRuleRows(result) {
  const stages = (result && result.stages) || [];
  return stages.flatMap((s) => (s.fields || [])
    .filter((f) => f && f.rule)
    .map((f) => ({
      step: STEP_LABELS[s.stage] || s.stage || "",
      key: RULE_KEYS[f.field] || f.field,
      rule: String(f.rule),
    })));
}

/** 结论一句：通过 / 停在**后端原话**（AGENTS #4：原因不压成「失败」）。
 *  结果体还没到（在跑、取消、服务侧失败）给空串——那时状态行已经说了。 */
export function generateConclusion(result) {
  if (!result || typeof result.passed !== "boolean") return "";
  return result.passed
    ? "四段全部通过"
    : `停在：${result.stop_reason || "未通过"}`;
}

/** 失败时**没跑到的段**：结果体只记跑到的那几段，后面的一律算没跑到。 */
export function generateUnrun(result, stageNames) {
  const ran = ((result && result.stages) || []).length;
  return (stageNames || []).slice(ran)
    .map((n) => STEP_LABELS[n] || n)
    .join("、");
}
