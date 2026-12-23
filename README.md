# Legado 书源管理工具

Legado（阅读）书源管理工具链：FastAPI + SQLite + Vue 3。

用于对大量书源进行 **导入、校验、分组、诊断、调试、导出/订阅**，并提供一套适合手机/桌面的 Web 管理台。

---

## 功能特性

- **候选主库**：SQLite 管理库 + JSON 交付格式；软删除 + 回收站；外部源安全导入（新 URL
  待校验、规则冲突待审）
- **批量校验**：走本机引擎（JVM 里跑「阅读」的真源码），分搜索 / 目录 / 正文段选深度；
  有效期内的源复用缓存；严格遵守源声明的 `concurrentRate`
- **分组与标签**：系统标签自动重建，健康状态可人工锁定；用户标签独立存储，支持增删改、合并、规范化
- **调试与修复**：调试抽屉逐段摊开证据（本机引擎）；页面缓存 5 分钟内不重复联网；
  失效归因分桶；AI 只提议、每条都过验证
- **导出与订阅**：导出快照（二维码 / 链接分享）+ 固定订阅
- **Web 管理台**：列表 / 编辑 / 导入导出 / 任务 / 标签 / 回收站，桌面与移动端适配

自己写书源规则：`skills/legado-book-source/SKILL.md`。

---

## 技术栈

Python 3.10+ / FastAPI + Uvicorn / SQLite / aiohttp + BeautifulSoup4 + orjson；前端
Vue 3 + Vite + Element Plus + Pinia。依赖与版本以 `pyproject.toml`、`frontend/package.json` 为准。

---

## 项目结构

```text
backend/     FastAPI 后端（唯一入口）：api/ 是路由（含任务帧 / SSE），jobs/ 是任务运行器
core/        核心引擎——不依赖任何入口
services/    应用编排层：串起多个 core 模块完成一件业务动作（加源 / 合并）
frontend/    Vue 3 管理台（构建产物 dist 由后端托管）
appservice/  App 侧：Robolectric 里跑「阅读」的真源码，校验与调试共用
scripts/     手工脚本（jvm_debug_run / jvm_login…）
tests/       Python 测试
skills/      Agent / 开发技能文档
deploy/fnos/ 飞牛 NAS 部署示例
data/        运行时数据（已 gitignore）
```

---

## 快速开始

### 1. 环境要求

- Python `>= 3.10`（`.python-version` 指定的版本；pyenv / vfox / uv 都会读它）
- Node.js `>= 18` + pnpm（前端推荐）

### 2. 安装依赖并启动后端

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m backend
```

依赖版本以 `pyproject.toml` 为准；需要固定版本复现环境时用仓库里的
`requirements.txt`（开发依赖用 `requirements-dev.txt`）：

```powershell
python -m pip install -r requirements-dev.txt
```

也可以直接启动 Uvicorn 或使用任意等效的依赖管理工具（如 `uv sync && uv run python -m backend`）。

默认监听：

- 后端：`http://127.0.0.1:8787`
- API 文档：`http://127.0.0.1:8787/docs`

**同一时刻只允许一个后端实例**：启动时会持有进程锁（`data/locks/backend.lock`），
重复启动（含 `uvicorn --workers` 多进程）会被拒绝并指出已运行实例的 pid；把那个
进程结束掉即可正常启动。持锁实例被强制结束后锁立即释放，无需等待。

开发热重载：

```powershell
python -m backend --reload
```

注意：重载会**中断进行中的后台任务**（校验/生成），别在做全量校验时开着。

### 3. 启动前端

```powershell
cd frontend
pnpm install
pnpm dev
```

访问：`http://127.0.0.1:5173`。Vite 把 `/api` 代理到后端（代理配置见 `frontend/vite.config.js`）。

构建静态文件：

```powershell
pnpm build
```

输出目录：`frontend/dist/`，**它由后端托管**：构建之后不必再开 vite，只启动后端，
访问 `http://127.0.0.1:8787/` 就是完整界面（手机换成局域网 IP + 同一端口）。
`pnpm dev`（5173 + 代理）仍然用于开发，两者互不影响，可以同时开着。

### 4. 本机引擎（校验与调试的前提）

书源校验与调试都走本机引擎：在 JVM 里跑「阅读」App 的真源码。没配好本机引擎
（App 源码目录）就没有校验入口，调试同理。

前置（缺一不可）：

- 「阅读」App 仓库的本地克隆（如 `D:\Documents\GitHub\legado-with-MD3`）
- Gradle 可启动的 JDK 与 Android SDK 平台（平台版本按 App 的 `compileSdk` 检查）
- Gradle 用户目录：默认使用当前用户的 `.gradle`，也可通过 `GRADLE_USER_HOME` 指定

Gradle Wrapper 分发包需要先显式准备（校验与调试不会自动联网下载）：
`python scripts/prepare_gradle.py --app-repo <App源码目录>`——写入 Gradle 官方
缓存，不改写 App 仓库；下载地址等选项看 `--help`。

步骤：

1. 设置 → 「JVM 校验」页签 → 填 App 源码目录；SDK / JDK 自动发现失败时，可在
   页签里手填或点「选择目录」。
2. 同页签点「自检环境」，逐项全绿才能批量校验；分发包未准备时，自检会给出
   `prepare_gradle.py` 命令，下载完成后重新自检。
   这一页还负责查看常驻校验引擎状态与停止常驻进程。
3. **批量校验的入口在书源列表**：工具栏「全量校验」（或先勾选几条 → 「校验选中」）→
   「开始校验」。一次调用跑完即退（后端起 `appservice` 子进程）。
   跑哪些由打开的入口决定：没勾选 = 全部在用书源，勾了 = 只跑这几条，带筛选 = 筛选命中的那批。
4. **参数在弹框里填**（测试关键词 / 超时 / 并发 / 校验深度）：它们是“这次怎么跑”，
   跟着动作走，只作用于这一次、不写回设置。

**本机引擎调试**（与批量校验共用同一套 JVM 环境，但快得多）：调试抽屉里选「本机引擎」，
JVM 常驻后台（设置页可停）。引擎常驻的启动走 Gradle——改了 `appservice/` 的 Kotlin
后第一次启动会重新编译、慢一次，之后照常快；走不成常驻时结果里会写明原因并回落 Gradle。

跑完一次校验，列表上的状态与验证列会跟着更新。

---

## Web 管理台

访问地址取决于怎么起：

- 开发（`pnpm dev`）：http://127.0.0.1:5173 ，带热更新
- 构建过前端（`pnpm build`）：只起后端即可，http://127.0.0.1:8787/

### 名称清洗

名称清洗规则从 `config/name_clean.json` 读取，界面只展示规则并预演，不写回配置；
调整配置后重新预演即可生效。

### 系统标签

系统标签与健康状态的枚举、展示名由后端定义，前端从 `GET /api/sources/tags/meta`
获取（定义见 `core/tags.py` 与 `core/models.py`）。

---

## 核心 API

完整接口、字段与示例看 `/docs`（FastAPI 自带，随代码走）。任务进度走
`GET /api/jobs/{id}/stream`（SSE；断流回落 `…/timeline`），导出与订阅也按 `/docs` 用。
导入仓库配置位于 `data/config/import_repositories.json`。

---

## 数据与存储

运行时数据默认放在 `data/`（`LEGADO_DATA_DIR` 可改，见 `core/paths.py`）。

- `data/sources.sqlite3` 是唯一事实库，请定期备份（`Store.backup()` 现成）。
- 给 Legado 的 JSON 是交付格式，由 `Store.export_json()` 生成。
- `data/config/`（全局设置 + LLM 配置）可能含 API Key，**勿提交**。

**操作纪律**：新增源走 Web「新增」，外部源走 Web「导入」；规则冲突要人工判断，确实更好再用导入对话框的 `overwrite`（覆盖后特征变化会强制复查）。

---

## 配置项（部署常用）

后端命令行参数见 `python -m backend --help`。其余环境变量在代码中读取，变量名与默认值见
`backend/__main__.py`、`core/paths.py`、`core/settings_store.py`、`core/llm_store.py`；
全局设置与上下界由 `GET /api/settings` 下发。

---

## 部署建议

### 生产 / 局域网部署

与开发唯一的区别是**前端不由 vite 提供**：`pnpm build` 出 `frontend/dist`，只启动后端
（由后端托管），手机用局域网 IP + 同一端口访问。要放到别的机器/端口时再做同源反向代理：

```text
/        -> frontend/dist 静态文件
/api/    -> http://127.0.0.1:8787
```

注意：`deploy/fnos/` 是阅读服务器 + 小说下载器的 NAS 部署示例，不是本管理台的前端部署方案。

---
