<!-- 调试步骤条：几步横排、各带状态圆点与结论芯片。**判据不在本组件里**
     （在 `utils/stepStrip`），这里只把条目摆出来。调试工作台与编辑页用的是同一份，
     所以同一次调试在两处显示的颜色与结论必然一致。 -->
<script setup>
defineProps({
  //: `utils/stepStrip.stripItems` 的产物
  items: { type: Array, default: () => [] },
  //: 当前显示的那一步（步名）
  current: { type: String, default: "" },
});
const emit = defineEmits(["select"]);
</script>

<template>
  <div class="step-strip">
    <div class="step-strip-tabs">
      <button
        v-for="item in items"
        :key="item.name"
        type="button"
        class="step-tab"
        :class="{ active: item.name === current }"
        :title="item.title"
        @click="emit('select', item.name)"
      >
        <i class="dot" :class="item.dot"></i>
        <span class="step-tab-label">{{ item.label }}</span>
        <el-tag
          v-if="item.verdict"
          size="small"
          effect="plain"
          :type="item.verdict.type"
          class="step-tag"
          >{{ item.verdict.label }}</el-tag
        >
        <el-tag
          v-if="item.diff"
          size="small"
          effect="plain"
          :type="item.diff.type"
          class="step-tag"
          >{{ item.diff.label }}</el-tag
        >
      </button>
    </div>
  </div>
</template>

<style scoped>
.step-strip {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 0 2px;
}
.step-strip-tabs {
  display: flex;
  flex-direction: row;
  gap: 6px;
  min-width: 0;
  overflow-x: auto;
}
.step-tab {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: 0 0 auto;
  padding: var(--app-space-2) 9px;
  border: 1px solid transparent;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-text-secondary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.step-tab:hover {
  background: var(--el-fill-color-light, var(--el-fill-color-light));
}
.step-tab.active {
  border-color: var(--el-color-primary-light-5, #a0cfff);
  background: var(--el-color-primary-light-9, var(--el-color-primary-light-9));
  color: var(--app-primary);
}
.step-tab-label {
  min-width: 0;
  flex: 0 0 auto;
}
</style>

<style>
/* 抽屉与对话框都 teleport 到 body，内部结构的样式只能写在 scoped 之外（AGENTS #15），
   且只用 .step-tab 前缀限定，避免影响别处 */
.step-tab .step-tag {
  margin-left: 4px;
  transform: scale(0.85);
}
</style>