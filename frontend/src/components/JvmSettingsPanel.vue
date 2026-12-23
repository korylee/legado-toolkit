<template>
  <div class="jvm-panel">
    <section class="env-compact" :class="{ 'is-ok': readiness?.ok, 'is-error': readiness && !readiness.ok }">
      <div>
        <b>JVM 校验环境</b>
        <div class="env-status muted">
          <template v-if="checking">正在检查环境…</template>
          <template v-else-if="readiness">{{ readiness.ok ? "环境可用，可以开始校验" : "环境不可用，请处理下方问题" }}</template>
          <template v-else>尚未检查</template>
        </div>
      </div>
      <el-tag v-if="readiness" :type="readiness.ok ? 'success' : 'danger'" size="small">
        {{ readiness.ok ? "可用" : "不可用" }}
      </el-tag>
      <el-tag v-else size="small" type="info">待检查</el-tag>
    </section>

    <section class="daemon-compact" :class="{ 'is-busy': daemonStatus?.state === 'unresponsive' }">
      <div class="daemon-copy">
        <b>常驻校验引擎</b>
        <div class="muted">{{ daemonStateText }}</div>
        <div v-if="daemonStatus?.current_operation" class="daemon-owner">
          当前操作：{{ daemonStatus.current_operation.job_id || "无任务号" }} ·
          {{ daemonStatus.current_operation.chunk || "块未知" }} ·
          {{ daemonStatus.current_operation.source_name || "源名称未记录" }}
          <span v-if="daemonStatus.owner_age_seconds != null"> · 已运行 {{ daemonStatus.owner_age_seconds }} 秒</span>
        </div>
        <div v-for="job in daemonStatus?.active_jobs || []" :key="job.id" class="daemon-owner">
          {{ job.kind }}：{{ job.id }} · {{ job.phase || job.status }}
          <span v-if="job.total"> · {{ job.progress || 0 }}/{{ job.total }}</span>
        </div>
        <div v-if="daemonStatus && !daemonStatus.stop_allowed" class="muted">
          {{ daemonStatus.stop_reason }}
        </div>
      </div>
      <div class="daemon-actions">
        <el-button size="small" link :loading="daemonStatusLoading" @click="loadDaemonStatus">
          刷新状态
        </el-button>
        <el-button v-if="daemonStatus?.stop_allowed" size="small" type="warning" :loading="daemonStopping"
          @click="stopIdleDaemon">
          停止空闲引擎
        </el-button>
      </div>
    </section>

    <el-form label-position="top" size="small" @submit.prevent>
      <el-form-item label="App 源码目录">
        <div class="path-row">
          <el-input v-model="conf.app_repo" placeholder="legado-with-MD3 仓库根目录" clearable :disabled="saving" />
          <el-button :disabled="saving || picking" :loading="picking" @click="pickAppRepo">选择</el-button>
        </div>
      </el-form-item>
      <el-form-item label="Android SDK">
        <div class="path-row">
          <el-input v-model="conf.android_sdk_dir" placeholder="留空则自动发现" clearable :disabled="saving" />
          <el-button :disabled="saving || pickingSdk" :loading="pickingSdk" @click="pickAndroidSdk">选择</el-button>
        </div>
      </el-form-item>
      <el-form-item label="网络代理">
        <!-- 一行常驻：策略 → 状态 → 地址 → 测试。
             顺序按「读它时先问什么」排：用不用代理（策略）→ 能不能用（状态）→ 配的是什么（地址）。
             状态段**只在测过之后才出现**（未测就不占位）；不可用时它自己变红并把原始
             错误摆在里面——不另起一行，也不藏进悬停里。
             不写「连不上」这类口头描述：`可用/不可用` 是状态，「测试成功/失败」是一次操作的结果。 -->
        <div class="proxy-row">
          <el-radio-group v-model="conf.proxy_mode" size="small" :disabled="saving">
            <el-radio-button value="auto">自动</el-radio-button>
            <el-radio-button value="off">关闭</el-radio-button>
          </el-radio-group>
          <span v-if="proxyState.kind" class="proxy-state" :class="proxyState.kind" :title="proxyState.tip">
            <i class="dot" :class="proxyState.kind === 'ok' ? 'ok' : 'err'"></i>
            {{ proxyState.text }}
          </span>
          <el-input v-model="conf.proxy" placeholder="http://host:port，留空表示直连"
            :disabled="saving || conf.proxy_mode === 'off'" />
          <el-button size="small" :loading="testing" :disabled="saving || conf.proxy_mode === 'off' || !conf.proxy"
            @click="testProxy">测试</el-button>
        </div>
      </el-form-item>
    </el-form>

    <el-alert v-if="settingsLoadError" type="error" :closable="false" :title="settingsLoadError" class="mb-2" />

    <div class="env-actions">
      <el-button type="primary" size="small" :loading="saving || checking" :disabled="!!settingsLoadError"
        @click="saveAndCheck">
        {{ saving || checking ? "检查中…" : "保存并检查" }}
      </el-button>
      <span v-if="saving" class="muted">保存中…</span>
    </div>

    <div v-if="readiness && !readiness.ok" class="env-problem">
      <div class="problem-text">
        {{ firstFailure.name ? firstFailure.name + "：" : "" }}{{ firstFailure.hint || "环境检查未通过" }}
      </div>
      <el-button v-if="isPathFailure" size="small" link type="primary"
        @click="firstFailure.name.includes('SDK') ? pickAndroidSdk() : pickAppRepo()">
        选择目录
      </el-button>
    </div>

    <el-button v-if="readiness" class="diagnosis-link" size="small" link type="info"
      @click="diagnosisOpen = !diagnosisOpen">
      {{ diagnosisOpen ? "收起诊断详情" : "查看诊断详情" }}
    </el-button>
    <div v-if="diagnosisOpen && readiness" class="diagnosis-detail">
      <div class="diagnosis-grid">
        <div><span class="muted">运行方式</span><span>{{ launchModeText }}</span></div>
        <div><span class="muted">Java</span><span>{{ readiness.runtime?.java?.version || "—" }} · {{
          readiness.runtime?.java?.home || "未解析" }}</span></div>
        <div><span class="muted">Gradle daemon JVM</span><span>{{ readiness.runtime?.daemon_java?.version || "—" }} · {{
          readiness.runtime?.daemon_java?.home || "未解析" }}</span></div>
        <div><span class="muted">项目 toolchain</span><span>{{ readiness.runtime?.toolchain_java?.version || "—" }} · {{
          readiness.runtime?.toolchain_java?.home || "未解析" }}</span></div>
        <div><span class="muted">Android SDK</span><span>{{ readiness.runtime?.compile_sdk || "—" }} · {{
          readiness.runtime?.android_sdk || "未解析" }}（{{ readiness.runtime?.android_sdk_source || "来源未知" }}）</span>
        </div>
        <div><span class="muted">Gradle 用户目录</span><span>{{ readiness.runtime?.gradle_user_home || "未解析" }}</span></div>
        <div><span class="muted">Wrapper 缓存</span><span>{{ readiness.runtime?.wrapper_distribution_cache || "未就绪"
            }}</span>
        </div>
      </div>
      <el-table :data="readiness.checks" row-key="id" size="small" class="diagnosis-table">
        <el-table-column label="检查项" prop="name" width="160" />
        <el-table-column label="状态" width="70">
          <template #default="{ row }"><el-tag :type="row.ok ? 'success' : 'danger'" size="small">{{ row.ok ? "通过" :
            "失败" }}</el-tag></template>
        </el-table-column>
        <el-table-column label="说明"><template #default="{ row }">
            <div>{{ row.found || row.hint }}</div>
            <div v-if="row.detail" class="muted">{{ row.detail }}</div>
          </template></el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from "vue";
import { ElMessage } from "element-plus";
import { getSettings, patchSettings, testProxyPort } from "../api/settings";
import { jvmReadiness, jvmDaemonStatus, stopJvmDaemon, pickJvmAppRepo, pickJvmAndroidSdk } from "../api/jvm.js";

const conf = reactive({ app_repo: "", android_sdk_dir: "", proxy: "", proxy_mode: "auto" });
//: 代理测试的**事实**：kind=ok 可用（给耗时）/ kind=bad 不可用（原样给错误）
const testing = ref(false);
const proxyState = ref({ kind: "", text: "", tip: "" });
const readiness = ref(null);
const checking = ref(false);
const picking = ref(false);
const pickingSdk = ref(false);
const saving = ref(false);
const settingsLoadError = ref("");
const diagnosisOpen = ref(false);
const daemonStatus = ref(null);
const daemonStatusLoading = ref(false);
const daemonStopping = ref(false);
const daemonStateText = computed(() => {
  const state = daemonStatus.value?.state;
  if (!state) return "状态尚未读取";
  if (daemonStatus.value.active_jobs?.length) return "存在本机引擎任务，停止操作已锁定";
  if (state === "missing") return "尚未启动";
  if (state === "stopped") return "进程已退出";
  if (state === "idle") return daemonStatus.value.signature_matches
    ? "空闲，运行版本匹配" : "空闲，但运行版本与当前环境不同";
  if (state === "unresponsive") return "进程仍在，但 daemon 未响应；不会自动停止";
  return "状态未知";
});
const launchModeText = computed(() => {
  const mode = readiness.value?.runtime?.launch_mode;
  return mode === "daemon_or_gradle" ? "优先 daemon，失败时走 Gradle" : (mode || "—");
});
const firstFailure = computed(() => ((readiness.value)?.checks)?.find((c) => !c.ok) || {});
const isPathFailure = computed(() => /源码|SDK/i.test(firstFailure.value.name || ""));

onMounted(async () => {
  try {
    const s = await getSettings();
    conf.app_repo = (s.values.jvm || {}).app_repo || "";
    conf.android_sdk_dir = (s.values.jvm || {}).android_sdk_dir || "";
    conf.proxy = (s.values.network || {}).proxy || "";
    conf.proxy_mode = (s.values.network || {}).proxy_mode || "auto";
    settingsLoadError.value = "";
  } catch (e) {
    // 读不到就不能让表单按空值保存——那会把已有配置写成空串
    settingsLoadError.value = "读取设置失败：" + e.message;
  }
  await runReadiness();
  await loadDaemonStatus();
});

async function loadDaemonStatus() {
  daemonStatusLoading.value = true;
  try { daemonStatus.value = await jvmDaemonStatus(); }
  catch (e) {
    daemonStatus.value = {
      state: "unknown", stop_allowed: false,
      stop_reason: "读取 daemon 状态失败：" + e.message
    };
  } finally { daemonStatusLoading.value = false; }
}
async function stopIdleDaemon() {
  daemonStopping.value = true;
  try {
    const result = await stopJvmDaemon();
    ElMessage.success(result.reason || "Validate daemon 已停止");
  } catch (e) {
    ElMessage.warning(e.message);
  } finally {
    daemonStopping.value = false;
    await loadDaemonStatus();
  }
}

async function pickAppRepo() {
  picking.value = true;
  try { const r = await pickJvmAppRepo(); if (!r.cancelled && r.path) conf.app_repo = r.path; }
  catch (e) { ElMessage.error("选择目录失败：" + e); }
  finally { picking.value = false; }
}
async function pickAndroidSdk() {
  pickingSdk.value = true;
  try { const r = await pickJvmAndroidSdk(); if (!r.cancelled && r.path) conf.android_sdk_dir = r.path; }
  catch (e) { ElMessage.error("选择 Android SDK 目录失败：" + e); }
  finally { pickingSdk.value = false; }
}
async function runReadiness() {
  checking.value = true;
  try { readiness.value = await jvmReadiness(); }
  catch (e) { readiness.value = { ok: false, checks: [{ name: "环境检查", hint: "检查失败：" + e }] }; }
  finally { checking.value = false; }
}
async function save() {
  saving.value = true;
  try {
    const s = await patchSettings({
      jvm: { app_repo: conf.app_repo, android_sdk_dir: conf.android_sdk_dir },
      network: { proxy: conf.proxy, proxy_mode: conf.proxy_mode }
    });
    conf.app_repo = (s.values.jvm || {}).app_repo || "";
    conf.android_sdk_dir = (s.values.jvm || {}).android_sdk_dir || "";
    conf.proxy = (s.values.network || {}).proxy || "";
    conf.proxy_mode = (s.values.network || {}).proxy_mode || "auto";
    await runReadiness();
    ElMessage.success("已保存并完成环境检查");
  } catch (e) { ElMessage.error("保存失败：" + e); }
  finally { saving.value = false; }
}
/** 测代理端口：只测 TCP，不协商 CONNECT（见后端 `/settings/proxy-test`）
 *  行内只留**状态词**（详情撑长会把这一行挤变形）；明细统一进 tooltip：
 *  代理地址 + 原始异常那一行（「端口没开」与「代理在后没应答」只有原文分得开）。 */
async function testProxy() {
  if (!conf.proxy || testing.value) return;
  testing.value = true;
  const where = `代理 ${conf.proxy}`;
  try {
    const r = await testProxyPort();
    proxyState.value = r.available
      ? { kind: "ok", text: `可用 · ${r.elapsed_ms} ms`, tip: where }
      : { kind: "bad", text: "不可用", tip: `${where}\n${r.detail || ""}`.trim() };
  } catch (e) {
    proxyState.value = {
      kind: "bad", text: "不可用",
      tip: `${where}\n${e.message}`
    };
  } finally { testing.value = false; }
}

async function saveAndCheck() { await save(); }
</script>

<style scoped>
.jvm-panel {
  padding-bottom: 8px;
}

/* 代理一行：策略 / 状态 / 地址 / 测试。地址吃掉剩余宽度，其余按内容宽 */
.proxy-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  flex-wrap: wrap;
}

.proxy-row .el-input {
  flex: 1 1 220px;
  min-width: 0;
}

/* 状态段只在测过之后出现，且**只有状态词**（明细在 tooltip）——行内永远不长，也就不会撑变形 */
.proxy-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  line-height: 1.4;
  white-space: nowrap;
}

.proxy-state.ok {
  color: var(--el-color-success);
}

.proxy-state.bad {
  color: var(--el-color-danger);
}

.env-compact {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px;
  margin-bottom: 14px;
  border: 1px solid var(--el-border-color-lighter);
  border-left: 3px solid var(--el-color-info);
  border-radius: 6px;
  background: var(--el-fill-color-lighter);
}

.env-compact.is-ok {
  border-left-color: var(--el-color-success);
}

.env-compact.is-error {
  border-left-color: var(--el-color-danger);
}

.env-status {
  margin-top: 3px;
  font-size: 12px;
}

.daemon-compact {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  margin-bottom: 14px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: var(--el-fill-color-lighter);
}

.daemon-compact.is-busy {
  border-left: 3px solid var(--el-color-warning);
}

.daemon-copy {
  min-width: 0;
}

.daemon-owner {
  margin-top: 3px;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.daemon-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
}

.path-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

.path-row .el-input {
  min-width: 0;
}

.env-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 0 12px;
}

.env-problem {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  margin: 6px 0;
  color: var(--el-color-danger);
  border: 1px solid var(--el-color-danger-light-7);
  border-radius: 4px;
  background: var(--el-color-danger-light-9);
  font-size: 13px;
}

.diagnosis-link {
  padding: 0;
}

.diagnosis-detail {
  margin-top: 8px;
  padding: 8px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.diagnosis-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
  font-size: 12px;
}

.diagnosis-grid>div {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  word-break: break-word;
}

.diagnosis-table {
  margin-top: 10px;
}

@media (max-width: 600px) {
  .diagnosis-grid {
    grid-template-columns: 1fr;
  }

  .env-problem {
    align-items: flex-start;
    flex-direction: column;
  }

  .daemon-compact {
    align-items: flex-start;
    flex-direction: column;
  }

  .daemon-actions {
    align-self: flex-end;
  }
}
</style>
