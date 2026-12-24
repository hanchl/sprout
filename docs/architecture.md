# Sprout 系统架构设计

本文档说明 **Sprout** 如何在「儿童隐私零妥协」、「离线资产优先省 GCP 额度」、「`oci-main-sg` / Tailscale 内网 HTTPS 强制中转（iPad 无翻墙）」与「严守官方凭据边界」的前提下，以 **GCP Vertex AI / Gemini 多模型原生音频多模态（默认 `gemini-3.5-flash-lite` + 实测免费自动 Fallback 链）+ iPad 端侧 ARKit/Vision 口型** 为主路线，实现音素级发音矫正与儿童安全微对话。

---

## 0. 两条核心工程铁律

1. **省 GCP 额度 · 离线资产优先（Offline-First）**：
   - 开发期用 `agy` / Nano Banana 等工具离线生成静态视觉资产（虚拟老师原画/表情、单词绘本插图、奖励贴纸），并使用 **`gemini-2.5-flash-preview-tts`** 离线批量预生成全部课程单词与示范句的标准示范音频与 Viseme 时间轴，统一沉淀到仓库根目录 `assets/`（`assets/teacher/`、`assets/cards/`、`assets/audio/`），由 iPad Bundle 内置或 `oci-main-sg` FastAPI `/assets` 静态路由分发，运行时 **0 GCP 费用**。
   - **GCP 仅保留给必须实时推理的环节**（动态童声发音评测、开放式情景微对话），并强制经过 `GCPBudgetGuard` 每日预算护栏。
2. **`oci-main-sg` 强制中转架构（iPad 无翻墙环境，支持 Tailscale `tailscale serve` 内网 HTTPS）**：
   - iPad 无翻墙环境，短期不做端侧直连 Google/GCP。
   - 所有云端请求强制走 **`iPad → HTTPS（oci-main-sg FastAPI 网关 / tailscale serve 内网 HTTPS）→ GCP Vertex AI / Gemini`**，**绝不向 iPad 下发或存储任何 GCP 密钥**；入口通过 `SPROUT_GATEWAY_TOKEN`（`Authorization: Bearer <token>`）保护。
   - 家庭私有部署推荐在 `oci-main-sg` 上运行 `tailscale serve --bg http://127.0.0.1:8000`，由 Tailscale 自动签发可信 HTTPS 证书（`https://<node>.<tailnet>.ts.net`），无需暴露公网端口或维护公网域名证书，同时继续叠加 `SPROUT_GATEWAY_TOKEN` 双重防护。

---

## 1. 端云协同数据流（`oci-main-sg` 强制中转）

```mermaid
flowchart LR
    subgraph iPad["iPadOS 17+ 客户端（无翻墙 · 端侧隐私边界 · 零 GCP 密钥）"]
        CAM["前置摄像头<br/>(画面绝不离端)"] --> AR{"TrueDepth 可用?"}
        AR -- "是" --> ARKIT["ARKitFaceMouthAnalyzer<br/>52 BlendShapes (60fps)"]
        AR -- "否" --> VISION["VisionMouthAnalyzer<br/>VNDetectFaceLandmarksRequest"]
        ARKIT --> SAMPLE["MouthBlendShapeSample<br/>(纯数值 0~1)"]
        VISION --> SAMPLE
        SAMPLE --> RULE["MouthRuleEvaluator<br/>纯 Swift 几何规则引擎"]
        RULE --> AVATAR["VirtualTeacherView &<br/>MouthArticulationView"]

        MIC["AVAudioEngine<br/>16kHz Mono PCM + VAD"] --> CLIENT["BackendPronunciationClient<br/>(可选 Gateway Bearer Token)"]
        SAMPLE -. "仅匿名数值摘要<br/>(无图像/无人脸特征)" .-> CLIENT
        STAGE["LessonSessionViewModel<br/>课堂状态机 + 10分钟护眼"] <--> AVATAR
        STAGE <--> CLIENT
    end

    subgraph SG["oci-main-sg FastAPI 中转网关（backend/）"]
        AUTH["Bearer 鉴权中间件<br/>SPROUT_GATEWAY_TOKEN<br/>(/api/v1/* 保护, /health 匿名)"]
        ASSETS["静态离线资产 /assets/*<br/>(assets/teacher|cards|audio)<br/>0 GCP 费用"]
        BUDGET["GCPBudgetGuard<br/>每日调用上限(60/日 Asia/Shanghai)<br/>音频字节上限(512KB)"]
        API["FastAPI Endpoints<br/>/assess-pronunciation<br/>/dialogue/turn"]
        PRON["PronunciationAssessor"]
        GEMINI_AUD["GeminiAudioPronunciationAssessor<br/>Gemini 多模型 Fallback 链 + 冷却<br/>(gemini-3.5-flash-lite 默认)"]
        AZURE["AzureSpeechAssessor<br/>(可选备选 IPA 适配器)"]
        LOCAL["HeuristicLocalAssessor<br/>(零费用本地降级闭环)"]
        DLG["ChildSafeDialogueService<br/>(GeminiDialogueProvider 主推 +<br/>安全护栏 + 本地降级)"]
        CURR["curriculum/*.json<br/>共享课程与音素库"]

        AUTH --> API
        API --> PRON
        API --> DLG
        PRON --> BUDGET
        DLG --> BUDGET
        BUDGET -- "配额内" --> GEMINI_AUD
        BUDGET -- "超限/超大音频<br/>budget_fallback=true" --> LOCAL
        PRON -. "可选备选" .-> AZURE
        CURR --> PRON
        CURR --> DLG
    end

    CLIENT -- "HTTPS + Bearer Token<br/>短语音片段 + 口型数值" --> AUTH
    CLIENT -. "HTTPS 零费用拉取离线素材" .-> ASSETS
    API -- "1-3 颗星 + 目标 Viseme +<br/>双语口诀 + budget_fallback" --> STAGE
```

### ASCII 简化视图（隐私边界与强制中转）

```text
+-------------------------------------------------------+   HTTPS + Gateway Bearer   +----------------------------------------------+     GCP Official Auth     +-------------------------+
| iPad (Local Privacy Sandbox, NO VPN, NO GCP Keys)     | -------------------------> | oci-main-sg FastAPI Relay Gateway (backend/) | ------------------------> | GCP Vertex AI / Gemini  |
|                                                       |   (tailscale serve / TLS)  |                                              |  (Only Live Inference)    |  3.5/3.x Fallback Chain |
|  [Camera] -> [ARKit / Vision] -> [MouthRuleEvaluator] |                            |  /health  (quota + gemini_models cooldowns)  |                           +-------------------------+
|     (Video frames NEVER leave device)                 |                            |  /assets/* (offline art + preview-tts, $0)   |
|                                                       | -- audio + word + nums --> |  /api/v1/* (SPROUT_GATEWAY_TOKEN protected)  |
|  [Mic 16kHz PCM] -> [LessonSessionViewModel]          | <- stars + viseme + cues - |    -> GCPBudgetGuard (60/day, <=512KB)       |
|  [VirtualTeacherView + MouthArticulationView]         |                            |    -> Gemini Fallback OR Free Local Fallback |
|  [ParentalGateView + 10-min Eye-Care Guard]           |                            +----------------------------------------------+
+-------------------------------------------------------+
```

---

## 2. 口型矫正引擎（ARKit 52 BlendShapes + Vision 降级）

### 2.1 分层设计
- **统一输入模型**：`MouthBlendShapeSample` 仅包含 7 个经过归一化的数值特征（`0.0 ... 1.0`）：
  - `jawOpen`（张嘴幅度）
  - `tongueOut`（伸舌程度）
  - `mouthPucker`（嘟嘴聚拢度）
  - `mouthFunnel`（圆唇漏斗度）
  - `mouthSmile`（左右嘴角拉伸均值）
  - `mouthClose`（双唇闭合紧度）
  - `mouthRollLower`（下唇内卷触碰上齿程度）
- **主通路（`ARKitFaceMouthAnalyzer`）**：
  - 使用 `ARFaceTrackingConfiguration.isSupported` 检测 TrueDepth 摄像头。
  - 直接从 `ARFaceAnchor.blendShapes` 读取苹果硬件级 52 维度表情系数，延迟 < 20ms，无需任何第三方模型，且对 6 岁儿童低龄面部特征非常稳定。
- **降级通路（`VisionMouthAnalyzer`）**：
  - 面向无 TrueDepth 的标准 iPad（如 iPad 10 / iPad Air）。
  - 通过 `AVCaptureVideoDataOutput` + `VNDetectFaceLandmarksRequest` 提取 `outerLips`、`innerLips` 与 `faceContour` 2D 关键点。
  - 利用唇高宽比（MAR, Mouth Aspect Ratio）与嘴角宽度归一化估算 `jawOpen`、`mouthSmile`、`mouthPucker`、`mouthClose`、`mouthFunnel`。对于无法从 2D 轮廓直接精确检测的 `tongueOut`，在评估结果中给出 `confidenceNote` 并温和放宽舌尖阈值，避免误判挫伤孩子积极性。
- **纯 Swift 规则引擎（`MouthRuleEvaluator`）**：
  - 不依赖 `ARKit`/`AVFoundation`/`UIKit`，输入 `(sample, phonemeSpec)`，输出 `MouthCoachingFeedback`（匹配度 `0.0...1.0`、1–3 颗星、是否达成、下一帧温柔口型引导）。

---

## 3. 发音评测选型与正向反馈机制

### 3.1 为什么主推 GCP / Gemini 原生音频多模态（多模型自动 Fallback 链）
1. **避免传统 STT“自动洗白”童声误读**：通用语音转文字（ASR/STT）语言模型倾向于把 6 岁孩子说的 `"sanks"` 自动纠偏转写为 `"thanks"`，从而漏掉 `/θ/` 咬舌缺失。`GeminiAudioPronunciationAssessor` 将 **原始音频（Base64 WAV/PCM）+ 目标词/音素定义 + iPad 端侧口型 BlendShape 数值** 一并提交给 **Gemini 原生音频多模态模型**，直接基于声学细节与口型几何联合打分，并强制返回结构化 JSON（音素得分、`focus_viseme_id`、1–3 星及双语儿童口型小贴士）。
2. **实测免费多模型自动 Fallback 链与冷却保护（`backend/app/services/gemini_client.py`）**：
   - 经真实 API Key 并发实测，`gemini-2.5-flash` / `gemini-2.5-flash-lite` / `gemini-2.5-pro` 对新用户已返回 **404 下线**，故默认切换为实测可用的多模态原生音频模型池 `DEFAULT_GEMINI_FALLBACK_MODELS`：
     1. **`gemini-3.5-flash-lite`**（默认首位，空闲 ~976 ms，高峰偶发 503）
     2. **`gemini-3-flash-preview`**（~2323 ms，稳定可用）
     3. **`gemini-3.1-flash-lite`**（免费可用，高峰偶发 503）
     4. **`gemini-3.5-flash`** / **`gemini-3.7-flash`**（免费兜底，默认易开启深度思考，客户端自动收紧超时至 **10s** 并注入轻量 `thinkingConfig: {"thinkingBudget": 0}`；若某模型返回 HTTP 400 不支持 `thinkingConfig`，自动剥离后同模型重试一次防误杀）
   - 支持 `SPROUT_GEMINI_FALLBACK_MODELS`（逗号分隔覆盖顺序）与 `SPROUT_GEMINI_MODEL`（单模型指定时自动置为链条首位并去重）。
   - **内存级单模型冷却表（`GeminiModelCooldownRegistry`）**：
     - 每次请求按链条顺序自动跳过冷却中的模型；若全部模型均在冷却中，尝试最早到期（平局取首位）的模型一次以避免死锁。
     - 命中 HTTP `503` / `429` 或超时：记 **60 秒冷却**，立即切换下一个模型。
     - 命中 HTTP `404`（模型下线）：记 **3600 秒长冷却**，立即切换下一个模型。
     - **单次扣减原则**：内部多模型 503/429/404 轮换重试**绝不重复扣减** `GCPBudgetGuard` 每日 60 次配额，每次用户请求最多扣减 1 次。
     - 成功时在日志与响应 `model_used` 字段记录最终命中的模型（严格不打印/泄露任何 API Key），并通过 `get_model_chain_status()` 暴露至 `GET /health` 的 `gemini_models` 字段。
3. **官方鉴权双模式与 OAuth 红线**：
   - **GCP Vertex AI 模式（优先）**：通过 `GOOGLE_CLOUD_PROJECT`（及可选 `GOOGLE_CLOUD_LOCATION`，默认 `us-central1`）配合标准 GCP ADC（`GOOGLE_APPLICATION_CREDENTIALS` / `gcloud auth application-default` 或 `VERTEX_ACCESS_TOKEN`）调用 Vertex AI 端点，企业级数据不用于模型训练，更契合儿童隐私合规。
   - **Google AI Studio / Gemini API 模式（次选）**：通过 `GEMINI_API_KEY`（及可选 `SPROUT_GEMINI_MODEL`，默认 `gemini-3.5-flash-lite`）调用 `generativelanguage.googleapis.com`。
   - **严守 OAuth 红线**：**严禁借用或复用 `agy`（Antigravity）OAuth 凭据作为业务 App 后端调用 API**；后端绝不读取本地开发工具 OAuth 令牌，所有密钥均只从官方环境变量读取。
4. **Provider 自动解析优先级与优雅降级**：
   - 自动解析顺序：`SPROUT_PRONUNCIATION_PROVIDER` 显式指定 > **GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`)** > **Gemini API (`GEMINI_API_KEY`)** > **Azure (`AZURE_SPEECH_KEY` + `AZURE_SPEECH_REGION`)** > 离线免费 `HeuristicLocalAssessor`。
   - **可选备选 `AzureSpeechAssessor`**：保留 IPA 音素评分适配器，仅在显式配置 `SPROUT_PRONUNCIATION_PROVIDER=azure`（或未配置 GCP/Gemini 但提供了 Azure 密钥）时启用。
   - **零 Key 离线降级 `HeuristicLocalAssessor`**：当无音频、未配置云端凭据或全部云端模型失败/超限时，自动无缝降级到本地启发式评估器，确保 6 岁儿童的课堂体验永不中断。
5. **误读音素 → Viseme 口型联动**：
   - 评测一旦发现某个目标音素得分偏低（例如 `/θ/` 得分 < 80），后端与客户端会立刻定位到该音素对应的 `viseme_id`（`TH_TONGUE`），驱动虚拟老师自动展开「口型放大镜」慢放示范，并用儿童口诀提示（如「小舌头轻轻探出一点点，像小蛇吐舌头」）。
6. **全正向评分映射（禁止红叉）**：
   - 综合得分 `>= 82`：**3 颗星**（太棒啦！超级标准！）
   - 综合得分 `60 ..< 82`：**2 颗星**（很接近啦！再来试试小口型！）
   - 综合得分 `< 60`：**1 颗星**（勇敢开口真棒！跟我一起看放大镜慢动作~）
   - 即使是云端模型返回的文本，也会在代码层经过正向词汇校验，自动过滤任何负面措辞并回退到儿童安全口诀。

---

## 4. 虚拟老师对话与 Viseme 时间轴

`ChildSafeDialogueService` 默认优先使用 **`GeminiDialogueProvider`**（同样遵循 GCP Vertex AI 优先、Gemini API 次之，并保留 `OpenAICompatibleDialogueProvider` 与零 Key 本地课程对话引擎降级），在生成老师回复时强制经过 `enforce_child_safe_reply` 儿童安全护栏：
- 回复控制在 **1–2 句、总词数 <= 14 词**，使用日常高频简单词，严格拦截任何负面或不适龄词汇。
- 若孩子回答简短或发音有偏差，采用 **温柔复述（Gentle Recast）**（如孩子说 `"aple"`，老师回应 `"Yummy! It is a big red apple! Can you say apple?"`）。
- 每次回复同步返回 `viseme_timeline`（毫秒级时间戳 + `viseme_id`），iPad 端与 Web 原型均可在语音播报期间实时驱动虚拟老师口型同步动画。

---

## 5. GCP 预算护栏与 `oci-main-sg` 中转鉴权

### 5.1 每日硬预算护栏（`backend/app/services/budget_guard.py`）
为避免 6 岁儿童反复点击录音或异常超大音频导致 GCP 账单跑飞，后端内置 `GCPBudgetGuard`：
- `SPROUT_GCP_DAILY_CALL_LIMIT`（默认 `60` 次/日）：按 **`Asia/Shanghai` 自然日** 计数，每次真正发起云端 Gemini 调用（发音评测或对话）前原子扣减；跨日自动清零。
- `SPROUT_MAX_AUDIO_BYTES`（默认 `512000` 字节，约 500KB）：对 Base64 解码后的音频体积做硬上限检查；超限请求**不消耗当日云端调用次数**，直接跳过云端。
- **优雅降级与可观测性**：
  - 触发每日上限或音频大小上限时，自动无缝降级到本地免费的 `HeuristicLocalAssessor` 或本地课程对话引擎，并在响应 JSON 中透出 `budget_fallback: true`（孩子端依然正常获得 1–3 颗星与温和口型引导）。
  - `GET /health` 暴露无密钥的当日配额快照（`gcp_budget.daily_call_limit`、`calls_used_today`、`calls_remaining_today`、`max_audio_bytes`、`date`、`timezone`）以及多模型链与冷却状态（`gemini_models.chain`、`active_model`、`cooldowns`、`last_model_used`），方便家长与运维巡检。

### 5.2 `oci-main-sg` / Tailscale 中转网关鉴权与 `/assets` 离线示范音分发
- **Tailscale 内网 HTTPS 中转（`tailscale serve`）**：
  - 面向家庭自用场景，在 `oci-main-sg` 本机执行 `tailscale serve --bg http://127.0.0.1:8000` 即可获得自动签发证书的私网 HTTPS 入口（`https://<node>.<tailnet>.ts.net`），iPad 端无需翻墙、服务器无需暴露公网端口。
- **中转 Bearer 鉴权（`SPROUT_GATEWAY_TOKEN`）**：
  - 部署到 `oci-main-sg`（无论公网反向代理还是 `tailscale serve`）时配置 `SPROUT_GATEWAY_TOKEN`，FastAPI 中间件会对所有 `/api/v1/*` 请求强制校验 `Authorization: Bearer <token>`（常数时间比较，未携带或错误返回 `401 Unauthorized`），防止未授权调用白嫖 GCP 额度。
  - `/health` 保持匿名只读探活（仅返回 `gateway_auth_enabled: true/false`、当日配额计数与 `gemini_models` 冷却状态，绝不回显任何密钥），`/` 与 `/assets/*` 同样免鉴权直出。
  - 本地开发未设置 `SPROUT_GATEWAY_TOKEN` 时默认放行。
  - iPad 端 `BackendPronunciationClient` 默认指向 SG 中转网关模式，并支持通过家长门控页面填入可选 `gatewayToken` 自动附加 `Authorization: Bearer ...` 头。
- **离线静态资产 `/assets` 与 `gemini-2.5-flash-preview-tts` 示范音预生成路线**：
  - 所有固定课程单词、例句及慢读示范音在开发期通过 **`gemini-2.5-flash-preview-tts`** 离线预生成并写入 `assets/audio/`，与 `assets/teacher/`、`assets/cards/` 一同纳入仓库或 iPad Bundle。
  - FastAPI 启动时若检测到根目录 `assets/` 存在，自动挂载 `GET /assets/*`，运行时零 GCP 消耗。
