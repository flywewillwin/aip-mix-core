# 贡献指南

欢迎修 bug、补测试、改文档。这个核心的目标是**确定、可复现、可验收**，所以改动要守住几条线。

## 本地开发

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate；macOS/Linux: source .venv/bin/activate
pip install -e .
aip-mix doctor

# 测试（Linux/macOS）
PYTHONPATH=src:tests python -m unittest discover -s tests -p 'test_*.py' -v
# Windows PowerShell
$env:PYTHONPATH="src;tests"; python -m unittest discover -s tests -p "test_*.py" -v
```

测试只用合成音频，不下载模型，不调用付费服务。真实交接单测试默认跳过，设置 `AIP_MIX_TEST_HANDOFF` 才启用。

## 硬约束

1. **不引入隐式默认**：新能力默认关闭或中性，绝不能改变已有 plan 的输出字节。
2. **不隐式重采样/对齐/拉伸**：需要这些就必须是显式、可审计的一步（参考 `to48k`）。
3. **不内置风格**：不要往核心里加“空灵/温暖/遗憾”预设。风格是调用方的事；核心只提供参数机制。
4. **不覆盖历史**：输出目录已存在就拒绝；版本递增另开。
5. **验收独立**：`verify` 必须能只靠归档文件重算，不信任报告里的结论。
6. **证据完整**：新增处理必须写进报告与 `production-notes` 式事实，并说明没做什么。

## 提交前

- `aip-mix doctor` 通过。
- 相关测试通过；新增行为要有测试。
- 如果改了参数语义，同步更新 `QUICKSTART.md` 和 `docs/ARCHITECTURE.md`。

## 许可证

本项目是 GPL-3.0-only。提交代码即表示你同意以同一许可证发布。
注意：核心依赖 `pedalboard`（GPL-3.0），不能在不改变依赖的前提下改成更宽松的许可证。
