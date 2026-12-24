# Sprout 离线静态资产库（Offline-First · 0 GCP 费用）

本目录沉淀所有可在开发期预先生成并复用的静态教学资产，运行时通过 **iPad App Bundle 内置** 或 **`oci-main-sg` FastAPI `/assets` 静态路由** 直接分发，**0 GCP 实时推理消耗**。

---

## 核心原则

1. **省 GCP 额度 · 离线资产优先**：
   - 虚拟老师原画/表情、单词绘本插图、奖励贴纸、课程标准示范音与 Viseme 时间轴、课程脚本与常见误读口诀，一律在开发期使用 `agy` / Nano Banana 等离线工具生成并提交到本目录。
   - **严禁在运行时动态调用 GCP/Gemini 实时生成图片、贴纸或固定单词的示范音。**
   - GCP 云端额度仅保留给必须实时推理的环节：动态童声发音评测与开放式情景微对话，并受 `GCPBudgetGuard` 每日硬预算护栏保护。
2. **双端复用分发**：
   - 后端 FastAPI 启动时会自动检测仓库根目录 `assets/` 并挂载为 `GET /assets/*` 静态资源（匿名只读，不消耗 GCP 配额）。
   - iPad 客户端后续构建时可直接将精选静态资产同步打包进 App Bundle，实现离线秒开体验。

---

## 目录约定

```text
assets/
├── README.md        # 本说明与资产命名规范
├── teacher/         # 虚拟老师（小芽老师）原画、情绪状态图、口型放大镜参考插图、奖励贴纸
├── cards/           # 单元单词绘本插图与场景背景卡片（按 word_id / unit_id 命名）
└── audio/           # 课程标准示范音（16kHz WAV/MP3/M4A）及预计算的 Viseme 时间轴 JSON
```

### 推荐命名规范
- `assets/teacher/`：`miss_sprout_<mood>.png`（如 `miss_sprout_welcoming.png`、`miss_sprout_celebrating.png`）、`sticker_<name>.png`
- `assets/cards/`：`<unit_id>_cover.png`、`<word_id>.png`（与 `curriculum/units.json` 中的 `unit_id` / `word_id` 保持一致）
- `assets/audio/`：`<word_id>_normal.m4a`、`<word_id>_slow.m4a`、`<word_id>_visemes.json`
