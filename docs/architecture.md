# Sprout 系统架构设计

本文档说明 **Sprout** 如何在「儿童隐私零妥协」与「严守官方凭据边界」的前提下，以 **GCP Vertex AI / Gemini 2.5 Flash 原生音频多模态 + iPad 端侧 ARKit/Vision 口型** 为主路线，实现音素级发音矫正与儿童安全微对话。

---

## 1. 端云协同数据流

```mermaid
flowchart LR
    subgraph iPad["iPadOS 17+ 客户端（端侧隐私边界）"]
        CAM["前置摄像头<br/>(画面绝不离端)"] --> AR{"TrueDepth 可用?"}
        AR -- "是" --> ARKIT["ARKitFaceMouthAnalyzer<br/>52 BlendShapes (60fps)"]
        AR -- "否" --> VISION["VisionMouthAnalyzer<br/>VNDetectFaceLandmarksRequest"]
        ARKIT --> SAMPLE["MouthBlendShapeSample<br/>(纯数值 0~1)"]
        VISION --> SAMPLE
        SAMPLE --> RULE["MouthRuleEvaluator<br/>纯 Swift 几何规则引擎"]
        RULE --> AVATAR["VirtualTeacherView &<br/>MouthArticulationView"]

        MIC["AVAudioEngine<br/>16kHz Mono PCM + VAD"] --> CLIENT["PronunciationClient"]
        SAMPLE -. "仅匿名数值摘要<br/>(无图像/无人脸特征)" .-> CLIENT
        STAGE["LessonSessionViewModel<br/>课堂状态机 + 10分钟护眼"] <--> AVATAR
        STAGE <--> CLIENT
    end

    subgraph Cloud["Python FastAPI 网关（backend/）"]
        API["FastAPI Endpoints<br/>/assess-pronunciation<br/>/dialogue/turn"]
        PRON["PronunciationAssessor"]
        GEMINI_AUD["GeminiAudioPronunciationAssessor<br/>GCP Vertex AI / Gemini 2.5 Flash<br/>(原始音频 + 口型数值多模态)"]
        AZURE["AzureSpeechAssessor<br/>(可选备选 IPA 适配器)"]
        LOCAL["HeuristicLocalAssessor<br/>(零 Key 本地闭环)"]
        DLG["ChildSafeDialogueService<br/>(GeminiDialogueProvider 主推 +<br/>安全护栏 + Viseme 时间轴)"]
        CURR["curriculum/*.json<br/>共享课程与音素库"]

        API --> PRON
        PRON --> GEMINI_AUD
        PRON -. "可选备选" .-> AZURE
        PRON --> LOCAL
        API --> DLG
        CURR --> PRON
        CURR --> DLG
    end

    CLIENT -- "HTTPS JSON / 短语音片段 + 口型数值" --> API
    API -- "1-3 颗星 + 目标 Viseme +<br/>双语口诀 + Viseme 时间轴" --> STAGE
```

### ASCII 简化视图（隐私边界）

```text
+-------------------------------------------------------+       TLS (No Video / No PII)      +------------------------------------------+
| iPad (Local Privacy Sandbox)                          |                                    | FastAPI AI Gateway (backend/)            |
|                                                       |                                    |                                          |
|  [Camera] -> [ARKit / Vision] -> [MouthRuleEvaluator] |                                    |  /api/v1/phonemes                        |
|     (Video frames NEVER leave device)                 |                                    |  /api/v1/lessons                         |
|                                                       | -- raw audio + word + mouth nums ->|  /api/v1/assess-pronunciation            |
|  [Mic 16kHz PCM] -> [LessonSessionViewModel]          | <- stars(1-3) + viseme + cues ---- |    -> Gemini 2.5 Flash (Vertex/API)      |
|  [VirtualTeacherView + MouthArticulationView]         |                                    |    -> AzureSpeech (opt) / LocalHeuristic |
|  [ParentalGateView + 10-min Eye-Care Guard]           |                                    |  /api/v1/dialogue/turn                   |
+-------------------------------------------------------+                                    |    -> GeminiDialogue + Safety + Visemes  |
                                                                                             +------------------------------------------+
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

### 3.1 为什么主推 GCP / Gemini 2.5 Flash 原生音频多模态
1. **避免传统 STT“自动洗白”童声误读**：通用语音转文字（ASR/STT）语言模型倾向于把 6 岁孩子说的 `"sanks"` 自动纠偏转写为 `"thanks"`，从而漏掉 `/θ/` 咬舌缺失。`GeminiAudioPronunciationAssessor` 将 **原始音频（Base64 WAV/PCM）+ 目标词/音素定义 + iPad 端侧口型 BlendShape 数值** 一并提交给 **Gemini 2.5 Flash** 原生音频多模态模型，直接基于声学细节与口型几何联合打分，并强制返回结构化 JSON（音素得分、`focus_viseme_id`、1–3 星及双语儿童口型小贴士）。
2. **官方鉴权双模式与 OAuth 红线**：
   - **GCP Vertex AI 模式（优先）**：通过 `GOOGLE_CLOUD_PROJECT`（及可选 `GOOGLE_CLOUD_LOCATION`，默认 `us-central1`）配合标准 GCP ADC（`GOOGLE_APPLICATION_CREDENTIALS` / `gcloud auth application-default` 或 `VERTEX_ACCESS_TOKEN`）调用 Vertex AI 端点，企业级数据不用于模型训练，更契合儿童隐私合规。
   - **Google AI Studio / Gemini API 模式（次选）**：通过 `GEMINI_API_KEY`（及可选 `SPROUT_GEMINI_MODEL`，默认 `gemini-2.5-flash`）调用 `generativelanguage.googleapis.com`。
   - **严守 OAuth 红线**：**严禁借用或复用 `agy`（Antigravity）OAuth 凭据作为业务 App 后端调用 API**；后端绝不读取本地开发工具 OAuth 令牌，所有密钥均只从官方环境变量读取。
3. **Provider 自动解析优先级与优雅降级**：
   - 自动解析顺序：`SPROUT_PRONUNCIATION_PROVIDER` 显式指定 > **GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`)** > **Gemini API (`GEMINI_API_KEY`)** > **Azure (`AZURE_SPEECH_KEY` + `AZURE_SPEECH_REGION`)** > 离线免费 `HeuristicLocalAssessor`。
   - **可选备选 `AzureSpeechAssessor`**：保留 IPA 音素评分适配器，仅在显式配置 `SPROUT_PRONUNCIATION_PROVIDER=azure`（或未配置 GCP/Gemini 但提供了 Azure 密钥）时启用。
   - **零 Key 离线降级 `HeuristicLocalAssessor`**：当无音频、未配置云端凭据或云端调用异常时，自动无缝降级到本地启发式评估器，确保 6 岁儿童的课堂体验永不中断。
4. **误读音素 → Viseme 口型联动**：
   - 评测一旦发现某个目标音素得分偏低（例如 `/θ/` 得分 < 80），后端与客户端会立刻定位到该音素对应的 `viseme_id`（`TH_TONGUE`），驱动虚拟老师自动展开「口型放大镜」慢放示范，并用儿童口诀提示（如「小舌头轻轻探出一点点，像小蛇吐舌头」）。
5. **全正向评分映射（禁止红叉）**：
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
