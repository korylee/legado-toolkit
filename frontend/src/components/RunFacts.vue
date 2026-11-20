<!-- 运行事实：一行 token（页面层 / 材料来源 / 渲染 / 登录态）+ 有异常才显示的告警条。
     判据与措辞全在 `utils/runFacts`（它复用 `debugMaterial` 与 `webviewCapability`），
     这里只摆 DOM——编辑页与调试视图挂的是同一份事实。 -->
<script setup>
import { computed } from "vue";

import { runFacts } from "../utils/runFacts";

const props = defineProps({
  //: 该步的页面对象（`pages[]` 里那一条）：层 / 材料来源 / 渲染事实都从它读
  page: { type: Object, default: null },
  //: 结果体：登录态、静态错配、WebView 能力边界从它读
  run: { type: Object, default: null },
  //: 工作区记着的调试材料（{ready, text, hint}）：通道 / 时间。与「材料来源」同一行摆
  material: { type: Object, default: null },
});

const facts = computed(() => runFacts({ run: props.run, page: props.page }));
//: 材料 + 运行事实合成一行：材料那条排头（没有材料时给那句为什么）
const tokens = computed(() => {
  const list = facts.value.tokens.slice();
  const m = props.material;
  if (!m) return list;
  const text = m.ready ? String(m.text || "") : String(m.hint || "");
  return text ? [{ text: "调试：" + text, hint: "" }, ...list] : list;
});
</script>

<template>
  <!-- 两样都没有就什么都不渲染：空壳会被读成「引擎没给」 -->
  <div v-if="tokens.length || facts.alerts.length" class="rf">
    <div v-if="tokens.length" class="rf-tokens">
      <span
        v-for="(token, i) in tokens"
        :key="i"
        class="rf-token"
        :title="token.hint || undefined"
        >{{ token.text }}</span
      >
    </div>
    <el-alert
      v-for="(alert, i) in facts.alerts"
      :key="i"
      class="rf-alert"
      type="warning"
      :closable="false"
      show-icon
      :title="alert.text"
      :description="alert.hint || undefined"
    />
  </div>
</template>

<style scoped>
.rf {
  margin: 0 0 var(--app-space-2);
}
/* 事实行：比结论安静（它是定语，不是判定），一行放不下就换行 */
.rf-tokens {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--app-text-secondary);
}
.rf-token {
  min-width: 0;
  word-break: break-all;
}
.rf-alert {
  margin-top: 6px;
}
/* 悬停/正文里的细节是一行一条：换行要保留，否则地址与原因会挤成一串 */
.rf-alert :deep(.el-alert__description) {
  white-space: pre-line;
}
</style>