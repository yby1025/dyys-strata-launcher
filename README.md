# Strata 便携版

启动器 + 引擎 + Python 运行时，一个文件夹拷走就能用。目标机器**不需要装 Python，也不需要装 Strata**。

## 首次使用

1. 双击 `Strata 便携版`（带图标的快捷方式，实际跑的就是 `启动.bat`）。直接双击 `启动.bat` 效果一样，
   只是 Windows 的 bat 文件本身没法带图标。包内还有 `start_hidden.vbs`：双击它同样启动，
   **不弹控制台窗口**（快捷方式走的就是这个思路），给不方便带图标的场合用。**没有向导**，窗口直接进「模型」页。
2. 模型页顶上就是「添加模型」：点「选择目录…」用系统对话框挑模型根目录（不用手敲路径），再点「扫描」。
   扫描在后台跑，会实时显示“已看 N 个目录 / 发现 M 个候选”，随时能取消，最多 120 秒；
   显示 `≥ x GB` 的那种是目录太大、只数了前 4000 个文件。
3. 点一个候选 → 下面只剩一个「添加这个模型」按钮，点它就写档案（端口 8080、上下文 32768、KV 按家族自动、显卡用当前全部卡，这些以后都能在「参数」页改）。
   档案写进 `profiles\<名字>.json`，刷新后出现在模型卡列表里。
   **Qwen4 的分片 gguf 候选卡上多一个「准备模型」按钮**：点一下后台跑包内官方工具链
   （split → iq_pack → 专家表 + tokenizer，约 25 GB、NVMe 上几分钟），产物写进包内 `data\prepared\<目录名>\`，
   完成后重扫、这张卡就能正常添加（见下文「Qwen4-35B-A3B」一节）。进度和取消都在面板里。
4. 选好卡点右上角「启动模型」。服务地址 `http://localhost:<端口>`，OpenAI 兼容接口在 `/v1/chat/completions`。

模型卡右上角有个 `×`：点一下变「确认删除」，4 秒内再点一次才真删——只删 `profiles\<id>.json`
和 `data\tok\<id>` 里的 tokenizer 缓存，**不动你的模型文件**；正在运行的那个会拒绝删除，先停止。

## 获取模型（内置下载器）

模型页「扫描」右边是「获取模型」：点开后会去官方打包组织 `strata-engine` 拉模型目录
（5 个仓库：Qwen4-35B-A3B、Inkling-2-Mini、Hy4-Flash、Inkling-2-Mini-DFlash2、Ling-3.2-Air），
每个仓库列出能直接喂引擎的文件（`.strata` / `.part-aa` 分卷 / `.gguf` / `.safetensors` / tokenizer 那几个小文件），
带体积、带「本机已有」标记。

- **单个下**：点某一行右边的「下载」。**整包下**：点仓库标题右边的「整包下载」，把这个仓库的文件排成队列顺序下完。
- **第一次下载会弹系统对话框让你选保存目录**（也可以随时点「换保存目录」）。默认落在包内 `models\`，
  选过的目录会记进 `config.json` 的 `dl_dir`，并自动填进上面的目录框，下完点「扫描」就能直接加进模型页。
- 下载走 `huggingface.co`，连不上自动换 `hf-mirror.com`（哪个通就用哪个，本次会话记住）；
  也可以自己在 `config.json` 里写 `"hf_endpoint": "https://hf-mirror.com"` 固定站点。
- 断点续传：中途取消/断网会留下 `.part`，同一个文件再点一次「下载」接着下；下完自动改成正式文件名。
  进度条上有百分比、已下/总大小、速度。
- **取消下载**：正在下的那一行按钮会变成红色的「取消」，点一下立刻停（约 0.1 秒断开连接，不用等超时）；
  排队中的行显示「取消排队」；面板顶部还有「取消下载」一次清掉当前任务和整个队列。
  取消后已下的 `.part` 保留，再点「下载」从断点续传。
- 想加别的来源：`config.json` 里 `"catalog_repos": ["unsloth/Qwen4-35B-A3B-GGUF"]` 点名仓库，
  或 `"catalog_authors": ["strata-engine", "某人"]` 换成别的组织。

下载完的 `.strata` 单文件可以直接「扫描 → 添加」；分卷 `.part-aa/.part-ab` 和分片 gguf 要先按上文加工成
`pack/` 或整包 `.strata` 再添加。

添加时会按模型目录自己判家族：**Inkling-2-Mini 用包里的 `engine\shapes\inkling2` 专用引擎**（`--kv fp8`、
`--vram-experts-gb 8.6 / --ram-experts-gb 0` 起手，参数页可改）；**Qwen4-35B-A3B 用包内 prepare 产物 +
包里的 `engine\shapes\q4_lite`（见下文「Qwen4-35B-A3B」一节）**；其余走通用 `engine\strata.exe`。
tokenizer 不用你准备：首次启动时 serve 会从 `.strata` / 模型目录里的 `tokenizer.json` 现生成到 `data\tok\<档案名>`。

## 需要你自备的两样

- **模型文件**：放哪都行（包内 `models\\` 或别的盘）。添加时认三种布局：带 `pack/` 的打包版、准备好的单个 `*.strata`、
  单文件 `*.gguf`。**分片 gguf（`-00001-of-0000N`）不能直接喂引擎**：Qwen4 的分片可以在模型页点「准备模型」
  由包内工具链加工成三件套（产物在包内 `data\prepared\`，换机器带着包走就不用重跑；没带产物就在新机器上再点一次）；
  其它家族的分片仍要先用官方 setup prepare 成 `pack/` 或 `.strata` 再放进来。
- **expert profile**：`data\\expert-profile.bin`。它跟模型形状绑定（本机这份是 STRP 1×48×512），
  必须和模型配套；没有它，MoE 模型的专家缓存只能按到达顺序填，命中率会差很多。
  有些模型不需要，能直接起。

## 目标机器要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 2004+ / Windows 11，64 位 |
| WebView2 | Win11 与新版 Win10 自带；精简系统需装 Evergreen Runtime，否则窗口白屏 |
| 显卡 | NVIDIA，**驱动 ≥ R580**（引擎带的是 CUDA 13 运行库，不需要装 CUDA Toolkit） |
| 显存 | 按模型算；16 GB 起，MoE 大模型建议多卡 |
| 内存 | 比模型专家层大一圈；64 GB 起，63 GB 专家的模型建议 96 GB |
| 磁盘 | SSD。模型放机械盘会让专家按需读变成瓶颈 |

## 目录说明

```
engine\\         strata.exe + cublas DLL（通用引擎，官方组件，未改）
engine\\shapes\\   形状引擎：inkling2、q4_lite 已随包（Hy4 需要时从官方安装目录拷进来）
engine_host\\    serve + strata_control + strata_cli（引擎的 Python 控制层，工作目录）
python\\         内置 CPython 3.12 + webview/PIL/numpy 等
web\\            启动器界面（index/app/addmodel）
profiles\\       模型档案，模型页里添加，一个模型一个 json
runtime\\        运行日志 current.log、启动器诊断 launcher.log、主题 ui.json
data\\           expert-profile.bin；prepared\\ prepare 产物；tok\\ 现生成的 tokenizer；appdata\\ webview\\ temp\\ 见下
models\\         模型（自备）
config.json      便携配置：模型根目录、expert profile 路径
```

## 不往 C 盘写东西

`启动.bat` 已经把可写目录都压在包内，C 盘一个文件都不落：

| 原本写哪里 | 现在写哪里 |
|---|---|
| `%LOCALAPPDATA%\Strata`（会话缓存、运行状态） | `data\appdata\`（启动器给引擎进程传 `LOCALAPPDATA`） |
| WebView2 用户数据 | `data\webview\`（`WEBVIEW2_USER_DATA_FOLDER`） |
| 临时文件 | `data\temp\`（`TEMP` / `TMP`） |

所以整个包连同运行产物可以整个搬走、整个删掉。前提是双击 `启动.bat` 启动，别直接双击 `launcher.py`。

## 已知边界

- **显卡架构**：引擎是 `cuda13` 的 Blackwell 构建。能不能在 30/40 系上跑，取决于它带进去的
  arch 列表；不确定就先拿一个最小模型试一把。
- **分片**是启动时按 GPU 数量、SM 数、PCIe 带宽现算的（`--layer-split auto`）。换机器不用改配置，
  但卡序（谁吃 head）在「显卡」页里调。
- **引擎更新**：左下角「检查更新」读的是官方带签名的 `strata-feed.json`（GitHub Release），
  自动选适配本机显卡的包，下载后验签、逐个文件比对 SHA-256、试启动一次，通过才放到旧版旁边
  （旧版留着可回滚）。只动 `engine\shapes\`，模型 / 配置 / profiles 一律不碰。
  连不上 GitHub 时可以把镜像地址填进那一栏（存在 `config.json` 的 `update_feed`），
  也可以写成本地目录（官方 `--prebuilt` 支持文件夹源）。
- **端口**：启动器自己监听 9100，模型服务默认 8080。两个便携包可以同时开着（端口错开即可）。
- **形状引擎**：包里带了 `inkling2`（552 MB）和 `q4_lite`（0.87 GB）。Hy4-Flash 要它自己的形状引擎，
  从装了官方版的机器把 `components\shapes\hy4` 整个拷到本包 `engine\shapes\` 下即可。
- **prepared 产物**：Qwen4 这类要 `trunk40.gguf` + `pack/` + `expert-profile` 三件套。包内 `engine_host\tools\`
  带了官方 prepare 工具链（纯 Python + numpy，不联网、不用 GPU），模型页一键生成到 `data\prepared\<目录名>\`。
  删除模型档案**不会**删 prepared 产物（24 GB 重做太贵）；不想要了手动删那个目录。
- **Qwen4 的引擎选择**：GGUF 档位要 `q4_lite` 组件里的通用 `strata.exe`，**不是**同目录的 `strata-q4-lite.exe`
  （那是 .strata 档位的精简 serve 版，只认 `--model/--ple-gguf/--max-ctx` 一小串 flag，碰到 `--pack` 直接 exit 2）。

## Qwen4-35B-A3B（包内 prepare）

模型页扫到 Qwen4 分片目录（两个 `-0000N-of-0000M.gguf`，gguf 头 `arch=qwen4exp`）时，候选卡给「准备模型」按钮。
后台三步，全部用包内 `engine_host\tools\` 的官方工具，产物一律在包内：

| 步骤 | 工具 | 产物（`data\prepared\<目录名>\`） |
|---|---|---|
| 切主干视图 | `qwen4_split_gguf.py` | `trunk40.gguf`（24.1 GB，剔 MTP/PLE，字节级精确） |
| 压专家包 | `iq_pack.py --compat-bf16` | `pack\`（dense.bin 0.76 GB + index/native_experts/conversions） |
| 专家表 + tokenizer | `qwen4_family.write_uniform_profile` + `strata_tokenizer.extract` | `expert-profile-40x256.bin`（82 KB）+ `pack\tokenizer\` 五件 |

备好后重扫，候选卡变「已备好 trunk40 + pack」，点添加即写档案：`--pack / --native / --native-dense-gguf`
指包内产物，`--ple-gguf` 指模型目录的 shard2，`--expert-profile` 指包内专家表；默认双卡以上 `--layer-split auto`、
256K 上下文、KV int8、`--spec 2`（MTP 投机）、专家缓存 auto、`--ple-io ram`，有 mmproj 就带 `--vision`。
实测 prepare 全链 71 s（NVMe），产物与官方 setup 逐字节一致（trunk40 / dense.bin / 专家表 / index.txt 四个 SHA-256 全同）；
双卡 [2,0] 约 72 s 到 running，问答 0.8 s / 61 token。单卡跑不了：40 层主干 24 GB > 16 GB 显存，这是模型体量不是配置错。

换机器：带着包走就带着产物，扫描直接认「已备好」；只拷了包没拷 `data\prepared\`（或想省搬运体积先删掉它），
在新机器上对分片目录再点一次「准备模型」即可，不需要官方安装版、不需要联网。

## 关于回收站里的缓存文件

早期版本会往回收站里丢大量 WebView2 缓存文件，越积越多；新版本已修复 —— 缓存改由启动器直接删除（不进回收站），
界面设置也存到固定目录，退出时还会把本包 `data\webview`、`data\temp` 下的回收站残留一并清掉，其它条目一概不碰。

## 维护

原构建脚本 `build-portable.py` / `sync-web.py` 已移除，**包内文件就是唯一真源**：改 `launcher.py` 后用
`python\python.exe -m py_compile launcher.py` 自检再重启；改 `web\` 下的界面文件重启即生效（每次请求现读磁盘）。
重启前先把多余的 `pythonw` / `msedgewebview2` 进程杀干净，只留一个实例，否则截图/操作会落到旧窗口上。
