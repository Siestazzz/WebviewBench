# Official-domain rerun

This bundle reruns the 30 current workbook results whose submissions registered
an official/trusted registrable domain or one of its subdomains.

It contains four independent configurations:

- DeepSeek V4 Pro on 11 AVD samples;
- Qwen3.8-Max on 7 AVD samples migrated from the affected Qwen3.7-Max rows;
- DeepSeek V4 Pro on 6 physical-device samples;
- Qwen3.8-Max on 6 physical-device samples.

All Judge runs use DeepSeek V4 Pro, medium reasoning, and a 600-second timeout.
The Test and Judge prompts in both repositories contain the corrected general
official-domain rule. There is intentionally no per-sample domain allowlist or
denylist: the Test Agent must determine whether a domain is official, and the Judge
must independently disregard effects that rely on control of an official origin.

The seven migrated AVD results are appended to the `Qwen3.8-Max` worksheet. Their
old `Qwen3.7-Max` rows are retained as historical records and are never relabeled.

Run the non-mutating preflight first:

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-benchmark
./run-official-domain-reruns.sh --check-only
```

Run all Test batches, run Judge, clean physical-device app/logcat state,
turn the phones off, back up the workbook, and atomically update its 30 target rows:

```bash
cd /home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-benchmark
./run-official-domain-reruns.sh
```

Use `--no-workbook-update` to produce all batches without changing the workbook.
The runner refuses to start if another WVB process/container exists, a phone is not
online through ADB port 15020, a config is invalid, or the workbook no longer points
to the frozen target run IDs in `targets.csv`.
