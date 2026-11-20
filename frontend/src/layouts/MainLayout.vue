<script setup>
import { provide } from "vue";
import SourcesView from "../views/SourcesView.vue";
import SourceWorkspaceDrawer from "../components/SourceWorkspaceDrawer.vue";
import { createSourceWorkspace, SOURCE_WORKSPACE_KEY } from "../composables/useSourceWorkspace";

// 「任务」「诊断」两个页面已并入书源页；应用保持单页面，调试通过覆盖层打开。
// 设置入口随单页收进书源页工具栏：顶栏只剩标题/状态，没有承载独立动作。
const workspace = createSourceWorkspace();
provide(SOURCE_WORKSPACE_KEY, workspace);
</script>

<template>
  <div class="app-shell">
    <div class="app-body">
      <main class="app-main">
        <SourcesView />
      </main>
    </div>

    <SourceWorkspaceDrawer />
  </div>
</template>
