# AGENTS.md — 给 AI 的操作手册

你面前是一个**确定性混音核心**。用户可能只说一句话，例如：

> “把 `vocal.wav` 和 `backing.wav` 混一下，要温暖一点，别太亮。”

你的任务不是自由发挥，而是：**用固定流程把它做成可复现、可验收的版本**。下面每条都是硬规则。

---

## 0. 一句话任务的标准动作

0. **先确认项目已在本地**。如果用户刚给你仓库地址（`https://github.com/flywewillwin/aip-mix-core`），
   先 clone 或解压 Release 源码 ZIP，进入项目根目录，读本文件；**在项目就位之前不要处理音频**。
   完整开场话术见 [docs/ONBOARDING.md](docs/ONBOARDING.md)。

1. **再查环境并把结果告诉用户**：

   ```bash
   python tools/requirements.py     # 未安装依赖时也能跑，只用标准库
   ```

   把返回里的 `report_to_user` 原样转述给用户，并说明缺什么、怎么装。
   `ok=false` 就停下，不要硬跑。
   装好后再跑 `aip-mix doctor`，`failed_required` 必须为空。
2. 检查两条文件：采样率不是 48 kHz 就先 `aip-mix to48k <文件…>`，然后只用 `-48k.wav` 继续；源文件永不修改。
3. 问用户三件事（一次问完，不要挤牙膏）：
   - 人声是**已在音频软件里处理过**（`au-processed`）还是**纯原始录音**（`raw-basic`）？
   - 人声与伴奏**是否同起点**？（只要你没得到明确确认，就不能加 `--confirm-same-origin`。）
   - 需要什么听感/最想解决什么/明确不要什么？
4. `aip-mix check-input --vocal … --backing … --confirm-same-origin`
5. 先出一条草稿：

   ```bash
   aip-mix quickdraft --vocal … --backing … \
     --vocal-mode <raw-basic|au-processed> --confirm-same-origin --out output/draft-v1
   ```

   它会自动转 48 kHz、检查输入、切候选句并渲染。状态是 `draft_not_for_delivery`，**不可交付**。

6. **停下来让用户确认乐句边界**。把候选句子列成表（句号、起止秒、时长）给用户看；不要自己认定。
7. 用户确认后，用他的原话锁定，再正式渲染、验收：

   ```bash
   aip-mix plan confirm --plan <plan-candidate.json> --quote "用户原话" --vocal <vocal-48k>
   aip-mix render … --plan <已确认 plan> --out output/v1
   aip-mix verify --version output/v1
   ```
8. 交付时给可播放文件路径 + 母带指标 + 需要用户判断的听感点。

**不要**在没有确认乐句前正式渲染。可以出 `--candidate-draft` 草稿，但必须明确说“草稿、不可交付”。

---

## 1. 硬门禁（不可绕过）

| 门禁 | 规则 |
|---|---|
| 同起点 | 必须用户明确确认；引擎不会自动对齐、不会用 RMS/onset 猜 |
| 乐句边界 | 必须用户确认；候选 plan 只能出草稿，正式渲染前必须 `plan confirm --quote` |
| 人声模式 | `raw-basic` 或 `au-processed` 必须问清；不能自动判断 |
| 采样率 | 只接受 48 kHz；用 `to48k` 显式转换，绝不隐式重采样 |
| 情绪处理 | EQ/混响/延迟/饱和/宽度必须写进用户确认过的 plan；不得“默认加一点” |
| 降噪 | 默认关闭；只有用户要求且 plan 写 `vocal_denoise.enabled=true` 才做；只能配 `raw-basic`；默认轻档 alpha 1.5 / beta 0.03，不建议 ≥2.5 |
| 试听认可 | `listening_approved` 只能由用户真实试听后在 `approve-listening` 写入；你不得自行改 true |

**降噪怎么问**：先问“这条录音底噪明显吗？要不要先降噪试一版？”
要的话先 `aip-mix denoise --vocal … --out <预览.wav>` 让用户 A/B，确认后再写进 plan。
素材本来干净时工具会自动跳过（`applied=false`），不要把它说成“已经降过噪”。

---

## 2. plan 里你可以改什么

只允许改这些，且必须有用户依据：

- `source` / `confirmed_by` / `confirmation_note`（用户确认后）
- `phrases[].start_s/end_s/name/balance`
- `vocal_eq.bands`（最多 8 段；`highpass/lowpass/lowshelf/highshelf/peak`）
- `deess`、`space`、`backing_processing`（只在用户明确要空间/让位时）
- `vocal_tracks`（明确的双轨对唱时才用）

**不要**新增 schema 不认识的字段——校验会直接拒绝。
**不要**把某首歌的数值当新歌默认：不同歌的 BPM、句边界、衰减量、混响参数都必须重新确认。

确认状态只能通过 `aip-mix plan confirm --quote "<用户原话>"` 写入；不要手改 `source`，也不要编造 `confirmation_note`。

---

## 3. 渲染命令模板

```bash
aip-mix render --mix-route finished-mix \
  --vocal <vocal-48k.wav> --backing <backing-48k.wav> \
  --plan <plan.json> --vocal-mode <raw-basic|au-processed> \
  --confirm-same-origin --out output/<新版本目录>
aip-mix verify --version output/<新版本目录>
```

- `--out` 必须在 `output/` 或 `output/runs/` 下；已存在的目录拒绝覆盖，改版本号另开。
- 渲染会自动跑一次 verify；再单独跑一次 `verify --version` 作为独立验收。
- 验收失败：**保留现场**，把错误原文和目录告诉用户；不要删目录、不要“顺手修好”后重跑同一路径。

---

## 4. 输出该怎么讲给用户

只讲人话：

- 母带响度（LUFS）、真峰、采样峰、时长、采样率/位深。
- 逐句增益是否触顶（报告 `at_gain_limit`）；触顶就说明哪句、为什么，请用户决定。
- 具体听感问题：哪句忽大忽小、哪个字被盖住、收尾轻音是否保留。

不要把大段 JSON、堆栈或内部路径贴给用户；给文件链接即可。

---

## 5. 风格不属于这个仓库

本核心**没有**任何风格预设。用户说“温暖/空灵/遗憾”，你的动作是：

1. 把用户原话记进 plan 的 `style_intent`；
2. 只翻译成 plan 里允许的少数参数；
3. 明确这是**本次的起点**，不是通用默认，听完再改一个变量。

如果用户要的风格需要逐乐器 EQ、饱和、每轨混响等本核心没有的能力：**如实说没有**，不要假装做过。

---

## 6. 失败与边界

- 输入不是 48 kHz、空音频、NaN/Inf、人声比伴奏长、起点不明：**停下并说明**，不要裁切或拉伸。
- 参数触顶或校验拒绝：把拒绝原因原样告诉用户，等用户决定。
- 任何“技术通过”都不能说成“已定版/已发布”。
