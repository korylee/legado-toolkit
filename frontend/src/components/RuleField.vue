<!-- 规则行：输入框 + 结论行。**这里没有按钮**——快验、AI 补全都是**步骤级**的动作
      （成本与粒度都按步骤算），字段只回答一个问题：「这一条取到了什么」。

      结论由宿主（编辑页）算好、经 `provide('ruleFacts')` 给进来：
      字段自己再存一份事实就是两个事实源，两边迟早各说一套。
      没有这个 provide 时（单独复用本组件）就只显示输入框。 -->
<script setup>
import { computed, inject } from "vue";

const props = defineProps({
  //: 规则原文（v-model）
  modelValue: { type: String, default: "" },
  //: 规则字段路径，如 `ruleSearch.bookList`——结论按它认行
  field: { type: String, required: true },
  label: { type: String, default: "" },
  placeholder: { type: String, default: "" },
  type: { type: String, default: "input" },   // input | textarea
  rows: { type: Number, default: 3 },
});
const emit = defineEmits(["update:modelValue"]);

//: 宿主的三个能力：这一行的结论 / 这行值是不是「未改过的建议」/ 规则改过了
const facts = inject("ruleFacts", null);

const fact = computed(() => (facts ? facts.factOf(props.field) : null));
const suggested = computed(
  () => (facts ? facts.isSuggested(props.field, props.modelValue) : false),
);
const assistantChanged = computed(
  () => (facts && typeof facts.isAssistantChanged === "function"
    ? facts.isAssistantChanged(props.field) : false),
);

function onInput(value) {
  emit("update:modelValue", value);
  // 规则一改，上一次的结论就不作数了（它描述的是旧规则）；宿主会重验这一条
  if (facts) facts.touched(props.field);
}

//: 聚焦输入框 = “我要看这条选择器选中的东西”：把当前规则交给宿主去材料里定位
function onFocus() {
  if (props.type === "textarea") return;   // 文本域（webJs）不是选择器
  if (facts && typeof facts.inspect === "function") facts.inspect(props.modelValue);
}
</script>

<template>
  <el-form-item :label="label">
    <el-input
      :model-value="modelValue"
      :class="{ 'is-suggested': suggested, 'is-ai-changed': assistantChanged }"
      :type="type === 'textarea' ? 'textarea' : 'text'"
      :rows="rows"
      :autosize="type === 'textarea' ? { minRows: rows, maxRows: 8 } : false"
      :placeholder="placeholder"
      @focus="onFocus"
      @update:model-value="onInput"
    />
    <!-- 结论行**默认不摆**：取到了什么去右栏看（「结果」档就是为这件事存在的，
         再多值和量都在那里对齐）。字段下面再挂一行同义的数字/首例等于同一件事说两遍，
         而且那一行和输入框一样重，读起来像「第二个值」。
         仍要显示的只有两种：**错误原因**（右栏没有它的落点，AGENTS #4 要求它可见）
         与 AI 建议标记。 -->
    <div v-if="fact || suggested || assistantChanged" class="rf-bar">
      <template v-if="fact">
        <span v-if="fact.error" class="rf-fact is-bad">{{ fact.error }}</span>
        <span v-if="suggested" class="rf-suggest" title="当前值就是 AI 的建议值；你一改，这个标记就消失">建议</span>
      </template>
      <span v-if="assistantChanged" class="rf-ai" title="本次助手修改过这条规则；保存后清掉标记">AI 修改</span>
      <slot />
    </div>
  </el-form-item>
</template>

<style scoped>
.rf-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  width: 100%;
  margin-top: 2px;
}
/* 量：贴着字段名出现，不带单位（单位由字段本身给出） */
.rf-qty {
  display: inline-block;
  min-width: 22px;
  text-align: center;
  padding: 0 5px;
  border-radius: 3px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 12px;
  font-family: Consolas, Monaco, monospace;
}
.rf-qty.zero { background: #fef0f0; color: var(--el-color-danger); }
.rf-fact {
  font-size: 12px;
  color: var(--el-color-success-dark-2);
  /* 一条值可能很长（正文样本几千字）：单行截断，全文在 title 里 */
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rf-fact.is-bad { color: var(--el-color-danger); white-space: normal; }
.rf-suggest {
  font-size: 12px;
  padding: 0 6px;
  border-radius: 3px;
  background: var(--el-color-info-light-9);
  color: var(--el-text-color-secondary);
}
/* 悬停给全文：缩略占位，细节按需 */
.tt { border-bottom: 1px dashed var(--el-border-color); cursor: help; }
/* 建议值底纹：只标记「当前值就是建议值」，用户一改即消失 */
.is-suggested :deep(.el-input__wrapper),
.is-suggested :deep(.el-textarea__inner) {
  background: var(--el-color-success-light-9);
  box-shadow: 0 0 0 1px var(--el-color-success-light-5) inset;
}
.rf-ai {
  font-size: 12px;
  padding: 0 6px;
  border-radius: 3px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}
.is-ai-changed :deep(.el-input__wrapper),
.is-ai-changed :deep(.el-textarea__inner) {
  box-shadow: 0 0 0 1px var(--el-color-primary-light-5) inset;
}
</style>