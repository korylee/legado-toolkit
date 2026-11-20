<!-- 调试选项：**这次运行要什么**——关键词 / 通道 / App IP。
     跑整链与单步调试都读这一份（参数在 `useDebugSession` 单例里，与动作同源），
     顶栏只摆一个入口：不占常驻版面，也不把运行参数和编辑动作混在一行。 -->
<script setup>
import { computed } from "vue";

import { useDebugSession } from "../composables/useDebugSession";

const { query, channel, host, budget, preflightState, env, envLoading } =
  useDebugSession();

//: 这一行是**事实**不是选项：预算由后端配置、环境自检与 App 预检由两侧各自实测，改不了
const facts = computed(() => {
  const parts = [];
  if (budget.value) parts.push(`预算 ${budget.value} 秒`);
  if (channel.value === "jvm") {
    if (envLoading.value) parts.push("正在检查本机引擎环境");
    else if (env.value && !env.value.ok) parts.push("本机引擎环境未通过自检");
  } else if (preflightState.value) {
    parts.push(`App 预检：${preflightState.value.state || "未知"}`);
  }
  return parts.join(" · ");
});
</script>

<template>
  <div class="dbg-opt">
    <div class="dbg-row">
      <span class="dbg-label">关键词</span>
      <el-input v-model="query" size="small" placeholder="跑整链时的搜索关键词，留空则不带" />
    </div>
    <div class="dbg-row">
      <span class="dbg-label">通道</span>
      <el-radio-group v-model="channel" size="small">
        <el-radio-button value="jvm">本机引擎</el-radio-button>
        <el-radio-button value="app">连 App</el-radio-button>
      </el-radio-group>
    </div>
    <div v-if="channel === 'app'" class="dbg-row">
      <span class="dbg-label">App IP</span>
      <el-input v-model="host" size="small" placeholder="如 192.168.1.5（App 通知栏里有）" />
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
.dbg-select { width: 100%; }
.dbg-facts {
  margin: 0; font-size: 12px; color: var(--el-text-color-secondary);
}
</style>