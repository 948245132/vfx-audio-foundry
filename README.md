<div align="center">

# VFX Audio Foundry (`vfx-audio-foundry`)

**中文 (当前)** · [**English**](./README_EN.md) · [**For AI Agents (`AGENTS.md`)**](./AGENTS.md)

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](./LICENSE)
[![48kHz PCM16 / BS.1770-5](https://img.shields.io/badge/Audio-48kHz%20PCM16%20%C2%B7%20BS.1770--5-61e1c3)](./docs/ARCHITECTURE_CN.md)
[![Zero API Key Required](https://img.shields.io/badge/Offline-Zero%20API%20Key%20Ready-ffb36a)](#快速开始-quick-start)

**面向游戏开发者的「特效对点音效编译器 × 五重硬门禁体检 × 五键盲听进化台」**  
240 Hz 规范时钟对齐 × 三层程序化分层合成（瞬态/主体/低频）× ITU-R BS.1770-5 硬体检 × 防偏差盲听锦标赛 × 双轨裁切与 DAW 干分轨导出。  
**纯代码极简版，零外部 API Key 亦可离线开箱即用。**

[技术架构规范 (中文)](./docs/ARCHITECTURE_CN.md) · [Technical Architecture (EN)](./docs/ARCHITECTURE.md) · [可选本地 AI 侧车协议](./docs/LOCAL_AUDIO_API.md)

</div>

---

## 一、核心特性（Features）

- **特效时间轴同步预览与关键帧标定（240 Hz 规范时钟）**
  - 内置 6 款纯代码轻量 Three.js 3D 示例特效（火球术、冰晶飞矢、雷霆落击、奥术旋涡、能量光束、重型爆破），并自带离线 Canvas 2D 回退渲染器。
  - 支持直接拖拽上传自定义 **`.js` / `.mjs` / `.html` / `.zip`（Three.js 特效）** 与 **`.mp4` / `.webm`（实拍/引擎录片）**，在严格 `iframe sandbox="allow-scripts"` + CSP 沙箱中安全预览。
  - 在 240 Hz 统一时钟（`1 tick = 200 samples @ 48 kHz`）上标定 `起手 (anticipation)`、`爆发峰 (impact_peak)`、`拖尾 (sustain_tail)` 与 `收尾 (fade_out)`。
- **三层确定性合成与 30 → 10 分层抽选（Audio Compiler）**
  - 将音效拆分为 **瞬态（Transient）+ 主体（Body）+ 低频（Sub）** 三层独立滤波、重采样、事件窗包络与母带限幅；支持「双段预览（发射+命中）」「仅发射」「仅命中」三种目标。
  - 每轮生成 30 条候选（`12 稳妥 safe` + `12 变体 variant [heavy/arcade/starlight/tight]` + `6 探索 wildcard`），基于 Z-score 标准化声学特征距离矩阵强制去重与多样性保底，分层晋级 10 条（`4/4/2`）。
  - **开箱零素材可用**：自带 12 条纯程序化生成的 CC0 演示底材；随时支持挂载自己的本地音频目录（`--library-dir`）或配置可选的 Freesound CC0 API / 本地 AI 生成侧车。
- **ITU-R BS.1770-5 / EBU R128 五重硬体检门禁 + 干净源自动修补**
  - **G1 格式与有效信号**：强制校验 `48 kHz / 立体声 / PCM16 WAV`（剥离多余 RIFF 元数据块）及非静音有限信号。
  - **G2 无削波与真峰值**：零削波采样、4 倍多相过采样 True Peak 限制、DC 直流偏置检查。
  - **G3 响度定标**：内置战斗分档（`-26` ~ `-16 LUFS`）与通用档位，短于 400 ms 自动采用补零代理测算。
  - **G4 时序与尾音纪律**：起音延迟 `≤ 5 ms`、基于局部显著度的爆发峰窗口对齐（过滤平稳正弦波伪峰）、`-50 dB` 有效尾音硬截断。
  - **G5 多发连射叠音压测（Spam Test）**：模拟高频连发与最老活跃声道抢占，确保游戏内狂按技能不炸音。
  - 可修复失败自动路由至白名单 DSP 修补（最多 2 次，**始终从干净源素材重新渲染**，绝不对有损成品二次叠加）。
- **防偏差五键盲听进化台（SQLite 事务状态机）**
  - **只衰减等响度盲听**：同组候选自动衰减至同一 LUFS 电平，消除「声音更大显得更好听」偏差；同时支持一键切换「真实响度」与「连发 `4 × 240 ms`」压测试听。
  - **严格盲听隔离**：选票激活期间仅下发 22 位随机媒体令牌，绝不泄漏池标签、打分、来源与 Agent 轨迹；支持键盘 `1–5` 试听与 `Space` 重播。
  - **三阶段淘汰 + 批注变异守擂**：`海选 A (5→2)` → `海选 B (5→2)` → `四强决赛 (4→1)` → 输入自然语言批注（如「尾巴太长、有点刺耳、不够重」）生成 4 条挑战变异与原版匿名混排守擂；连续守擂 2 次或手动定稿即锁定并沉淀**风格锚点（Style Anchor）**供后续任务复用；3 轮未锁自动触发底材冷却换新。
- **游戏级交付：双轨可视裁切 + DAW 干分轨 + macOS Apple AU**
  - 在网页波形工作台直接框选并复测导出独立 **`cast.wav` + `impact.wav` + `game_pair.zip`**（最终导出收紧至 `±0.5 LU`）。
  - 一键导出 **`daw_stems.zip`**（`01_transient.wav`、`02_body.wav`、`03_sub.wav`），无总线压缩与混响，可直接拖入 GarageBand / Logic Pro / REAPER / Ableton 精修。
  - macOS 下自动检测并通过内置 Swift 渲染器调用原生 **Apple AudioUnit**（`AUNBandEQ`、`AUReverb2`、`AUNewTimePitch`、`AUMultiChannelMixer`）离线渲染，跨平台自动优雅回退至 Python DSP。
- **可选多 Agent 有限协作（全零依赖隔离）**
  - 可选叠加 **Ollama 本地模型**（自动扫描本机已装模型，生完立刻 `keep_alive: 0` 释放显存）、**Gemini CLI**、**Codex CLI（只读沙箱）** 参与策划、红队体检复核与变异方向规划；所有 Agent 均强制严格 JSON 校验、参数边界钳制与双向密钥脱敏，**音频文件永不离开本机**。

---

## 二、系统全景思维导图（Mind Map）

```mermaid
mindmap
  root(("VFX Audio Foundry"))
    P1["01 特效预览与 240 Hz 时间轴"]
      V1["内置 6 款轻量 Three.js 示例 + 离线 Canvas2D 回退"]
      V2["支持拖入 JS / MJS / HTML / ZIP / MP4 / WebM"]
      V3["iframe sandbox + 严格 CSP 安全隔离"]
      V4["四关键帧标定 (起手/爆发峰/拖尾/收尾)"]
    P2["02 三层音频编译与五重硬门禁"]
      C1["音源层: 本地库 / CC0 演示包 / Freesound CC0 / 可选本地 AI"]
      C2["渲染层: Python 三层 DSP + 可选 macOS Apple AU"]
      C3["体检层: G1 格式 / G2 真峰 / G3 LUFS / G4 同步 / G5 连发压测"]
      C4["自愈与选拔: 干净源白名单修补 (<=2) + 声学距离矩阵 30->10"]
    P3["03 五键防偏差盲听擂台"]
      B1["只衰减等响度盲听副本 + 真实响度/连发一键切换"]
      B2["海选 A (5->2) -> 海选 B (5->2) -> 决赛 (4->1)"]
      B3["自然语言批注变异 (4 挑战者) + 匿名守擂"]
      B4["SQLite 乐观锁/幂等票据 + 冷却机制 + 风格锚点复用"]
    P4["04 游戏级资产交付"]
      D1["可视双轨裁切 (cast.wav + impact.wav + game_pair.zip)"]
      D2["DAW 干分轨导出 (01_transient / 02_body / 03_sub)"]
      D3["48 kHz / Stereo / PCM16 干净 RIFF 成品母带"]
    P5["05 可选受限多 Agent 协作"]
      A1["Ollama 本地策划与红队 (用后自动卸显存)"]
      A2["Gemini CLI / Codex CLI 只读总监"]
      A3["严格 JSON 校验 + 数值钳制 + 密钥脱敏"]
```

---

## 三、快速开始（Quick Start）

### 1. 环境要求
- **Python 3.9+**（推荐 3.10–3.12）
- 核心科学计算与音频 DSP 依赖：`numpy`、`scipy`、`soundfile`、`pyloudnorm`、`soxr`
- **零 API Key 要求**：无需注册任何在线账号即可完整运行！

### 2. 安装与启动（3 条命令开箱即用）

```bash
git clone https://github.com/948245132/vfx-audio-foundry.git
cd vfx-audio-foundry

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

audio-foundry serve
```

启动后打开浏览器访问：**`http://127.0.0.1:8191/`**

> 首次启动若未检测到本地素材，会自动在 `./.audio_foundry/starter_pack/` 生成 12 条程序化 CC0 演示底材并建立声学索引，你可以立即点击 **「生成候选音效 · 30 → 10」** 体验完整的编译、体检、盲听与导出闭环！

### 3. 挂载你自己的本地音频素材库或外部特效库

```bash
# 指定自己的音效素材目录（支持 .wav / .ogg / .flac / .mp3 / .m4a）
audio-foundry serve --library-dir /path/to/my_sfx_library

# 如希望 100% 离线加载 Three.js 或挂载 00GameDevs / godot-vfx-remix 特效库
audio-foundry serve \
  --three-dir /path/to/node_modules/three \
  --vfx-catalog-dir /path/to/00GameDevs-VFX-Library
```

### 4. 命令行工具（CLI）

```bash
# 查看本机可用的引擎、DAW、Apple AU 与可选 AI Agent
audio-foundry detect

# 扫描本地音频目录并建立增量声学索引
audio-foundry scan /path/to/my_sfx_library

# 无头模式直接编译生成 30 -> 10 候选音效包（纯离线）
audio-foundry generate \
  --description "温暖魔法火球，起手轻，爆开有力，尾音柔和不刺耳" \
  --category light_cast \
  --offline \
  --out ./out_fireball

# 对任意 48 kHz WAV 文件执行 ITU-R BS.1770-5 + G1~G5 五重硬体检
audio-foundry inspect ./out_fireball/take_xxx.wav \
  --anticipation-ms 40 --impact-ms 650 --fade-out-ms 1120
```

---

## 四、可选配置与环境变量（`.env.example`）

所有外部服务与 API 均为**完全可选**。复制模板按需填写即可（**切勿提交 `.env` 文件**）：

```bash
cp .env.example .env
```

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `AUDIO_FOUNDRY_HOME` | `./.audio_foundry` | SQLite 数据库、缓存、运行批次、导出包与风格锚点的存储目录 |
| `FOUNDRY_LIBRARY_DIRS` | 空 | 本地音频素材目录列表（macOS/Linux 用 `:` 分隔，Windows 用 `;`） |
| `FREESOUND_API_KEY` | 空 | 可选 Freesound APIv2 Token（启用在线检索并自动下载 CC0 实录预览） |
| `FREESOUND_CLIENT_ID` / `FREESOUND_REDIRECT_URI` | 空 | 可选 Freesound OAuth 2.0 PKCE 配置（用于下载无损原文件） |
| `FOUNDRY_THREE_DIR` | 自动探测 `./vendor/three` | 可选本地 Three.js 目录（实现 100% 离线 WebGL2 3D 预览） |
| `FOUNDRY_VFX_CATALOG_DIR` | 空 | 可选外部特效库目录（兼容 `catalog.json` 结构） |
| `FOUNDRY_LOCAL_AUDIO_URL` | `http://127.0.0.1:8189` | 可选本地 AI 音频生成服务地址（TangoFlux / ACE-Step，协议见 [docs/LOCAL_AUDIO_API.md](./docs/LOCAL_AUDIO_API.md)） |
| `FOUNDRY_OLLAMA_URL` | `http://127.0.0.1:11434` | 可选本地 Ollama 服务地址 |
| `FOUNDRY_OLLAMA_CREATIVE_MODELS` | `qwen3:8b,qwen3:32b,...` | 可选本地策划模型偏好顺序（逗号分隔；亦自动识别已装模型） |
| `FOUNDRY_OLLAMA_CRITIC_MODELS` | `qwen3-coder:30b,qwen3:32b,...` | 可选本地红队复核模型偏好顺序 |
| `GEMINI_API_KEY` / `FOUNDRY_GEMINI_BIN` | 空 / `PATH` | 可选 Gemini CLI 声学总监 |
| `FOUNDRY_CODEX_BIN` / `FOUNDRY_CODEX_MODEL` | `PATH` / 默认 | 可选 Codex CLI 只读声学总监 |

---

## 五、目录结构（Project Structure）

```text
vfx-audio-foundry/
├── README.md                              # 中文主文档
├── README_EN.md                           # English Full-Parity README
├── AGENTS.md                              # 面向 AI Coding Agent 的架构铁律与接入指南
├── LICENSE                                # Apache License 2.0
├── pyproject.toml                         # 包定义与 `audio-foundry` CLI 入口
├── requirements.txt                       # 核心音频 DSP 依赖
├── .env.example                           # 可选环境变量模板（零真实密钥）
├── docs/
│   ├── ARCHITECTURE_CN.md                 # 技术架构规范（中文）
│   ├── ARCHITECTURE.md                    # Technical Architecture Spec (English)
│   └── LOCAL_AUDIO_API.md                 # 可选本地生成式音频侧车 HTTP 契约
├── src/audio_foundry/
│   ├── config.py                          # 统一环境与路径配置
│   ├── contracts.py                       # 240 Hz 时钟与三大封闭 JSON Schema 校验
│   ├── meter.py                           # BS.1770-5 响度、4x 真峰、同步匹配、连发压测与五重硬门禁
│   ├── sources.py                         # Freesound CC0、多后端解码、AudioRAGIndex 与演示底材合成器
│   ├── engines.py                         # 管线规范化、环境检测、Apple AU 封装、双轨裁切与 DAW 分轨导出
│   ├── agents.py                          # 受限多 Agent 协同（Ollama / Gemini CLI / Codex CLI）
│   ├── generator.py                       # 三层合成、母带限幅、自动修补、距离矩阵 30->10 与变异进化
│   ├── tournament.py                      # SQLite 私有锦标赛状态机、防偏差选票、冷却与风格锚点
│   ├── web.py                             # 网页工作台后端、上传/ZIP 安全守卫与沙箱 CSP
│   ├── server.py                          # 纯标准库回环 HTTP 服务器（127.0.0.1）
│   ├── cli.py                             # 命令行入口 `audio-foundry`
│   ├── native/apple_au_renderer.swift     # macOS AVAudioEngine 离线 AudioUnit 渲染器
│   └── web_assets/
│       ├── arena.html                     # 音效锻造台网页前端
│       ├── arena.js                       # 宿主控制台 + 隔离 iframe 桥接 + 离线 Canvas 2D 回退
│       └── demos/                         # 6 款纯代码轻量 Three.js 示例特效
└── tests/
    ├── test_foundry.py                    # 核心编译、体检、源码索引、Agent 与锦标赛全离线单测
    └── test_server.py                     # 独立服务器、沙箱 CSP、CLI 与端到端盲听集成测试
```

---

## 六、运行测试（Testing）

全部测试均强制阻断真实外部 Socket（100% 离线、确定性可复现）：

```bash
python3 -B -m unittest discover -s tests -v
```

---

## 七、开源协议与商业使用说明（License）

- **本仓库编译器与工具源码**：采用 **[Apache License 2.0](./LICENSE)** 开源，允许个人与商业项目自由使用、修改与分发。
- **内置程序化演示底材**：由 `sources.generate_starter_pack()` 本地实时合成，采用 **CC0 1.0**（无版权限制），可自由用于个人与商业项目测试。
- **编译导出音效的授权边界**：
  - 使用你自己的商业授权本地录音、CC0 演示底材或 Freesound **CC0** 实录编译生成的成品 WAV / 双轨 / DAW 分轨（界面标记为 `可商用 / commercial_cleared`），可直接用于个人与商业游戏项目。
  - 若启用可选本地 AI 侧车（例如 **TangoFlux**），系统会自动在配方、索引、盲听揭晓与导出报告中传播 `contains_tangoflux: true` 与 `usage_status: "research_only"`（仅研究原型）标记，**请勿将标记为 `research_only` 的产物直接用于商业发行**。
  - 若使用未附带 CC0 元数据的本地底材或 ACE-Step 生成纹理，系统会标记为 `license_review`（授权待核），请在发行前核对原始素材许可。
