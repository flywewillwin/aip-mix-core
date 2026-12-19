# 快速开始（从两个 WAV 到一条母带）

## 0. 你需要什么

- 一条**人声** WAV（单声道或立体声都可以）
- 一条**成品伴奏** WAV（已经是完整编曲的立体声混音，不是分轨）
- Python 3.10+

两条音频必须：**48 kHz**、**同一起点**、没有削波。

> 想最快看到结果：装好后直接 `aip-mix quickdraft --vocal … --backing … --vocal-mode raw-basic --confirm-same-origin --out output/draft-v1`，它会自动转 48 kHz、切候选句、出草稿。草稿不可交付，确认句子后再走下面的正式流程。

## 1. 安装并自检

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e .
aip-mix doctor
```

`doctor` 的 `failed_required` 必须是空数组。ffmpeg 缺失只是没有 MP3，不影响 WAV 混音。

## 2. 统一到 48 kHz

```bash
aip-mix to48k vocal.wav backing.wav
# 或只检查： aip-mix to48k vocal.wav --check
```

它会生成 `vocal-48k.wav`、`backing-48k.wav`，并回报转换前后时长；**源文件不动**。
如果时长变了，先查清楚再继续（可能是工具补/裁了尾部样本）。

## 3. 确认同起点

```bash
aip-mix check-input --vocal vocal-48k.wav --backing backing-48k.wav --confirm-same-origin
```

只有你**确认过**两条音频从同一个零点开始，才加 `--confirm-same-origin`。
引擎不会自动对齐，也不会用能量/onset 去猜。

## 4. 生成并确认乐句

```bash
aip-mix plan suggest-boundaries --vocal vocal-48k.wav --out plan.json
```

这是**能量候选**，会把换气或伴奏尾音并进来。打开 `plan.json`：

```jsonc
{
  "schema_version": "aip-mix.phrases/v1",
  "source": "candidate",          // 改成 user_confirmed
  "confirmed_by": null,           // 改成 user
  "timebase": "user_declared_same_origin",
  "phrases": [
    { "name": "句1", "start_s": 2.20, "end_s": 5.74, "balance": true },
    { "name": "句2", "start_s": 5.96, "end_s": 9.18, "balance": true }
  ],
  "vocal_eq": { "bands": [ … ] }, // 修毛病起点，可改可删
  "deess": { "enabled": true, … } // 同上
}
```

规则：

- 句子不能重叠、不能倒退、每句至少 0.35 秒。
- 轻音/收尾句如果不该被拉平，写 `"balance": false`。
- 删掉整个 `vocal_eq` 或 `deess` 块，就是完全不做那项处理。
- 情绪类处理（混响、延迟、亮度、厚度）必须是你明确要的，才写进 `space` 等块。

如果录音底噪明显，可以先预览降噪，再把确认过的参数写进 plan：

```bash
aip-mix denoise --vocal vocal-48k.wav --out output/denoise-preview.wav
```

```jsonc
"vocal_denoise": {
  "enabled": true,
  "alpha": 1.5,          // 轻档；更脏可到 2.0，不建议 ≥2.5
  "beta": 0.03,
  "noise_seconds": "auto",
  "apply_to": ["lead"]
}
```

只允许与 `raw-basic` 同用；素材本身干净时工具会自动跳过（`applied=false`），不会硬削气声。

## 5. 校验 + 渲染

```bash
aip-mix plan validate --plan plan.json --vocal vocal-48k.wav

aip-mix render --mix-route finished-mix \
  --vocal vocal-48k.wav --backing backing-48k.wav \
  --plan plan.json --vocal-mode raw-basic --confirm-same-origin \
  --out output/v1
```

- 人声纯原始录音 → `raw-basic`（HP75、轻压缩、−15.5 LUFS 校准）
- 已在音频软件里处理过 → `au-processed`（保留现状，不重复基础链）

## 6. 验收与试听

```bash
aip-mix verify --version output/v1
```

`verify.ok=true` 表示技术验收通过：−14 LUFS ±0.3、真峰/采样峰 ≤ −1 dBFS、48 kHz/24-bit、分轨与哈希一致。
它**不代表**你已经喜欢这版。

## 7. 输出目录里有什么

| 文件 | 内容 |
|---|---|
| `母带_完整时间轴.wav` | 成品母带（48 kHz / 24-bit） |
| `母带_完整试听_320k.mp3` | 试听用（有 ffmpeg 时） |
| `混音_未母带.wav` | 母带前总线，用于复算 |
| `分轨/` | 逐句平衡后的人声、避让后的伴奏 |
| `逐句音量自动化.csv` | 每句增益，可直接对账 |
| `混音报告.json` | 全部设置、逐句结果、指标 |
| `verify-report.json` | 独立重算的验收结果 |
| `delivery-manifest.json` | 交付清单 + 文件哈希 |
| `handoff.json` | 给下游/归档的交接信封 |
| `phrase-plan-source.json` | 本次实际使用的 plan 归档 |

## 8. 常见问题

**“采样率 44100 != 48000”**
先跑 `aip-mix to48k`，不要改引擎。

**“人声比伴奏长 … 不允许自动裁切”**
说明两条不是同起点，或人声尾部多了内容。核对导出范围，别裁主体。

**“plan 未确认”**
`source` 还是 `candidate`。确认边界后改成 `user_confirmed`、`confirmed_by=user`。

**“输出目录必须位于 output/run 根内”**
`--out` 只能写到本仓库的 `output/` 或 `output/runs/`；用新版本号，别覆盖旧版。

**“分轨求和残差”验收失败**
说明预母带就削波了。先把伴奏整体降一点（`--backing-gain-db -1` 起试），或回伴奏端处理；不要直接改验收门限。
