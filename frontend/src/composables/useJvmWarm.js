// 本机引擎预热：**模块级单例**。打开调试/AI 生成时先点着，别让第一次任务自己
// 从冷启动开始（冷启动比站点请求贵一个量级；debug timeout 是任务墙钟，不该被它吃掉）。
import { ref } from "vue";

import { jvmDaemonStatus, prepareJvmDaemon } from "../api/jvm";

const ready = ref(false);
const warming = ref(false);
const hint = ref("");
let timer = null;
let generation = 0;

function stopTimer() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

function finish(text) {
  stopTimer();
  warming.value = false;
  ready.value = true;
  hint.value = text;
  if (text) setTimeout(() => { if (hint.value === text) hint.value = ""; }, 4000);
}

/** 开始预热；重复调用只保留最后一次。 */
export async function warmEngine() {
  if (warming.value) return;
  const gen = ++generation;
  stopTimer();
  ready.value = false;
  warming.value = true;
  hint.value = "检查引擎…";
  // 已经热着就不必再走 prepare（prepare 也会快速复用，但多一次 lane 竞争）
  try {
    const st = await jvmDaemonStatus();
    if (gen !== generation) return;
    if (st && st.responsive && st.signature_matches !== false) {
      finish("引擎已就绪");
      return;
    }
  } catch (e) {
    // 状态读不到不等于引擎不可用：继续走 prepare，失败再报
  }
  try {
    await prepareJvmDaemon();
  } catch (e) {
    if (gen !== generation) return;
    // 409 = 引擎正被任务占着：本来就是热的，不是失败
    if (e && (e.status === 409 || e.statusCode === 409)) {
      finish("引擎正忙，本次任务会排队");
      return;
    }
    warming.value = false;
    ready.value = false;
    hint.value = "引擎准备失败：" + String((e && e.message) || e);
    return;
  }
  if (gen !== generation) return;
  hint.value = "正在准备引擎";
  let tries = 0;
  timer = setInterval(async () => {
    if (gen !== generation) return;
    tries += 1;
    try {
      const st = await jvmDaemonStatus();
      if (st && (st.responsive || st.ready)) {
        finish("引擎已就绪");
        return;
      }
    } catch (e) { /* 状态查不到就继续等 */ }
    if (tries >= 60) {
      stopTimer();
      warming.value = false;
      ready.value = false;
      hint.value = "引擎准备超时，请到设置里的「本机引擎」查看状态";
    }
  }, 1500);
}

export function useJvmWarm() {
  return { ready, warming, hint, warmEngine };
}
