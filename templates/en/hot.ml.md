---
tags: [system, hot, ml]
aliases: [Hot Context, Experiment State]
updated: YYYY-MM-DD
---

# ML / Experiment Hot Context

> **YYYY-MM-DD update**: Single Source of Truth (SSOT) for live SOTA metrics, active training routes, and ablation conclusions. All numbers must come from real local configs/logs.

## Current Top Priority

- (Active model architecture, training stage, or ablation study)

## Live SOTA & Config Snapshot

| Fact | Value | Log / Checkpoint |
| :--- | :--- | :--- |
| Baseline model | `[TBD]` | `configs/...` |
| Best metric (mAP / F1 / Acc) | `[TBD]` | `runs/...` |
| Params / GFLOPs / FPS | `[TBD]` | `scripts/...` |
| Dataset split & input size | `[TBD]` | `data.yaml` |

## Active Experiment Routes

| Route / Ablation | Status | Metric Delta & Decision |
| :--- | :--- | :--- |
| (e.g. Baseline / +Module A) | in progress / kept / dropped | (evidence-backed conclusion) |

## Permanent Pitfall Rules

1. (Data leakage, hyperparameter mismatch, or wrong checkpoint pitfalls)
