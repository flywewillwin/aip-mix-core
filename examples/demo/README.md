# 演示：不用准备素材，先跑通一遍

这个目录会生成一段 8 秒的合成“人声 + 伴奏”（44.1 kHz，故意不达标）和一份已确认的 plan，
用来验证安装是否正常，也顺便演示 `to48k` 这一步。

```bash
python examples/demo/make_demo.py
```

它会打印四条命令。依次执行：

```bash
aip-mix to48k examples/demo/out/vocal.wav examples/demo/out/backing.wav
aip-mix check-input --vocal examples/demo/out/vocal-48k.wav \
                    --backing examples/demo/out/backing-48k.wav --confirm-same-origin
aip-mix render --mix-route finished-mix \
  --vocal examples/demo/out/vocal-48k.wav \
  --backing examples/demo/out/backing-48k.wav \
  --plan examples/demo/out/plan.json \
  --vocal-mode raw-basic --confirm-same-origin \
  --out output/demo-v1
aip-mix verify --version output/demo-v1
```

期望结果：

- `to48k` 生成 `*-48k.wav`，并回报时长一致；
- `render` 输出 JSON，`out` 指向 `output/demo-v1`；
- `verify` 的 `ok` 为 `true`，`errors` 为空，母带约 −14 LUFS。

演示素材是纯正弦音，**不是音乐**，只用于确认链路。它不进版本库（见 `.gitignore`）。
