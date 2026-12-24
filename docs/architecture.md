# Sprout 系统架构设计

本文档说明 **Sprout** 如何在「儿童隐私零妥协」的前提下，实现 iPad 端侧口型实时矫正与端云协同音素级发音评测。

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
        AZURE["AzureSpeechAssessor<br/>(IPA 音素评分)"]
        LOCAL["HeuristicLocalAssessor<br/>(零 Key 本地闭环)"]
        DLG["ChildSafeDialogueService<br/>(儿童词表 + Viseme 时间轴)"]
        CURR["curriculum/*.json<br/>共享课程与音素库"]

        API --> PRON
        PRON --> AZURE
        PRON --> LOCAL
        API --> DLG
        CURR --> PRON
        CURR --> DLG
    end

    CLIENT -- "HTTPS JSON / 短语音片段" --> API
    API -- "1-3 颗星 + 目标 Viseme +<br/>双语口诀 + Viseme 时间轴" --> STAGE
```

### ASCII 简化视图（隐私边界）

```text
+-------------------------------------------------------+       TLS (No Video / No PII)      +--------------------------------------+
| iPad (Local Privacy Sandbox)                          |                                    | FastAPI AI Gateway (backend/)        |
|                                                       |                                    |                                      |
|  [Camera] -> [ARKit / Vision] -> [MouthRuleEvaluator] |                                    |  /api/v1/phonemes                    |
|     (Video frames NEVER leave device)                 |                                    |  /api/v1/lessons                     |
|                                                       | -- audio + target_word + nums ---> |  /api/v1/assess-pronunciation        |
|  [Mic 16kHz PCM] -> [LessonSessionViewModel]          | <- stars(1-3) + viseme + cues ---- |    -> AzureSpeech / LocalHeuristic   |
|  [VirtualTeacherView + MouthArticulationView]         |                                    |  /api/v1/dialogue/turn               |
|  [ParentalGateView + 10-min Eye-Care Guard]           |                                    |    -> ChildSafeDialogue + Visemes    |
+-------------------------------------------------------+                                    +--------------------------------------+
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

### 3.1 为什么采用端云分层 + 可插拔 Provider
1. **端侧离线优先**：iPad 端保留 `LocalPreviewAssessor`，网络不佳或开发阶段可直接结合端侧口型采样完成演示闭环。
2. **后端可插拔 `PronunciationAssessor`**：
   - **生产首选 `AzureSpeechAssessor`**：Azure AI Speech Pronunciation Assessment 原生支持 **IPA 音素级（Phoneme-level）评分**，能精确指出 `/θ/` 读成 `/s/` 或 `/æ/` 开口不足，并支持儿童短单词与短句评估。
   - **零 Key 默认实现 `HeuristicLocalAssessor`**：当未配置 `AZURE_SPEECH_KEY` 时自动启用，结合目标词音素、语音转写文本（或模拟输入）与可选端侧口型数值，给出确定性的音素得分、1–3 颗星与对应 `viseme_id`。
3. **误读音素 → Viseme 口型联动**：
   - 评测一旦发现某个目标音素得分偏低（例如 `/θ/` 得分 < 75），后端与客户端会立刻定位到该音素对应的 `viseme_id`（`TH_TONGUE`），驱动虚拟老师自动展开「口型放大镜」慢放示范，并用儿童口诀提示（如「小舌头轻轻探出一点点，像小蛇吐舌头」）。
4. **全正向评分映射（禁止红叉）**：
   - 综合得分 `>= 82`：**3 颗星**（太棒啦！超级标准！）
   - 综合得分 `60 ..< 82`：**2 颗星**（很接近啦！再来试试小口型！）
   - 综合得分 `< 60`：**1 颗星**（勇敢开口真棒！跟我一起看放大镜慢动作~）

---

## 4. 虚拟老师对话与 Viseme 时间轴

`ChildSafeDialogueService` 在生成老师回复时，强制遵守 6 岁儿童安全护栏：
- 回复控制在 **1–2 句、总词数 <= 14 词**，使用日常高频简单词。
- 若孩子回答简短或发音有偏差，采用 **温柔复述（Gentle Recast）**（如孩子说 `"aple"`，老师回应 `"Yummy! It is a big red apple! Can you say apple?"`）。
- 每次回复同步返回 `viseme_timeline`（毫秒级时间戳 + `viseme_id`），iPad 端与 Web 原型均可在语音播报期间实时驱动虚拟老师口型同步动画。
