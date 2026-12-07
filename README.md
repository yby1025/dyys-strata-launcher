# DYYS Strata Launcher · 东岳游隼-Strata-快速启动器

A single-folder desktop launcher for the [Strata](https://github.com/Niko1221/Strata)
local LLM engine on Windows: model scanning & profiles, Qwen4 shard preparation,
multi-GPU ordering, presets, one-click engine update and an embedded Strata
monitor panel — wrapped in a responsive pywebview shell with a layered-window
splash screen.

Windows 上的 Strata 本地推理引擎桌面启动器：模型扫描建档、Qwen4 分片准备、
多卡排序、预设、一键引擎更新、内嵌 Strata 监控面板，外层是响应式 pywebview
壳与真逐像素透明的分层窗开场动画。**一个文件夹拷走就能用，不写 C 盘。**

## 功能一览

- **模型页**：选目录 → 后台扫描（可取消）→ 一键建档；横条卡片列表，两段确认删除（只删档案与 tokenizer 缓存，不动模型文件）。
- **Qwen4 准备链**：分片 gguf 候选卡带「准备模型」按钮，包内工具链跑 split → iq_pack → 专家表 + tokenizer，进度/取消在面板内。
- **显卡页**：多卡排序、显存占用条、启用开关。
- **参数页**：上下文 / KV / 草稿 / MTP / 分片等旋钮，按模型家族自动适配默认值。
- **预设页**：保存/应用/启动整套配置。
- **日志页 / Strata 面板**：运行日志与内嵌官方监控页（模型就绪自动跳转）。
- **一键更新**：走官方更新器（`engine_host/strata_cli` + `strata_control.updater`）。
- **开场动画**：Win32 分层窗 `UpdateLayeredWindow` 真透明 splash（淡入 0.35s → 停留 3s → 渐隐 0.9s）。
- **响应式界面**：自然视口布局，1080p 全显示、随屏幕缩放、拉边框自适应；昼夜双主题。

## 仓库内容

```
launcher.py            启动器主体（HTTP 服务 + pywebview 壳 + 全部业务逻辑）
splash.py              分层窗真透明开场动画
start.bat              便携启动入口（%~dp0 自适应，可写目录全在包内）
web/                   前端壳（index.html / app.css / app.js / addmodel.js / 徽章与图标）
engine_host/           上游 Strata Python 控制层（MIT，未修改，见 THIRD_PARTY_NOTICES.md）
icon.ico               窗口图标
LICENSE                PolyForm Noncommercial 1.0.0（启动器原创代码）
THIRD_PARTY_NOTICES.md 上游 MIT 声明与未入库组件说明
```

**不含**（体积/隐私/许可原因，见 THIRD_PARTY_NOTICES.md）：

- `engine/`：strata.exe 与 CUDA 运行时 dll（约数百 MB 二进制）；
- `python/`：嵌入式 CPython 运行时；
- 模型权重、`profiles/`、`presets.json`、`config.json`、`data/`、`runtime/` 等一切个人数据。

## 快速开始

**推荐：直接下载现成便携包（Releases）**。v1.0.0 起提供两个附件：

- `DYYS-Strata-Launcher-v1.0.0-portable.zip` —— 启动器 + 嵌入式 Python + 引擎核心 + engine_host；
- `DYYS-Strata-Engine-Shapes-v1.0.0.zip` —— 引擎家族组件（inkling2 / q4_lite）。

把主包解压到任意目录，再把 shapes 包解压到**同一目录**（按路径自动合并进
`engine\shapes\`），双击 `start.bat` 即用，无需安装 Python。两个附件合计约
2.2GB（GitHub 单附件上限 2GB，故拆两包）。

从源码跑则任选其一：

1. **便携包跑法（推荐）**：从官方便携包取得 `engine/` 与 `python/` 两个目录，
   与本仓库文件放在同一文件夹下，双击 `start.bat`。无需安装 Python。
2. **系统 Python 跑法**：Python 3.12+，`pip install pywebview pillow`，
   再备好 `engine/`（官方发行或启动器内「检查更新」拉取），然后
   `python launcher.py`。桌面窗与浏览器壳（`http://localhost:9100`）皆可。

首次启动直接进模型页：「选择目录…」挑模型根目录 → 扫描 → 添加 → 启动模型。
服务地址 `http://localhost:<端口>`，OpenAI 兼容接口在 `/v1/chat/completions`。

所有可写目录（`data/`、`runtime/`、`profiles/`）都落在包内，首次运行自动创建；
`config.json` / `presets.json` 由启动器按需生成，仓库不提供个人副本。

## 许可证

- 启动器原创代码：**PolyForm Noncommercial 1.0.0**（源码公开、非商用自由；
  **商用需经作者授权**，联系 12008446@qq.com）。
- `engine_host/`：上游 **MIT**（Niko1221 and the Strata contributors），未修改，
  许可声明随文件保留，详见 THIRD_PARTY_NOTICES.md。

PolyForm Noncommercial 属于 source-available 许可证：个人学习、研究、爱好项目
与公益/教育/政府机构使用均自由；商业使用请来信取得授权。

## 隐私

无遥测、无外联上报；除「检查更新」与模型扫描外不产生网络请求。
所有缓存、日志、档案均在包内目录，删除文件夹即彻底清除。