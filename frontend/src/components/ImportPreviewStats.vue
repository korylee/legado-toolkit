<script setup>
// 导入预览的统计摘要（两处预览共用）：书源数与各处理方式条数。
defineProps({
  preview: { type: Object, required: true },
});
</script>

<template>
  <el-descriptions :column="3" border size="small">
    <el-descriptions-item label="书源数">{{ preview.count }}</el-descriptions-item>
    <el-descriptions-item label="新增">{{ preview.counts.new || 0 }}</el-descriptions-item>
    <el-descriptions-item label="重复">{{ preview.counts.duplicate || 0 }}</el-descriptions-item>
    <el-descriptions-item label="规则冲突">{{ preview.counts.conflict || 0 }}</el-descriptions-item>
    <el-descriptions-item label="将覆盖">{{ preview.counts.update || 0 }}</el-descriptions-item>
    <el-descriptions-item label="无效">{{ preview.counts.invalid || 0 }}</el-descriptions-item>
    <el-descriptions-item label="规则不完整">{{ preview.rulesIncomplete }}</el-descriptions-item>
  </el-descriptions>
</template>
