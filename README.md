# Sprout 🌱 — iPad 英语启蒙 AI 伙伴

面向 **6 岁儿童** 的 iPad 英语启蒙应用骨架，聚焦 **音素级发音矫正（Phonics / Articulation）**、**端侧实时口型引导（ARKit 52 BlendShapes + Vision 降级）** 与 **日常词汇情景微对话**。

---

## 核心特性

1. **虚拟老师与口型放大镜（Virtual Teacher & Mouth Magnifier）**
   - 卡通虚拟老师支持眨眼、倾听、鼓励与庆祝状态，内置矢量口型放大视图（`MouthArticulationView`），支持慢放演示 10 个中国儿童高频易错音素（如 `/θ/` 轻咬舌尖、`/f/` 上齿轻碰下唇、`/æ/` 张大嘴吃苹果等）。
2. **隐私优先的端侧口型矫正（On-Device Mouth Coaching）**
   - 摄像头画面 **100% 端侧处理，绝不上传或留存**。
   - 配备 TrueDepth 的 iPad 优先使用 ARKit `ARFaceAnchor.blendShapes`；无 TrueDepth 机型自动降级至 Apple Vision 2D 人脸关键点，统一由纯 Swift `MouthRuleEvaluator` 输出游戏化口型小贴士。
3. **GCP / Gemini 2.5 Flash 原生音频多模态发音评估（主路线 + 可插拔降级）**
   - **主推云端路线**：`GeminiAudioPronunciationAssessor` 将 **原始儿童音频（Base64 WAV/PCM）+ 目标词/音素 + iPad 端侧口型 BlendShape 数值** 一并送入 **GCP Vertex AI / Gemini 2.5 Flash 原生音频多模态模型**，避免传统 STT 转文字把童声误读“自动洗白”。
   - **可选备选 & 零 Key 离线降级**：保留 `AzureSpeechAssessor` 作为可选备选适配器（显式配置 `SPROUT_PRONUNCIATION_PROVIDER=azure` 且提供 `AZURE_SPEECH_KEY`/`AZURE_SPEECH_REGION`），并内置零 Key 的 `HeuristicLocalAssessor` 与本地课程对话引擎，确保离线与单测 100% 闭环。
   - **严格正向激励**：永远不出现红叉，每次跟读给出 **1–3 颗星** 与温和中英双语口型引导，并把误读音素直接映射回对应 Viseme 放大演示。
4. **5–8 分钟生活单元微课堂 + 护眼守卫**
   - 遵循「听示范 → 看口型放大跟读 → 发音+口型双反馈 → 3 轮情景微对话 → 集星庆祝」闭环，内置 10 分钟护眼休息提醒与乘法家长门控（`ParentalGateView`）。
5. **离线资产优先（省 GCP 额度）+ `oci-main-sg` 强制中转（iPad 无翻墙）**
   - **离线资产优先（Offline-First）**：虚拟老师原画/表情、单词绘本插图、奖励贴纸、课程标准示范音与 Viseme 时间轴、课程脚本与常见误读口诀一律在开发期离线生成并打包进 `assets/`（通过 iPad Bundle 或 `/assets` 静态路由分发），运行时 **0 GCP 费用**；GCP 仅用于动态童声发音评测与开放式对话，并受 `GCPBudgetGuard` 每日硬预算护栏保护。
   - **`oci-main-sg` 强制中转**：iPad 处于无翻墙环境，短期不做端侧直连 Google/GCP；所有云端请求强制走 **`iPad → HTTPS（oci-main-sg FastAPI 网关）→ GCP Vertex AI / Gemini`**，绝不向 iPad 下发任何 GCP 密钥，并通过 `SPROUT_GATEWAY_TOKEN` 保护公网中转入口。

---

## 目录结构

```text
sprout/
├── AGENTS.md                         # 儿童隐私、OAuth 合规红线、正向教育与工程规范
├── README.md                         # 项目总览与启动指南
├── docs/
│   ├── architecture.md               # 端云数据流、GCP/Gemini 原生音频与 ARKit/Vision 架构
│   └── phoneme_viseme_map.md         # 10 个核心音素 → Viseme → BlendShape 阈值对照表
├── assets/                           # 离线静态资产库（开发期离线生成，运行时 0 GCP 费用）
│   ├── README.md                     # 资产规范与命名约定
│   ├── teacher/                      # 虚拟老师原画、表情、贴纸
│   ├── cards/                        # 单词绘本插图与场景卡片
│   └── audio/                        # 标准示范音与预计算 Viseme 时间轴
├── curriculum/
│   ├── phoneme_visemes.json          # 10 个核心音素/Viseme 共享定义
│   └── units.json                    # 3 个启蒙单元、15 个高频词与 3 轮情景对话
├── ipad/
│   ├── project.yml                   # XcodeGen 工程描述（iPadOS 17+, Landscape）
│   └── SproutEnglish/                # 原生 SwiftUI 客户端源码
│       ├── App/                      # 应用入口
│       ├── Models/                   # 课程与评估模型（与 curriculum JSON 对齐）
│       ├── Avatar/                   # 虚拟老师与口型放大镜动画视图
│       ├── MouthCoaching/            # BlendShape 采样、纯 Swift 规则引擎、ARKit/Vision 分析器
│       ├── Pronunciation/            # AVAudioEngine 16kHz 录音与 SG 中转网关客户端
│       ├── Dialogue/                 # 课堂状态机与 10 分钟护眼计时器
│       └── Views/                    # 横屏儿童双栏主舞台与家长门控
└── backend/
    ├── pyproject.toml                # uv 依赖配置
    ├── app/
    │   ├── main.py                   # FastAPI 网关、SG Bearer 鉴权中间件与 /assets 挂载
    │   ├── models.py                 # Pydantic v2 请求/响应模型（含 budget_fallback）
    │   ├── curriculum.py             # curriculum/*.json 加载与索引
    │   ├── services/
    │   │   ├── budget_guard.py       # GCP 每日调用上限 & 音频大小上限硬预算护栏
    │   │   ├── gemini_client.py      # 官方 GCP Vertex AI / Gemini API REST 传输与鉴权
    │   │   ├── pronunciation.py      # 主推 Gemini 原生音频评测 + Azure 备选 + 本地启发式
    │   │   └── dialogue.py           # 主推 Gemini 对话 + OpenAI 兼容备选 + 儿童安全护栏
    │   └── static/ipad-preview/
    │       └── index.html            # 零构建 iPad 横屏交互原型页
    └── tests/                        # pytest 完整测试套件
```

---

## 快速开始（Linux / macOS 均可运行后端与 iPad 交互原型）

### 1. 安装依赖并运行测试
```bash
cd backend
uv sync
uv run pytest -v
```

### 2. 启动后端服务并打开 iPad 交互原型
```bash
cd backend
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
启动后在浏览器访问：
- **iPad 横屏交互原型**：`http://localhost:8000/`
- **离线静态资产目录（0 GCP 消耗）**：`http://localhost:8000/assets/README.md`
- **API 文档（Swagger UI）**：`http://localhost:8000/docs`
- **健康检查与当日 GCP 剩余配额**：`http://localhost:8000/health`

### 3. `oci-main-sg` 中转网关鉴权与 GCP 预算护栏配置

由于 iPad 无翻墙环境，生产链路强制走 **`iPad → HTTPS（oci-main-sg FastAPI 网关）→ GCP Vertex AI / Gemini`**，iPad 端不保存任何 GCP 密钥。部署到 `oci-main-sg` 时建议配置以下环境变量：

```bash
# 1. 公网中转鉴权（配置后 /api/v1/* 强制要求 Authorization: Bearer <token>；/health 与 /assets 保持匿名只读）
export SPROUT_GATEWAY_TOKEN="replace-with-strong-random-token"

# 2. GCP 每日硬预算护栏（防账单跑飞；超限或超大音频自动降级到本地免费引擎并透出 budget_fallback=true）
export SPROUT_GCP_DAILY_CALL_LIMIT="60"   # 可选，默认 60 次/日（按 Asia/Shanghai 自然日计数）
export SPROUT_MAX_AUDIO_BYTES="512000"    # 可选，默认 512000 字节（约 500KB）
```

> 本地开发不设置 `SPROUT_GATEWAY_TOKEN` 时默认放行，开箱即用。

### 4. 启用云端 AI（主推 GCP Vertex AI / Gemini 2.5 Flash）

> **凭据合规红线**：严禁借用或复用 `agy`（Antigravity）OAuth 凭据作为业务 App 后端调用 API。所有云端凭据必须使用官方 GCP Vertex AI（ADC / 服务账号）或独立 Google AI Studio API Key，仅通过环境变量注入，切勿硬编码或提交 `.env`。

后端默认使用零 Key 本地引擎；按以下优先级自动解析云端 Provider：
`SPROUT_PRONUNCIATION_PROVIDER` 显式指定 > **GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`)** > **Gemini API (`GEMINI_API_KEY`)** > **Azure (`AZURE_SPEECH_KEY`)** > 离线免费 `HeuristicLocalAssessor`。

```bash
# 方式 A（推荐，生产首选）：GCP Vertex AI（Gemini 2.5 Flash 原生音频多模态 + 儿童对话）
export GOOGLE_CLOUD_PROJECT="your-gcp-project-id"
export GOOGLE_CLOUD_LOCATION="us-central1"          # 可选，默认 us-central1
export SPROUT_GEMINI_MODEL="gemini-2.5-flash"       # 可选，默认 gemini-2.5-flash
# 使用官方 GCP ADC（GOOGLE_APPLICATION_CREDENTIALS 或 gcloud auth application-default login），
# 或在短期调试时通过环境变量提供：
# export VERTEX_ACCESS_TOKEN="$(gcloud auth application-default print-access-token)"

# 方式 B（轻量体验）：Google AI Studio / Gemini API
export GEMINI_API_KEY="your-gemini-api-key"
export SPROUT_GEMINI_MODEL="gemini-2.5-flash"       # 可选，默认 gemini-2.5-flash

# 可选备选 1：显式切换至 Azure AI Speech Pronunciation Assessment
export SPROUT_PRONUNCIATION_PROVIDER="azure"
export AZURE_SPEECH_KEY="your-azure-speech-key"
export AZURE_SPEECH_REGION="eastasia"

# 可选备选 2：显式切换至兼容 OpenAI Chat Completions 的儿童安全对话网关
export SPROUT_DIALOGUE_PROVIDER="openai"
export SPROUT_LLM_API_KEY="your-llm-key"
export SPROUT_LLM_BASE_URL="https://api.openai.com/v1"
export SPROUT_LLM_MODEL="gpt-4o-mini"
```

---

## 在 Mac 上生成并编译到 iPad（XcodeGen）

1. 在 macOS 上安装 [XcodeGen](https://github.com/yonaskolb/XcodeGen)（需要 Xcode 15+）：
   ```bash
   brew install xcodegen
   ```
2. 在 `ipad/` 目录生成 Xcode 工程：
   ```bash
   cd ipad
   xcodegen generate
   open SproutEnglish.xcodeproj
   ```
3. 在 Xcode 中：
   - 选择 **Signing & Capabilities**，填入你的 Apple Developer Team ID。
   - 连接真机 iPad（iPadOS 17+，推荐带 Face ID / TrueDepth 摄像头的 iPad Pro；其他 iPad 将自动降级为 Vision 2D 关键点模式）。
   - 在家长门控设置（`ParentalGateView`）中配置 `oci-main-sg` HTTPS 中转网关地址（例如 `https://sprout.your-domain.com`）与可选 `SPROUT_GATEWAY_TOKEN` Bearer Token（本地调试亦可填写局域网地址 `http://<Mac-LAN-IP>:8000`），点击 **Run** 即可体验。
