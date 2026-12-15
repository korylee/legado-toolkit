<!-- 调试选项：**这次运行要什么**——关键词 / 本机引擎环境。
     跑整链与单步调试都读这一份（参数在 `useDebugSession` 单例里，与动作同源），
     顶栏只摆一个入口：不占常驻版面，也不把运行参数和编辑动作混在一行。 -->
<script setup>
import { computed } from "vue";

import { useDebugSession } from "../composables/useDebugSession";

const { query, budget, env, envLoading } = useDebugSession();

//: 这一行是**事实**不是选项：预算由后端配置、环境自检由本机实测，改不了
const facts = computed(() => {
  const parts = [];
  if (budget.value) parts.push(`预算 ${budget.value} 秒`);
  if (envLoading.value) parts.push("正在检查本机引擎环境");
  else if (env.value && !env.value.ok) parts.push("本机引擎环境未通过自检");
  return parts.join(" · ");
});
</script>

<template>
  <div class="dbg-opt">
    <div class="dbg-row">
      <span class="dbg-label">关键词</span>
      <el-input v-model="query" size="small" placeholder="跑整链时的搜索关键词，留空则不带" />
    </div>
    <p v-if="facts" class="dbg-facts">{{ facts }}</p>
  </div>
</template>

<style scoped>
.dbg-opt { display: flex; flex-direction: column; gap: 8px; }
.dbg-row { display: flex; align-items: center; gap: 8px; }
.dbg-label {
  flex: 0 0 auto; width: 4.5em;
  color: var(--el-text-color-secondary); font-size: 12px;
}
.dbg-row > :last-child { flex: 1 1 auto; min-width: 0; }
.dbg-facts {
  margin: 0; font-size: 12px; color: var(--el-text-color-secondary);
}
</style>