# 第一次使用：三步

给“用户 + 他的本地 AI”看的开场顺序。**第一步永远是把项目拉到本地**——本地模型要先能读到仓库里的 `AGENTS.md`、`QUICKSTART.md` 和代码，才谈得上帮你混音。

---

## 第一步：把项目拉到本地，装好环境

把下面这段发给你的 AI（把路径换成你想放的位置）：

```text
请把 AIP 混音核心这个开源项目拉到本地并准备好。

仓库：https://github.com/flywewillwin/aip-mix-core
目标：最新 Release（当前 v0.1.3）
放在：<例如 D:\AIP\aip-mix-core 或 ~/aip-mix-core>

请按顺序做：
1. 用 git clone 把仓库拉下来；如果这台机器没有 Git，
   就下载 Release 页面的源码 ZIP 并解压到同一位置。
2. 进入项目目录，先运行：python tools/requirements.py
   把它报告的缺失软件用中文列给我（Python 版本、缺哪些包、ffmpeg 有没有），
   缺必需项就先停下问我。
3. 我确认后，用 Python 3.10+ 建虚拟环境并安装：
   pip install -e .
4. 运行 aip-mix doctor，把 failed_required 和项目根路径告诉我。
5. 读一遍项目根目录的 AGENTS.md，告诉我你准备好了。

现在先不要处理任何音频。
```

完成后，AI 应该能告诉你：

- 项目放在哪个绝对路径；
- Python 版本是否 ≥3.10；
- 缺哪些包、ffmpeg 是否可用；
- `doctor` 是否通过。

> 如果本地模型不能执行命令，就让它把命令一条条列出来，你复制到终端执行，再把输出贴回去。

---

## 第二步：传文件、说需求，先出草稿

项目已经在本地之后，再把音频发给 AI：

```text
项目已经在 <上一步的路径>。现在帮我混一版。

- 人声：<人声文件路径>
- 伴奏：<伴奏文件路径>
- 人声状态：原始录音，没加任何效果 / 已经在软件里处理过（二选一）
- 我已确认：人声和伴奏是同一起点
- 想要的感觉：<例如 温暖贴耳 / 遗憾克制>
- 最想解决：<例如 人声忽大忽小、被伴奏盖住>
- 不要：<例如 不要太亮、不要大混响>

按项目里的 AGENTS.md 执行：
先 to48k / check-input，再用 quickdraft 出草稿；
把候选乐句的起止秒列成表让我确认，不要自己认定。
```

这时 AI 会产出 `draft_not_for_delivery` 草稿和一张候选句子表。

---

## 第三步：确认句子，正式混音

```text
句子确认：
1) x.xx–x.xx
2) x.xx–x.xx
（不对的句子直接告诉我改成多少）

按这个边界确认，然后正式 render + verify，
把母带 WAV、试听 MP3 和需要我判断的听感点给我。
```

AI 会执行：

```bash
aip-mix plan confirm --plan <候选plan> --quote "用户确认：<你的原话>" --vocal <48k人声>
aip-mix render --mix-route finished-mix ... --out output/v1
aip-mix verify --version output/v1
```

---

## 放在哪里、输出在哪

- 建议把项目放在一个固定目录（例如 `D:\AIP\aip-mix-core`），以后都复用它；
- `pip install -e .`（editable）时，输出在**项目目录**下的 `output/`；
- `pip install .` / 从 git 安装时，输出在**当前工作目录**下的 `output/`。

## 常见卡点

| 现象 | 处理 |
|---|---|
| 没有 Git | 下载 Release 源码 ZIP，解压后 `pip install <解压目录>` |
| 没有 Python | 装 Python 3.10+，安装时勾选 Add to PATH |
| `tools/requirements.py` 报缺包 | 按它给的 `pip install ...` 命令装 |
| 装上后 `doctor` 报 ffmpeg 缺失 | 只影响 MP3；可用 `--skip-mp3`，或另装 ffmpeg |
| 采样率不是 48 kHz | 不用管，`quickdraft` 会自动 `to48k` |
| 本地模型读不到文件 | 确认它的工作目录指向 clone 下来的项目根目录 |
