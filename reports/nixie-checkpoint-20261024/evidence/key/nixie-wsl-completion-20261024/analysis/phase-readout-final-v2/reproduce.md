# Presentation reproduction receipt

Actual invocation in WSL Ubuntu-22.04, user biubiu:

```text
/home/biubiu/nixie-experiments/gap-study-20261023/apps/venv/bin/python /mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-wsl-completion-20261024/analysis/render_phase_readout.py
```

The archived renderer reads the frozen final batch index and three independent lifecycle JSON files. It does not rerun experiments, change validators, compute replacement performance eligibility, or overwrite raw artifacts. Its output directory is created exclusively; a rerun must use a new output path, preserving existing receipts. The actual source SHA-256 and every output SHA-256 appear in `presentation-receipt.json`.

The first presentation draft is preserved under `analysis/phase-readout-final/`. The final v2 changes only two legend positions to avoid covering data. It uses the same batch input SHA-256 `0c42fa743e11931e58e1bcece8598cf114e886e56bfc647e8b6ad128907b9121` and the same lifecycle data. PNG visual QA was completed for all three final figures; PDF files were emitted from the same Matplotlib figure objects.
