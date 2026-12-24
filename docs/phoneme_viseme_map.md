# 6 岁中国儿童英语高频易错音素 → Viseme → ARKit BlendShape 对照表

本表与 [`curriculum/phoneme_visemes.json`](../curriculum/phoneme_visemes.json) 保持严格一致，供 iPad 端 `MouthRuleEvaluator`、虚拟老师口型放大镜 `MouthArticulationView` 及后端 `PronunciationAssessor` 共用。

| Viseme ID | 音素 IPA | 典型启蒙词 | 常见母语迁移难点 | 关键 ARKit BlendShape 目标区间 | 趣味儿童口型口诀（中 / 英） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `TH_TONGUE` | `/θ/`, `/ð/` | thanks, three, this | 常替代为 `/s/` 或 `/z/`（舌尖未探出） | `tongueOut: 0.35–1.00`<br>`jawOpen: 0.12–0.42` | **小舌头轻轻探出门，牙齿轻轻碰一碰**<br>_Show a tiny tongue tip between your teeth!_ |
| `F_V_BITE` | `/f/`, `/v/` | fine, fish, five | 易发成双唇音或上齿未轻触下唇 | `mouthRollLower: 0.30–0.90`<br>`jawOpen: 0.05–0.28` | **小白兔门牙，轻轻咬住下嘴唇吹风**<br>_Bunny teeth gently touch your bottom lip!_ |
| `AE_BIG_OPEN` | `/æ/` | apple, happy, cat | 开口度不够，容易与 `/e/` 混淆 | `jawOpen: 0.55–1.00`<br>`mouthSmile: 0.25–0.85` | **张大嘴巴，像咬一口大红苹果**<br>_Open wide like biting a big crunchy apple!_ |
| `EE_WIDE_SMILE` | `/iː/` | peach, sheep, eat | 嘴角未向两边拉开，音长偏短 | `mouthSmile: 0.50–1.00`<br>`jawOpen: 0.08–0.32` | **嘴角向两边咧开，像拍照片喊茄子**<br>_Make a big cheesy smile from ear to ear!_ |
| `OO_ROUND_LIPS` | `/uː/` | juice, blue, zoo | 双唇不够前突圆润 | `mouthPucker: 0.55–1.00`<br>`mouthFunnel: 0.35–0.90` | **小嘴巴嘟圆圆，像吹泡泡或学猫头鹰**<br>_Make a tiny round O like blowing a bubble!_ |
| `R_CURL` | `/r/` | rabbit, grape, red | 容易读成汉语 `r` 或 `/l/`，缺少圆唇卷舌 | `mouthFunnel: 0.35–0.85`<br>`mouthPucker: 0.25–0.75`<br>`jawOpen: 0.15–0.42` | **嘴唇微微向前嘟，舌尖向里卷成小滑梯**<br>_Round your lips a little and curl your tongue back!_ |
| `L_TIP_UP` | `/l/` | hello, lion, lemon | 词首或词尾舌尖未抵住上齿龈 | `jawOpen: 0.25–0.58`<br>`mouthSmile: 0.15–0.65`<br>`tongueOut: 0.00–0.25` | **嘴巴微张，舌尖像小火箭顶住上牙根**<br>_Open a bit and tap your tongue tip behind your top teeth!_ |
| `S_Z_TEETH` | `/s/`, `/z/` | sad, sun, zebra | 容易咬舌头或嘴唇太圆 | `mouthSmile: 0.30–0.80`<br>`jawOpen: 0.04–0.22`<br>`tongueOut: 0.00–0.15` | **牙齿轻轻合拢微笑，舌头藏里面吹出小嘶嘶**<br>_Keep teeth close, smile gently, and hiss like a little snake!_ |
| `M_B_P_CLOSED` | `/m/`, `/b/`, `/p/` | banana, monkey, panda | 双唇未完全抿紧就出声 | `mouthClose: 0.55–1.00`<br>`jawOpen: 0.00–0.15` | **上下嘴唇先紧紧亲一口，再轻轻爆开**<br>_Press your lips together for a kiss, then pop!_ |
| `SH_CH_FUNNEL` | `/ʃ/`, `/tʃ/` | sheep, fish, peach | 嘴唇偏平，缺少向外翘起的喇叭形 | `mouthFunnel: 0.48–1.00`<br>`mouthPucker: 0.30–0.85`<br>`jawOpen: 0.10–0.35` | **嘴唇像小喇叭向前翘起来，轻轻说嘘**<br>_Push your lips forward like a little trumpet and say shh!_ |

---

## 降级说明（非 TrueDepth iPad）

在不支持 ARKit Face Tracking 的 iPad 上，`VisionMouthAnalyzer` 通过 2D 唇部关键点几何比例估算上述指标：
- **高可靠维度**：`jawOpen`、`mouthSmile`、`mouthPucker`、`mouthFunnel`、`mouthClose`。
- **弱可观测维度**：`tongueOut`（`TH_TONGUE`）与 `mouthRollLower`（`F_V_BITE`）在 2D 关键点中无法直接测得深层舌尖信号，客户端会自动放宽对应指标权重并提示「跟着老师放大镜慢慢试」，同时结合语音评测结果完成综合打星。
