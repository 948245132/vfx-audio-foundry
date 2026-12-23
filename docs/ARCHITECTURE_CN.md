# VFX Audio Foundry — 技术架构规范

> **语言**：**中文 (当前)** · [**English**](./ARCHITECTURE.md)

本文档详细说明 **VFX Audio Foundry（音效锻造台）** 的内部模块边界、240 Hz 统一时间基准、ITU-R BS.1770-5 五重硬体检门禁、防偏差盲听锦标赛状态机与安全隔离设计。

---

## 一、系统全景与流水线拓扑

VFX Audio Foundry 将游戏音效制作工程化为一条**可确定复现的「编译 → 体检 → 盲听进化 → 交付」流水线**：

```mermaid
flowchart TB
    subgraph INPUT["1. 特效时间轴契约（240 Hz 统一时钟）"]
        VFX["内置 3D 特效 / 拖入 JS, HTML, ZIP, MP4, WebM"]
        KF["4 关键帧：起手 / 爆发峰 / 拖尾 / 收尾"]
        TL["vfx_timeline.v1（48 kHz / 240 Hz / 响度档位）"]
        VFX --> KF --> TL
    end

    subgraph PLAN["2. 可选多 Agent 有限协同策划"]
        OC["Ollama 本地策划"]
        GD["Gemini CLI 总监"]
        CD["Codex CLI 只读总监"]
        OC --> GD --> CD
    end

    subgraph COMPILE["3. 三层合成与五重硬门禁体检（30 → 10）"]
        RAG["AudioRAGIndex（Freesound CC0 / 本地库 / 演示包）"]
        AI["可选本地 AI 侧车（TangoFlux / ACE-Step）"]
        MIX["三层混音：瞬态 Transient + 主体 Body + 低频 Sub"]
        AU["可选 macOS Apple AU 离线渲染（AVAudioEngine）"]
        MASTER["立体声联动压缩 + 前瞻软限幅 + BS.1770-5 定标"]
        GATE["G1~G5 五重硬门禁 + 最多 2 次干净源自动修补"]
        RANK["Z 标准化声学距离矩阵 + 分层 4/4/2 抽选"]
        RAG --> MIX
        AI --> MIX
        MIX --> AU --> MASTER --> GATE --> RANK
    end

    subgraph ARENA["4. 防偏差五键盲听进化擂台（SQLite 持久化）"]
        BALLOT["海选 A（5→2）→ 海选 B（5→2）→ 四强决赛（4→1）"]
        MUT["自然语言批注变异（4 挑战者）+ 匿名守擂"]
        LOCK["定稿锁定 + 提取风格锚点 + 双轨裁切与 DAW 干分轨"]
        RANK --> BALLOT --> MUT --> LOCK
    end

    TL --> PLAN --> COMPILE
```

---

## 二、240 Hz 规范时钟与封闭契约（`contracts.py`）

- **时间精度**：视觉关键帧与音频采样严格对齐在 `240 Hz` 时钟上（`1 tick = 200 samples @ 48 kHz`），彻底消除 60fps 浮点舍入累积误差。
- **三份封闭 JSON Schema**（支持 `contracts.json_schemas()` 导出与运行时强校验）：
  1. `vfx_timeline.v1`：特效 ID、需求描述、运行档位（`godot_combat.v1` / `generic.v1`）、四关键帧及有符号对齐窗口、连发压测配置。
  2. `audio_inspection_report.v1`：30 条候选的完整声学测量指标、五重硬门禁逐条判定结果与 `N × N` 对称声学特征距离矩阵。
  3. `llm_qa_verdict.v1`：路由结果（`PROMOTE_TO_ARENA` / `AUTO_PATCH_PYTHON` / `REJECT_REGEN`）、五维评分、修补次数（`≤ 2`）与最终晋级的 10 条候选 ID。

---

## 三、声学测量与 G1~G5 五重硬门禁（`meter.py`）

所有候选与最终交付 WAV 均会先量化为干净的 **48 kHz / 立体声 / 16-bit PCM WAV**（剥离所有多余 RIFF chunk），再重新解码执行检测，确保指标与实际交付字节完全一致：

1. **G1 · 格式与有效信号**：校验 `48000 Hz / Stereo / PCM_16 / WAV` 与非静音有限信号。
2. **G2 · 无削波与真峰值**：削波采样数 `= 0`、4 倍多相过采样 True Peak `≤ 目标上限`（战斗默认 `-1.5 dBTP`）、DC 直流偏置 `≤ 0.015`。
3. **G3 · ITU-R BS.1770-5 响度**：短于 400 ms 自动采用 `padded_400ms_proxy` 补零对齐；候选阶段容差 `±1.5 LU`，双轨最终导出收紧至 `±0.5 LU`。
4. **G4 · 时序对齐与尾音边界**：
   - 起音延迟（相对峰值 `-20 dB` 处）`≤ max_onset_ms`（战斗档 `≤ 5 ms`）。
   - 基于局部显著度（prominence）的爆发峰对齐，自动排除平滑持续正弦波的伪峰。
   - 有效尾音（`-50 dB` 衰减点）严格不超过 `fade_out` / `max_safe_tail_ms`。
5. **G5 · 多发连射叠音压测（Spam Test）**：模拟高频连续触发 + 音高微扰 + 达到并发上限时抢占最老活跃声道（oldest-live voice stealing），确保连发总线不削波且 `≤ 0.0 dBTP`。

### 干净源自动修补（Clean-Source Auto-Patch）

可修复的门禁失败会触发白名单 DSP 修补（`trim_leading_ms`、`shift_ms`、`fade_tail_to_ms`、`high_shelf_db`、`low_shelf_db`、`gain_db`、`compress_gentle`），**每次修补都从原始未量化源素材重新渲染**，每条血缘最多允许 2 次修补，超限自动淘汰并触发定向补抽。

---

## 四、分层 30 → 10 抽选与防偏差盲听擂台（`tournament.py`）

- **三池分层探索**：每批生成 30 条（`12 safe` 稳妥 + `12 variant` 四风格变体 `heavy/arcade/starlight/tight` + `6 wildcard` 跨材质瞬态/倒放探索），从五维综合评分：`同步 30%`、`语义 25%`、`冲击 20%`、`耐听 15%`、`多样性 10%`。
- **防同质化距离约束**：基于 Z-score 标准化后的频段分布、频谱质心、起音、峰值因子与尾音时长计算欧氏 + 余弦混合距离，晋级 10 条（`4/4/2`）之间强制满足最小声学距离 `≥ 0.08` 与 SHA-256 去重。
- **只衰减等响度盲听副本**：每张盲听选票自动将同组候选**只做非正增益衰减**对齐至同一 LUFS 响度，杜绝「更大声听起来更好听」的心理声学偏差；同时也支持一键切换至「真实响度」与「连发 4 × 240 ms」试听。
- **SQLite 事务状态机**：
  - 乐观锁 `state_version` + 幂等键 `idempotency_key` 防连点并发冲突。
  - `海选 A (5→2)` → `海选 B (5→2)` → `四强决赛 (4→1)` → `首轮揭晓` → `批注变异 (4 挑战者) + 匿名守擂`。
  - 原版连续守擂 2 次或显式定稿后进入 `LOCKED_FINAL`，保存无路径信息的 **风格锚点（Style Anchor）** 供新任务复用；满 3 轮未锁定时触发冷却 `cooldown`，新周期自动换用全新底材。

---

## 五、安全与隐私隔离边界

- **仅限回环监听**：HTTP 服务强制绑定 `127.0.0.1`，严格校验 `Host`、`Origin` 与 `Sec-Fetch-Site`，且禁用访问日志以防止 OAuth 回调码和盲听 Token 泄漏到终端。
- **特效沙箱隔离**：上传的 JS/HTML/ZIP 运行在 `iframe sandbox="allow-scripts"`（禁止 `allow-same-origin`）与严格 CSP 下，完全无法访问 `/api/*`；ZIP 解压强制拦截路径穿越、符号链接、加密包、超 100 文件与超 30 MB 解压炸弹。
- **盲听零泄漏投影**：选票激活期间仅返回 22 位随机 URL-safe 令牌；池标签、得分、素材来源、文件路径与 Agent 轨迹在投票锁票前绝不下发。
- **受限顾问式 Agent**：Ollama / Gemini CLI / Codex CLI 仅在隔离空目录运行，剥离敏感环境变量，强制 JSON 校验、参数钳制与双向密钥脱敏；音频文件始终留在本机。
