# 运行前需要安装什么

给用户、也给调用这个项目的 AI 看。**AI 在动手前必须先跑一次检查，并把结果转述给用户**，不要默默跳过。

## 一键检查（推荐先跑这个）

```bash
python tools/requirements.py      # 只依赖标准库，未装依赖也能跑
aip-mix requirements              # 装好之后也可以用 CLI 查看同一份报告
```

输出里的 `report_to_user` 就是可以直接念给用户的话；`ok=false` 时不要继续混音。

## 必需

| 项 | 版本 | 说明 | 安装 |
|---|---|---|---|
| Python | 3.10+ | 运行环境 | python.org / 系统包管理器 |
| numpy | >=1.24,<3 | 数值计算 | `pip install -e .` 会自动装 |
| scipy | >=1.10,<2 | 滤波/重采样/统计 | 同上 |
| soundfile | >=0.12,<1 | 读写 WAV/FLAC | 同上 |
| pyloudnorm | >=0.1.1,<1 | LUFS 测量 | 同上 |
| pedalboard | >=0.9.26,<0.10 | 压缩器/混响（GPL-3.0） | 同上 |

一条命令装齐：

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate；macOS/Linux: source .venv/bin/activate
pip install -e .
```

## 可选

| 项 | 用途 | 没有会怎样 |
|---|---|---|
| ffmpeg | 生成 320k MP3 试听 | 只出 WAV；混音与验收不受影响 |
| ffprobe | 诊断辅助 | 不影响混音 |

安装：

```bash
# Windows
winget install --id Gyan.FFmpeg -e
# 或 choco install ffmpeg -y

# macOS
brew install ffmpeg

# Ubuntu/Debian
sudo apt-get update && sudo apt-get install -y ffmpeg
```

## AI 的转述模板

> 运行这个混音工具需要：Python 3.10+、五个 Python 包（numpy / scipy / soundfile / pyloudnorm / pedalboard），
> 以及可选的 ffmpeg（只用于 MP3 试听）。
> 我这台机器上：Python 3.12 ✅、Python 包全部就绪 ✅、ffmpeg 未安装 ⚠️（不影响 WAV 混音）。
> 需要我先把 ffmpeg 装上吗？

## 注意

- 不要为了装上而修改系统 PATH、降级 NumPy 或安装音源插件。
- `pedalboard` 是 GPL-3.0；本项目整体按 GPL-3.0 发布。
- 依赖版本范围写在 `pyproject.toml`，`requirements` 报告会按同一份清单检查。
