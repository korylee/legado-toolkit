<script setup>
// 书源导入：多种输入方式共用预览与导入流程
import { ref, computed, watch } from "vue";
import { ElMessage } from "element-plus";
import { api } from "../api/client";
import { previewImport } from "../api/sources";
import { domainOf } from "../utils/domain";
import {
    importResultSummary,
    importStatusLabel,
    importStatusType,
} from "../utils/importPreview";
import ImportPreviewStats from "./ImportPreviewStats.vue";
import ImportRepositoryBrowser from "./ImportRepositoryBrowser.vue";
import ImportStrategyPicker from "./ImportStrategyPicker.vue";
import RepositorySourcePreviewDrawer from "./RepositorySourcePreviewDrawer.vue";

const props = defineProps({ modelValue: { type: Boolean, default: false } });
const emit = defineEmits(["update:modelValue", "imported"]);

const visible = computed({
    get: () => props.modelValue,
    set: (v) => emit("update:modelValue", v),
});
const file = ref(null);
const url = ref("");
const sourceName = ref("");
const pasteText = ref("");
const activeTab = ref("file");
const previewTab = ref("");
const resultTab = ref("");
const rawText = ref("");
const preview = ref(null);
const loading = ref(false);
const result = ref(null);
const repositorySelection = ref(null);
const repositoryPreviewVisible = ref(false);
let previewRequestId = 0;

function clearPreview() {
    previewRequestId += 1;
    rawText.value = "";
    preview.value = null;
    result.value = null;
    previewTab.value = "";
    resultTab.value = "";
}

function onTabChange() {
    clearPreview();
}

function onFileChange(f) {
    file.value = f.raw;
    sourceName.value = f.name || "";
    clearPreview();
}
function beforeUpload() {
    return false;
} // 手动解析，不自动上传

// 仓库导入自成闭环：挑选、预览与确认导入都在 RepositorySourcePreviewDrawer
// 里完成（可选导入后自动校验），这里只接收「已导入」事件刷新外层列表。
function onRepositoryPreview({ sources, sourceName }) {
    repositorySelection.value = { sources: sources || [], sourceName: sourceName || "" };
    repositoryPreviewVisible.value = true;
}

//: 同 URL 但规则不同时怎么办。**只对「在用」的那行有意义**——回收站里的同 URL
//: 历史版本不构成冲突，导入会直接新建一行在用的（所以「先删掉旧的再导入新版」
//: 这条路现在也通）。默认 keep：外部源默认不该覆盖你已经在用的规则。
const strategy = ref("keep");

watch(strategy, async () => {
    if (!rawText.value || !previewTab.value) return;
    const text = rawText.value;
    const source = sourceName.value;
    const tab = previewTab.value;
    loading.value = true;
    try {
        await setPreview(text, source, tab);
    } catch (error) {
        ElMessage.error("更新导入预览失败：" + error.message);
    } finally {
        loading.value = false;
    }
});

async function setPreview(text, source, tab) {
    const requestId = ++previewRequestId;
    const data = JSON.parse(text);
    if (!Array.isArray(data)) throw new Error("不是 JSON 数组");
    const rules = await previewImport(text, strategy.value);
    if (requestId !== previewRequestId) return 0;
    rawText.value = text;
    sourceName.value = source || "";
    previewTab.value = tab;
    preview.value = { count: data.length, ...rules };
    return data.length;
}

async function parseLocal() {
    if (!file.value) return ElMessage.warning("先选文件");
    loading.value = true;
    try {
        const text = await file.value.text();
        const count = await setPreview(text, file.value.name, "file");
        ElMessage.success("解析成功，" + count + " 条");
    } catch (e) {
        ElMessage.error("解析失败: " + e.message);
        preview.value = null;
    } finally {
        loading.value = false;
    }
}

async function parseUrl() {
    if (!url.value.trim()) return ElMessage.warning("先输入 JSON 链接");
    loading.value = true;
    clearPreview();
    try {
        const fetched = await api.post("/import/url", {
            url: url.value.trim(),
        });
        const count = await setPreview(
            fetched.content,
            fetched.source || url.value.trim(),
            "url",
        );
        ElMessage.success("读取成功，" + count + " 条");
    } catch (e) {
        ElMessage.error("读取 JSON 链接失败：" + e.message);
    } finally {
        loading.value = false;
    }
}

async function parsePaste() {
    if (!pasteText.value.trim()) return ElMessage.warning("先粘贴书源 JSON");
    loading.value = true;
    clearPreview();
    try {
        const parsed = JSON.parse(pasteText.value);
        const data = Array.isArray(parsed) ? parsed : [parsed];
        const count = await setPreview(
            JSON.stringify(data),
            "粘贴内容",
            "paste",
        );
        ElMessage.success("解析成功，" + count + " 条");
    } catch (e) {
        ElMessage.error("解析失败: " + e.message);
    } finally {
        loading.value = false;
    }
}

async function doImport() {
    if (!rawText.value || previewTab.value !== activeTab.value) return;
    loading.value = true;
    result.value = null;
    try {
        const r = await api.post("/import", {
            content: rawText.value,
            source: sourceName.value,
            conflict_strategy: strategy.value,
        });
        result.value = r;
        resultTab.value = activeTab.value;
        ElMessage.success(importResultSummary(r));
        emit("imported");
    } catch (e) {
        ElMessage.error("导入失败: " + e.message);
        result.value = { error: e.message };
        resultTab.value = activeTab.value;
    } finally {
        loading.value = false;
    }
}
</script>

<template>
    <el-dialog
        v-model="visible"
        title="导入书源"
        width="min(820px, 96vw)"
        top="16px"
        class="source-import-dialog"
        modal-class="source-import-overlay"
        destroy-on-close
    >
        <el-tabs
            v-model="activeTab"
            class="source-import-tabs"
            @tab-change="onTabChange"
        >
            <el-tab-pane label="文件" name="file">
                <el-upload
                    drag
                    :auto-upload="false"
                    :limit="1"
                    accept=".json"
                    :on-change="onFileChange"
                    :before-upload="beforeUpload"
                >
                    <div style="padding: 18px 0">
                        <div style="font-size: 30px">📄</div>
                        <div>选择或拖入书源 JSON 文件</div>
                        <div class="muted">包括阅读 App 导出的书源文件</div>
                    </div>
                </el-upload>
                <div class="toolbar mt-3">
                    <el-button
                        type="primary"
                        :loading="loading"
                        :disabled="!file"
                        @click="parseLocal"
                    >
                        解析预览
                    </el-button>
                </div>
            </el-tab-pane>

            <el-tab-pane label="链接" name="url">
                <div class="muted mb-2">
                    读取 HTTPS JSON 链接，不会自动导入。
                </div>
                <div class="import-input-row">
                    <el-input
                        v-model="url"
                        placeholder="https://example.com/sources.json"
                        clearable
                        @keyup.enter="parseUrl"
                    />
                    <el-button
                        type="primary"
                        :loading="loading"
                        :disabled="!url.trim()"
                        @click="parseUrl"
                        >读取预览</el-button
                    >
                </div>
            </el-tab-pane>

            <el-tab-pane label="粘贴" name="paste">
                <div class="muted mb-2">
                    粘贴一个书源对象或书源 JSON 数组。
                </div>
                <el-input
                    v-model="pasteText"
                    type="textarea"
                    :rows="9"
                    placeholder='[{"bookSourceName":"示例","bookSourceUrl":"https://…"}]'
                />
                <div class="toolbar mt-3">
                    <el-button
                        type="primary"
                        :loading="loading"
                        :disabled="!pasteText.trim()"
                        @click="parsePaste"
                        >解析预览</el-button
                    >
                </div>
            </el-tab-pane>

            <el-tab-pane label="书源仓库" name="repository">
                <ImportRepositoryBrowser @preview="onRepositoryPreview" />
            </el-tab-pane>
        </el-tabs>

        <ImportStrategyPicker
            v-if="activeTab !== 'repository'"
            v-model="strategy"
            note
        />

        <div v-if="preview && previewTab === activeTab" class="preview-block">
            <div class="muted import-source">来源：{{ sourceName }}</div>
            <ImportPreviewStats :preview="preview" />
            <el-table
                v-if="preview.items.length"
                :data="preview.items"
                size="small"
                max-height="210"
                style="margin-top: 10px"
            >
                <el-table-column
                    prop="name"
                    label="书源"
                    min-width="160"
                    show-overflow-tooltip
                />
                <el-table-column
                    prop="url"
                    label="域名"
                    min-width="160"
                    show-overflow-tooltip
                >
                    <template #default="scope">{{
                        domainOf(scope.row.url)
                    }}</template>
                </el-table-column>
                <el-table-column label="处理方式" width="100">
                    <template #default="scope">
                        <el-tag
                            size="small"
                            :type="importStatusType(scope.row.status)"
                        >
                            {{ importStatusLabel(scope.row.status) }}
                        </el-tag>
                    </template>
                </el-table-column>
                <el-table-column label="规则" width="110">
                    <template #default="scope">
                        <el-tag
                            v-if="scope.row.rules_incomplete"
                            size="small"
                            type="warning"
                        >
                            规则不完整
                        </el-tag>
                        <span v-else class="muted">—</span>
                    </template>
                </el-table-column>
            </el-table>
        </div>

        <div
            v-if="preview && previewTab === activeTab"
            class="toolbar mt-3"
        >
            <el-button
                type="success"
                :loading="loading"
                :disabled="!rawText"
                @click="doImport"
            >
                确认导入
            </el-button>
        </div>

        <el-descriptions
            v-if="result && resultTab === activeTab && !result.error"
            :column="4"
            border
            size="small"
            class="mt-3"
        >
            <el-descriptions-item label="新增">{{
                result.new_count
            }}</el-descriptions-item>
            <el-descriptions-item label="已更新">{{
                result.updated_count || 0
            }}</el-descriptions-item>
            <el-descriptions-item label="重复">{{
                result.duplicate_count
            }}</el-descriptions-item>
            <el-descriptions-item label="冲突待审">{{
                result.conflict_count
            }}</el-descriptions-item>
        </el-descriptions>
        <el-alert
            v-else-if="result && resultTab === activeTab"
            type="error"
            :closable="false"
            style="margin-top: 10px"
            :title="result.error"
        />

        <!-- 仓库导入：挑选/预览/导入/校验全在抽屉内闭环，这里只承接它的入口与结果 -->
        <RepositorySourcePreviewDrawer
            v-model="repositoryPreviewVisible"
            :sources="repositorySelection?.sources || []"
            :source-name="repositorySelection?.sourceName || ''"
            @imported="emit('imported')"
        />
    </el-dialog>
</template>

<style scoped>
.source-import-tabs :deep(.el-tabs__header) {
    position: sticky;
    top: 0;
    z-index: 5;
    padding-top: 4px;
    background: var(--el-bg-color);
}

.source-import-tabs :deep(.el-tabs__item) {
    padding-right: 14px;
    padding-left: 14px;
}

.conflict-options {
    margin: 8px 0 4px;
}

.import-input-row {
    display: flex;
    width: 100%;
    gap: 8px;
}

.preview-block {
    margin-top: 12px;
}

.import-source {
    margin-bottom: 6px;
}

@media (max-width: 560px) {
    .import-input-row {
        align-items: stretch;
        flex-direction: column;
    }
}
</style>

<style>
.source-import-overlay .el-overlay-dialog {
    overflow: hidden;
}

.source-import-overlay .source-import-dialog .el-dialog__body {
    max-height: max(0px, calc(100dvh - 180px));
    overflow-x: hidden;
    overflow-y: auto;
    scrollbar-gutter: stable;
}

@media (max-width: 600px) {
    .source-import-overlay .source-import-dialog.el-dialog {
        display: flex;
        width: 100vw;
        height: 100dvh;
        max-height: 100dvh;
        margin: 0;
        flex-direction: column;
        overflow: hidden;
        border-radius: 0;
    }

    .source-import-overlay .source-import-dialog .el-dialog__header {
        flex: 0 0 auto;
        padding: calc(14px + env(safe-area-inset-top))
            calc(16px + env(safe-area-inset-right)) 8px
            calc(16px + env(safe-area-inset-left));
    }

    .source-import-overlay .source-import-dialog .el-dialog__body {
        max-height: none;
        flex: 1 1 auto;
        min-height: 0;
        padding: 0 calc(16px + env(safe-area-inset-right))
            calc(16px + env(safe-area-inset-bottom))
            calc(16px + env(safe-area-inset-left));
    }

    .source-import-overlay .source-import-tabs .el-tabs__item {
        min-height: 42px;
        padding-right: 10px;
        padding-left: 10px;
        font-size: 13px;
    }
}
</style>
