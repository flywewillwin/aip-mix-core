# aip-mix-core

[![CI](https://github.com/flywewillwin/aip-mix-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/flywewillwin/aip-mix-core/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/flywewillwin/aip-mix-core?display_name=tag)](https://github.com/flywewillwin/aip-mix-core/releases)
[![License: GPL-3.0](https://img.shields.io/github/license/flywewillwin/aip-mix-core)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

**把「一段人声 + 一条成品伴奏」变成可复现、可验收、等待你试听的混音母带。**

一个确定性的混音核心：先检查输入，再逐句平衡人声、让伴奏给人声让路、给所有轨一条共享空间，最后按 −14 LUFS / ≤ −1 dBTP 出母带，并**独立重算验收**。

可选的一步**单次降噪**：只在你明确开启时执行，默认关闭；素材已经干净时工具会自己判定跳过，不会硬削气声。

- 不做猜和弦、不做修音高、不做时间拉伸、不隐式重采样。
- **不含任何风格预设**：温暖、清冷、空灵、遗憾……都必须写进你确认过的 plan 才会生效。
- 每一次输出都留下 plan、逐句增益 CSV、混音报告、独立验收报告、handoff 和文件哈希。

> **第一次使用先看 [docs/ONBOARDING.md](docs/ONBOARDING.md)**：先把项目拉到本地并装好环境，再传自己的音频。不要一上来就丢文件。

## English summary

**Turn one finished stereo accompaniment + one or two vocal takes into a reproducible, auditable, streaming-ready master.**

- Deterministic chain: input checks → per-phrase vocal balance → backing ducking → one shared space bus → −14 LUFS master → independent verify.
- Explicit 48 kHz conversion (`aip-mix to48k`); the engine itself never resamples silently.
- Optional single-pass denoise (light by default); it skips material that is already clean instead of thinning breath.
- Every run leaves a plan, per-phrase gain CSV, mix report, verify report, handoff and file hashes.
- No style presets. Warm, cold, ethereal, regretful — all of it must come from a plan the user confirmed.
- No pitch correction, time stretching, source separation or per-instrument processing.

```bash
python tools/requirements.py          # what must be installed (works before pip install)
python -m venv .venv && pip install -e .
aip-mix doctor

aip-mix quickdraft --vocal vocal.wav --backing backing.wav \
  --vocal-mode raw-basic --confirm-same-origin --out output/draft-v1
```

Requirements and per-OS install commands: [PREREQUISITES.md](PREREQUISITES.md).
Agent protocol: [AGENTS.md](AGENTS.md). Step-by-step: [QUICKSTART.md](QUICKSTART.md).
First run? Follow [docs/ONBOARDING.md](docs/ONBOARDING.md): clone the repo, install, then hand over audio.
License: GPL-3.0-only (the reverb/compressor dependency, pedalboard, is GPL-3.0).

---

## 1. 安装

**第一步是把项目放到本地**（clone 或下载 Release 源码 ZIP），让本地 AI 读到仓库里的 `AGENTS.md`；装好环境之后才传音频。需要 Python 3.10+、48 kHz 音频。建议用虚拟环境：

```bash
# 先看这台机器还缺什么（未安装依赖也能运行）
python tools/requirements.py

python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e .
aip-mix doctor
```

`doctor` 会检查依赖、ffmpeg（可选，用于 MP3 试听）和可写目录。MP3 不是必需：加 `--skip-mp3` 可只出 WAV。
完整的软件清单、各系统安装命令与“转述给用户”的模板见 [PREREQUISITES.md](PREREQUISITES.md)。

也可以非 editable 安装（`pip install .` 或 `pip install git+https://github.com/flywewillwin/aip-mix-core.git@v0.1.2`）：此时输出默认写到**当前工作目录**下的 `output/`，不会写进 Python 环境目录。

## 2. 六十秒上手

**最快路径（一条命令出草稿）：**

```bash
aip-mix quickdraft --vocal vocal.wav --backing backing.wav \
  --vocal-mode raw-basic --confirm-same-origin --out output/draft-v1
```

如果录音底噪明显，加 `--denoise light`（1.5/0.03；更脏再用 `medium`=2.0）。素材本来干净时工具会自动跳过，不会把气声削掉。

它会自动完成：转 48 kHz → 检查输入 → 候选切句 → 渲染草稿。草稿状态是 `draft_not_for_delivery`，**不能交付**。
把候选句子给用户确认后，锁定并正式渲染：

```bash
aip-mix plan confirm --plan output/runs/quickdraft-*/plan-candidate.json \
  --quote "用户确认原话" --vocal vocal-48k.wav
```

**分步路径（想自己控制每一步）：**

```bash
# 0) 先把采样率统一到 48 kHz（源文件不会被修改）
aip-mix to48k vocal.wav backing.wav

# 1) 确认两条音频同起点、格式正常
aip-mix check-input --vocal vocal-48k.wav --backing backing-48k.wav --confirm-same-origin

# 2) 生成候选乐句（只是能量候选，必须你确认边界）
aip-mix plan suggest-boundaries --vocal vocal-48k.wav --out plan.json
```

打开 `plan.json`，按你听到的换气/断句修正每一句的 `start_s`/`end_s`。
plan 里自动写入的 `vocal_eq`/`deess` 是**修毛病起点**（80 Hz 清理、220/380 Hz 轻收、齿音），可以改、可以删；删掉整块就是不做。

改完后用 `plan confirm` 锁定（它会校验、写入确认原话和时间，不接受空原话）：

```bash
aip-mix plan confirm --plan plan.json --quote "切点正确，开整" --vocal vocal-48k.wav
```

```bash
# 3) 校验并渲染
aip-mix plan validate --plan plan.json --vocal vocal-48k.wav
aip-mix render --mix-route finished-mix \
  --vocal vocal-48k.wav --backing backing-48k.wav \
  --plan plan.json --vocal-mode raw-basic --confirm-same-origin \
  --out output/v1

# 4) 独立验收
aip-mix verify --version output/v1
```

输出在 `output/v1/`：母带 WAV、可选 MP3、人声/伴奏分轨、逐句增益 CSV、混音报告、`verify-report.json`、`delivery-manifest.json`、`handoff.json`。

## 3. 命令

| 命令 | 作用 |
|---|---|
| `doctor` | 检查 Python 依赖、ffmpeg 和可写目录 |
| `requirements` | 输出需要安装的软件清单与转述给用户的说明（`tools/requirements.py` 未装依赖也能跑） |
| `to48k <文件或目录>` | 显式转成 48 kHz / 24-bit PCM WAV（不改源文件） |
| `denoise --vocal … --out …` | 预览单次降噪后的干声（默认轻档 1.5/0.03；不改源文件） |
| `check-input` | 检查采样率、同起点确认、长度、空音频/NaN、补尾帧数 |
| `plan suggest-boundaries` | 只生成能量候选乐句，不能直接正式渲染 |
| `plan confirm` | 用用户原话把候选 plan 锁成 `user_confirmed`（含审计），并做严格校验 |
| `plan validate` | 校验已确认的乐句 plan |
| `quickdraft` | 一条命令：转 48 kHz、检查、候选切句、出不可交付草稿 |
| `render` | 渲染混音并自动跑一次独立验收 |
| `verify --version` | 独立重算峰值、响度、乐句、分轨和文件哈希 |
| `approve-listening` | 你真实试听后记录认可（`--confirm-user-listened`）；发布另需授权 |
| `ticket <json>` | 受限自动化入口 |

常用可选参数：

```bash
--skip-mp3                 # 不出 MP3，只要 WAV
--candidate-draft          # 用候选乐句出试听草稿（draft_not_for_delivery，不能交付）
--support-vocal low.wav    # 第二轨人声；plan 必须显式声明 vocal_tracks
--backing-gain-db -2.0     # 伴奏静态衰减；默认 0
```

## 4. 它保证什么

- **母带**：−14.0 LUFS ±0.3，真峰与采样峰都 ≤ −1 dBFS，48 kHz / 24-bit。
- **时间轴**：完整保留，不自动去预备拍、不拉伸、不移动；人声比伴奏短只在尾部补零并记录帧数。
- **可复现**：所有处理参数写在 plan 里；`verify` 会按归档参数重算分轨并核对哈希。
- **边界**：`listening_approved` 只有你本人试听认可后才可能为 `true`；技术通过不等于听感认可。

## 5. 它不做什么

- 不猜和弦、BPM、拍数、结构、人声进入点。
- 不自动修音高、不做电音、不逐字/整曲拉伸、不做重复强降噪（单次降噪需显式开启）。
- 不隐式重采样（必须先用 `to48k` 显式转换）。
- 不做逐乐器 EQ/压缩/饱和、不做总线压缩、不做每轨独立混响。
- 不包含任何风格配方；风格属于调用方，不属于这个核心。

## 6. 采样率

引擎只接受 48 kHz。这是刻意的：静默重采样会改变声音、也让混音无法复现。
用 `aip-mix to48k`（或 ffmpeg/Audacity/AU）**在开工前转一次**即可，转换只改采样率，不动时间轴，并会回报转换前后时长是否一致。

## 7. 测试

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -p 'test_*.py' -v
```

真实交接单相关测试默认跳过；想启用就设置 `AIP_MIX_TEST_HANDOFF=<handoff.json>`。

## 8. 许可证

**GPL-3.0-only**。原因是核心依赖 `pedalboard`（混响/压缩）本身是 GPL-3.0：你可以自由使用、修改、商用，但**修改后再分发必须同样开源**。详见 [LICENSE](LICENSE)。
