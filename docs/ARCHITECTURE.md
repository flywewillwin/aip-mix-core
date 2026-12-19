# 架构

## 一条链路

```text
vocal.wav ─┐
           ├─ check-input ─> 逐句平衡 ─> 共享空间 ─> 母带 ─> verify
backing.wav┘        │             │             │
                    │             ├─ 伴奏动态避让
                    │             └─ 干声/湿声归档
                    └─ 48 kHz / 同起点 / 长度 / NaN / 削波检查
```

固定处理顺序：

1. **输入检查**：48 kHz、单/双声道、非空、无 NaN/Inf、同起点确认、长度关系。
2. **人声基础链**（仅 `raw-basic`）：75 Hz 高通 → 轻压缩 → −15.5 LUFS 校准。
3. **plan 显式处理**：`vocal_eq`、`deess`（没有就完全不做）。
4. **逐句平衡**：按确认的乐句测 LUFS，中位数目标，+5/−4 dB 限幅，65 ms 平滑，一次残差修正。
5. **伴奏避让**：跟随人声活动包络的全频动态让位（默认 −2.2 dB），可选静态增益。
6. **共享空间**：所有轨并联送入同一条混响/延迟湿声总线（默认关闭）。
7. **母带**：−14 LUFS ±0.3，真峰/采样峰 ≤ −1 dBFS，48 kHz/24-bit PCM。
8. **独立验收**：从归档文件重算分轨、湿声、求和、峰值与哈希。

## 不变式

- **时间轴不移动**：不做对齐、不拉伸、不裁主体；人声短只补尾部零并记录帧数。
- **参数只来自 plan**：引擎不内置风格、不补默认空间、不隐式重采样。
- **可复现**：同一输入 + 同一 plan = 同一字节输出；`verify` 按归档参数重算。
- **不覆盖**：输出目录已存在就拒绝，另开版本。
- **验收独立**：`verify` 不信任报告里的结论，自己重算。

## 输出证据

```text
output/<version>/
├── 母带_完整时间轴.wav
├── 混音_未母带.wav
├── 分轨/lead_逐句平衡.wav
├── 分轨/backing_随人声轻避让.wav
├── 逐句音量自动化.csv
├── 混音报告.json          # 设置 + 逐句结果 + 指标
├── verify-report.json     # 独立重算结果
├── delivery-manifest.json # 文件哈希清单
├── handoff.json           # 交接信封（aip.handoff/v1）
├── phrase-plan-source.json
└── run-evidence/          # job-manifest.json + events.jsonl
```

## 模块

| 模块 | 职责 |
|---|---|
| `cli.py` | 命令入口、参数校验、输出边界 |
| `config.py` | 配置解析、doctor、路径展开 |
| `audio_io.py` | 读取、规格检查、同起点/长度策略 |
| `intake.py` | 伴奏 handoff 校验（可选入口） |
| `phrases.py` | plan schema 校验、候选边界 |
| `engine.py` | 基础链、逐句平衡、避让、母带、指标 |
| `multitrack.py` | 双轨人声与角色曲线 |
| `tracks.py` | 双轨声明校验 |
| `space.py` | 共享混响/延迟湿声总线 |
| `render.py` | 编排整个渲染并写报告 |
| `verify.py` | 独立验收 |
| `evidence.py` | 独立 handoff / run manifest |
| `to48k.py` | 显式 48 kHz 转换 |

## 扩展原则

- 新能力默认**关闭/中性**，不能改变已有 plan 的输出。
- 新参数必须进 plan、可校验、可复现；不能藏在代码默认值里。
- 风格属于调用方：核心只提供机制，不内置审美。
