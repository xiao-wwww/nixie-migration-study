# Nixie Migration Study

[简体中文](README.zh-CN.md)

This repository collects Nixie GPU memory migration and scheduling experiments from October and November 2026. It includes source snapshots, experiment and audit scripts, configuration records, results, reports, and archived workspaces.

## Repository layout

| Month | Archive manifest |
| --- | --- |
| [October 2026](2026-10/) | [manifest.csv](2026-10/archives/manifest.csv) |
| [November 2026](2026-11/) | [manifest.csv](2026-11/archives/manifest.csv) |

Each month uses the following directory names for its materials.

| Directory | Contents |
| --- | --- |
| `source/` | Runtime source snapshots, patches, and native test code. |
| `scripts/` | Experiment launchers, analysis scripts, and independent checks. |
| `configurations/` | Experiment designs, manifests, build settings, and environment records. |
| `results/` | Selected result tables, summaries, and audit outputs for review. |
| `reports/` | Study notes, checkpoint reports, and figures. |
| `archives/sealed/` | Original ZIP packages and their available verification records. |
| `archives/snapshots/` | Per-study workspace snapshots with the original directory layout, including raw run records. |

The browsing directories use the original study names and file paths below each category. Extract a workspace snapshot to use the original relative links in study notes or to follow a study's replay instructions.

## Study index

### October 2026

| Study | Contents |
| --- | --- |
| `nixie-concurrent-20261023` | Dual-process experiment harness and early concurrent-run records. |
| `nixie-research-20261023` | Initial execution package, migration diagnostics, and baseline records. |
| `nixie-hybrid-20261023` | Controlled hybrid scheduling pilot, group admission, and migration traces. |
| `nixie-auto-residency-20261023` | Automatic residency budgets and cost-aware scheduling experiments. |
| `nixie-gap-study-20261023` | Research-gap assessment, workload support, and WSL checkpoint 2 evidence. |
| `nixie-cublas-20261024` | cuBLAS coverage and application state migration and restore checks. |
| `nixie-wsl-completion-20261024` | WSL runtime fixes, capacity tests, and device-execution evidence. |
| `nixie-checkpoint-20261024` | Consolidated October evidence and [checkpoint reports](2026-10/reports/nixie-checkpoint-20261024/reports/). |

### November 2026

| Study | Contents |
| --- | --- |
| `nixie-e0-20261118` | Environment checks, E1 runs, and E2 pressure pilots. |
| `nixie-e2e4-20261118` | E2 pressure experiments, E3 provenance checks, and E4 pause-policy comparisons. |
| `nixie-e5-20261118` | E5 calibration, cohort runs, and audit records. |

## Retrieve a workspace snapshot

The ZIPs and workspace archive volumes use Git LFS. With Git LFS and 7-Zip installed, retrieve a specific workspace by study name. For example, these commands download and extract the E2–E4 snapshot.

```sh
git lfs pull --include="2026-11/archives/snapshots/nixie-e2e4-20261118.7z.*"
7z x 2026-11/archives/snapshots/nixie-e2e4-20261118.7z.001
```

Open the `.001` volume with the other volumes for that study in the same directory. E5 uses a gzip-compressed tar archive. Extract it with `tar -xzf 2026-11/archives/snapshots/nixie-e5-20261118.tar.gz` on a filesystem that supports hard links. The archive stores identical binary payloads once while retaining each original file path.

The [October manifest](2026-10/archives/manifest.csv) and [November manifest](2026-11/archives/manifest.csv) list repository-relative archive paths and their SHA-256 hashes. The snapshots preserve the on-disk experiment layout and exclude Git metadata, local environment files, and build and Python caches. Original sealed packages are kept byte-for-byte.
