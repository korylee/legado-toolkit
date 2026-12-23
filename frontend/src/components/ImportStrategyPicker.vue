<script setup>
// 同 URL 不同规则时的冲突策略（导入弹窗与仓库导入抽屉共用）。
defineProps({
  modelValue: { type: String, default: "keep" },
  note: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue"]);
</script>

<template>
  <div class="conflict-options">
    <span class="conflict-label">同 URL 不同规则</span>
    <div>
      <el-radio-group
        :model-value="modelValue"
        @update:model-value="emit('update:modelValue', $event)"
      >
        <el-radio value="keep">保留现有的，导入的进待审</el-radio>
        <el-radio value="overwrite">用导入的覆盖</el-radio>
      </el-radio-group>
      <div v-if="note" class="muted conflict-note">
        覆盖只换规则，不清掉用户标签；被替换的版本会留存以便回查。
      </div>
    </div>
  </div>
</template>

<style scoped>
.conflict-options {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.conflict-label {
  color: var(--el-text-color-regular);
  font-size: 13px;
}
.conflict-note {
  margin-top: 4px;
}
</style>
