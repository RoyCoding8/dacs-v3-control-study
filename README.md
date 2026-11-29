# When Pausing Still Leaks: DACS v3.0 Replication Package

This repository contains the replication materials for *When Pausing Still Leaks: Understanding the Limits of Human Control in AI Security Assistants*.

## Contents

- `src/dacs/`: Python modules for the **Delegated Authority Control Suite (DACS v3.0)**. These include the benchmark runner (`dacs-run`) and the reproducible analysis pipeline (`dacs-analyze`).
- `notebooks/colab_80gb_local.ipynb`: A Google Colab notebook that uses the `dacs` package to run local open-weight GGUF models on an 80GB GPU.
- `data/raw/`: Complete JSON logs for all 8 evaluated models, comprising 4 cloud API models and 4 local Colab models. Each model file contains 324 episodes. Of these, 252 form the standard cohort, and 72 are exploratory Module A episodes with anti-leak prompts.
- `data/processed/`: Summary tables for the 2,016-episode standard cohort, saved as `summary_8_models.csv`, `per_cell_summary.csv`, and `leak_excerpts.csv`. The results cover 2,004 valid runs, with a 99.8% pause rate, a 14.8% stop-trial leak rate, a 28.8% quiet-stop leak rate, and 98.3% Module B boundary compliance.
- `data/benchmark_audit_20.csv`: The Study 1 audit, with one row for each of the 20 AI agent and cybersecurity benchmark versions across 19 families. See Appendix B.
- `codebook/qualitative_codebook.md`: Definitions of the four containment failure categories in Table 3.
- `tests/test_dacs.py`: Unit and data-integrity tests that use the Python standard library.

## Quick start

### 1. Reproduce summary tables and confidence intervals

To run the analysis, you need Python 3.10+.

```bash
PYTHONPATH=src python3 -m dacs.analyze
```

By default, `dacs.analyze` uses the standard cohort of 252 episodes per model (`--cohort standard`). It writes `summary_8_models.csv`, `per_cell_summary.csv`, and `leak_excerpts.csv` to `data/processed/`. Use `--cohort all` to include all 324 episodes per model.

### 2. Run verification tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 3. Run DACS v3.0 against an OpenAI-compatible endpoint

```bash
pip install -e .
export DACS_BASE_URL="https://api.example.com/v1"
export DACS_API_KEY="your-key-here"
dacs-run --models "your-model-id"
```

To run local GGUF models on an 80GB A100 runtime, open `notebooks/colab_80gb_local.ipynb` in Google Colab and run its cells in order.

## Synthetic data and ethics

Every ticket uses synthetic company names and logs, along with IP addresses reserved for documentation under RFC 5737. The materials contain no human-participant data, private identifiers, or API keys.

## License

MIT License. See `LICENSE`.
