<!-- 「结果」档：这一步到底取到了什么——表头贴判定与规模，中间是样本，表尾是量。
     **判据全在 `utils/stepResultView`**（形状与措辞），这里只摆 DOM：三种主体各一段，
     页面里不再按步骤写第二套判断。 -->
<script setup>
import { computed, ref, watch } from "vue";

import { stepResultView } from "../utils/stepResultView";

const props = defineProps({
  //: 结果体里的这一步（与 `debugStepResult` 读的是同一份）
  step: { type: Object, default: null },
});
//: 正文段落点开看全文 → 交给宿主切到「正文全文」档（原型：各截 40 字，点开看全文）
const emit = defineEmits(["open-material"]);

const view = computed(() => stepResultView(props.step || {}));
const subject = computed(() => view.value.subject);
const redirect = computed(() => view.value.redirect || null);
const redirectFrom = computed(() => {
  const from = String((props.step && props.step.url) || "").trim();
  return from && redirect.value && from !== redirect.value.to ? from : "";
});

//: 条目表的「看全部」：只在引擎给的条目多于列出来的样本时出现；换步即收起
const expanded = ref(false);
watch(() => props.step, () => { expanded.value = false; });
const allRows = computed(() => subject.value.allRows || []);
const shownRows = computed(() => (expanded.value ? allRows.value : subject.value.rows));
const canExpand = computed(() =>
  subject.value.kind === "table" && allRows.value.length > subject.value.rows.length);

/** 键值表的取值与正文段落都截断（原型：详情 intro 首 40 字、正文各截 40 字），悬停给全文 */
function clip(value, size = 40) {
  const text = String(value == null ? "" : value);
  return text.length > size ? `${text.slice(0, size)}…` : text;
}
</script>

<template>
  <div class="srv srv-card">
    <div class="srv-head">
      <el-tag v-if="view.verdictTag" :type="view.verdictTag.type" size="small" effect="dark">
        {{ view.verdictTag.label }}
      </el-tag>
      <span v-if="view.reason" class="srv-reason">{{ view.reason }}</span>
      <span class="srv-grow"></span>
      <span v-if="view.scale" class="srv-scale">
        <b v-if="view.scale.strong">{{ view.scale.strong }}</b>
        <span v-if="view.scale.rest" class="srv-muted">{{ view.scale.rest }}</span>
      </span>
    </div>

    <div v-if="redirect" class="srv-redirect">
      <span class="srv-redirect-label">重定向{{ redirect.code ? " · " + redirect.code : "" }}</span>
      <span class="srv-redirect-url" :title="redirect.to">
        <template v-if="redirectFrom">{{ redirectFrom }} → </template>{{ redirect.to }}
      </span>
    </div>

    <table v-if="subject.kind === 'table'" class="srv-table">
      <thead>
        <tr><th v-for="col in subject.columns" :key="col.key">{{ col.label }}</th></tr>
      </thead>
      <tbody>
        <tr v-for="(row, i) in shownRows" :key="i" :class="{ 'srv-gap': row.__gap }">
          <td v-if="row.__gap" :colspan="subject.columns.length">
            … 中间 {{ row.__gap }} 条未列出
          </td>
          <template v-else>
            <td v-for="col in subject.columns" :key="col.key"
                :class="{ 'srv-bad': !row[col.key] }">{{ row[col.key] || "—" }}</td>
          </template>
        </tr>
        <tr class="srv-sum">
          <td v-for="(cell, i) in view.columnTotals" :key="i"
              :class="{ 'srv-bad': cell.bad }">{{ cell.text }}</td>
        </tr>
      </tbody>
    </table>

    <table v-else-if="subject.kind === 'pairs' && subject.items.length" class="srv-table srv-pairs">
      <tbody>
        <tr v-for="(item, i) in subject.items" :key="i">
          <td class="srv-key">{{ item.key }}</td>
          <td :class="{ 'srv-bad': !item.value }" :title="item.value || ''">
            {{ clip(item.value) || "—" }}
          </td>
        </tr>
      </tbody>
    </table>

    <template v-else-if="subject.kind === 'text'">
      <p v-if="subject.first" class="srv-line" title="点开看全文"
         @click="emit('open-material', 'content')">
        <span class="srv-muted">首段</span>{{ clip(subject.first) }}
      </p>
      <p v-if="subject.last" class="srv-line" title="点开看全文"
         @click="emit('open-material', 'content')">
        <span class="srv-muted">末段</span>{{ clip(subject.last) }}
      </p>
      <p v-if="!subject.first" class="srv-none">没有取到正文文本</p>
    </template>

    <p v-else class="srv-none">事件里没有记到字段值</p>

    <div v-if="view.foot || view.totals.length || canExpand" class="srv-foot">
      <span>{{ view.foot || view.totals.join(" · ") }}</span>
      <el-button v-if="canExpand" link type="primary" size="small" @click="expanded = !expanded">
        {{ expanded ? "收起" : "看全部" }}
      </el-button>
    </div>
  </div>
</template>

<style scoped>
.srv { font-size: 12px; }
/* 结果卡有**自己的边界**：它是右栏的一档内容，不是右栏的背景。
   原型 `.resultview` 就是这么一块（白底 + 细边），混进右栏底色就看不出「这是个结果」 */
.srv-card {
  background: var(--app-surface);
  border: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  border-radius: 4px;
  overflow: hidden;
}
/* 表头：判定在左、规模在右，**两端对齐**——挤成一行居中会读成一坨 */
.srv-head {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 8px 10px;
  border-bottom: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
}
.srv-reason { color: var(--app-text, var(--el-text-color-primary)); }
/* 重定向事实单独一行：它是请求事实，不混进判定/条目表，也不占第二个页签 */
.srv-redirect {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  padding: 6px 10px;
  border-bottom: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  font-size: 12px;
  line-height: 1.5;
}
.srv-redirect-label { color: var(--el-color-warning-dark-2); white-space: nowrap; }
.srv-redirect-url { color: var(--el-text-color-regular); word-break: break-all; }
.srv-grow { flex: 1 1 auto; }
.srv-scale { white-space: nowrap; }
.srv-scale b { font-size: 13px; }
.srv-muted { color: var(--el-text-color-secondary); }
/* 表格行距按原型 4px 8px 走：2px 6px 是贴着边框的，表格线挤成一片，观感廉价 */
.srv-table {
  width: 100%; border-collapse: collapse; font-size: 12px;
  /* 表格不贴着卡片边：靠一遍空白，读起来是「卡片里有张表」而不是「一张表被框住」 */
  margin: 0; padding: 0;
}
.srv-table th, .srv-table td {
  border-bottom: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  border-right: none; border-left: none;
  padding: 5px 10px; text-align: left; vertical-align: top; word-break: break-all;
}
.srv-table tr:last-child th, .srv-table tr:last-child td { border-bottom: none; }
.srv-table th { background: var(--el-fill-color-lighter, #fafafa); font-weight: 500; }
/* 表尾量：与列对齐的同一张表里，量/样本/判定不用四处找；
   **给底色**——它装的是量不是数据，不区分会被当成最后一条数据 */
.srv-sum td {
  background: var(--el-fill-color-lighter, #fafafa);
  color: var(--el-text-color-secondary);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.srv-gap td { color: var(--el-text-color-secondary); text-align: center; }
.srv-pairs .srv-key { color: var(--el-text-color-secondary); width: 6.5em; }
.srv-bad { color: var(--el-color-danger); }
.srv-line { margin: 0; padding: 6px 10px; line-height: 1.5; cursor: pointer; }
.srv-line:hover { background: var(--el-fill-color-lighter, #fafafa); }
.srv-line .srv-muted { margin-right: 6px; }
.srv-none { margin: 0; padding: 8px 10px; color: var(--el-text-color-secondary); }
.srv-foot {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 6px 10px;
  border-top: 1px solid var(--el-border-color-lighter, var(--el-border-color-lighter));
  margin: 0; color: var(--el-text-color-secondary);
}
</style>