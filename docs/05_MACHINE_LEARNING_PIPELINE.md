# 05 — Machine Learning Pipeline

Scope: how the platform trains, evaluates and visualises Dinomaly anomaly-detection models, from dataset layout to stored results, and which model code is used, unused or broken.

Last verified: 2026-11-08 · commit 3c53ae3 + uncommitted changes · images v3

Status labels follow the [status labels](README.md#status-labels). Evidence IDs refer to the
[Phase 1 evidence register](../reverse_engineering/phase1/EVIDENCE_REGISTER.md); the full trace with every line
reference is in [ML_PIPELINE_ANALYSIS.md](../reverse_engineering/phase1/ML_PIPELINE_ANALYSIS.md). Where the jobs run
(runner, workers, GPU guard) is described in [04 — System architecture](04_SYSTEM_ARCHITECTURE.md).

---

## 1. Summary

| Question | Answer |
|---|---|
| Method | **Dinomaly**: unsupervised, reconstruction-based anomaly detection. A frozen pretrained Vision Transformer (encoder) produces features; a small network (bottleneck + decoder) learns to reproduce them from **good images only**. Where the reproduction fails, the image is anomalous. |
| Framework | PyTorch 2.9.0 (CUDA 12.8) and torchvision 0.24, fp32 (no mixed precision) |
| Backbones used in production | **DINOv2 with registers**, ViT-base and ViT-small — VERIFIED (evidence PRD-13) |
| Where it runs | a worker subprocess in the `runner` container, on the single V100 16 GB GPU, device `cuda` (no CPU fallback) |
| Training data | only `train/good` images; no labels, no masks needed |
| Output of training | one checkpoint `.pth` + a JSON sidecar per run |
| "Inference" | **batch evaluation** or **visualisation** over a dataset's `test/` split, run as a job. There is **no online / single-image inference API** — VERIFIED (absence). |
| Optional post-processing | YOLO zone detection + green-board masking at evaluation time (ultralytics) |

Diagram source: [diagrams/ml_pipeline.mmd](diagrams/ml_pipeline.mmd)

```mermaid
%% Dinomaly ML pipeline: job flow (top) and model / evaluation flow (bottom)
flowchart TB
  subgraph job["1. Job flow (backend -> runner)"]
    direction LR
    form["UI form<br/>Train / Evaluate / Visualize"] --> val["Backend validation<br/>validate_run, GPU fit check,<br/>dataset readiness"]
    val --> row[("Job row<br/>training_jobs /<br/>evaluation_jobs")]
    row --> claim["Runner claims job,<br/>spawns worker subprocess"]
    claim --> exec["training/execution<br/>train.py / evaluate.py"]
  end

  subgraph model["2. Model flow (dinomaly_core, in the worker on the GPU)"]
    direction LR
    img["Dataset images<br/>train/good, test/*,<br/>ground_truth/*"] --> pre["Resize 448, crop 392<br/>ImageNet normalise<br/>optional colour mode"]
    pre --> enc["Frozen encoder<br/>DINOv2-reg ViT<br/>(prod: base, small)"]
    enc --> bott["Noisy bottleneck<br/>MLP + dropout 0.4"]
    bott --> dec["Decoder<br/>8 linear-attention<br/>ViT blocks"]
    dec --> cmp["1 - cosine per<br/>layer group<br/>= anomaly map"]
    enc -- "target layers" --> cmp
    cmp --> trainout["Training<br/>hard-mining cosine loss,<br/>StableAdamW<br/>-> .pth + sidecar .json"]
    cmp --> evalpath["Evaluation<br/>resize 256, Gaussian σ 4,<br/>score = mean of top 1 %"]
    evalpath --> gate["Optional post-processing<br/>YOLO zones + green mask"]
    evalpath --> metrics["Metrics<br/>AUROC, AP, F1, AUPRO,<br/>best-F1 threshold"]
    gate --> metrics
    evalpath --> viz["Visualisation<br/>threshold per category,<br/>heatmap / red box,<br/>confusion matrix"]
  end

  job --> model
```

---

## 2. Code map

| Layer | Path | Role | Status |
|---|---|---|---|
| Job entry (runner) | [training/runner.py](../training/runner.py) | claims jobs, spawns workers | VERIFIED |
| Workers | [training/workers/train_worker.py](../training/workers/train_worker.py), [evaluation_worker.py](../training/workers/evaluation_worker.py) | read the job row, call the execution layer, record the result | VERIFIED |
| Execution layer | [training/execution/train.py](../training/execution/train.py), [evaluate.py](../training/execution/evaluate.py) | validation, experiment/evaluation folders, publishing checkpoints | VERIFIED |
| Model + training + evaluation | [dinomaly_core/runner.py](../dinomaly_core/runner.py) | `build_model`, `train_model`, `evaluate_model` | VERIFIED |
| Visualisation | [dinomaly_core/visualization.py](../dinomaly_core/visualization.py) | `render_visualization` | CODE VERIFIED (in the runner since 2026-11-08) |
| Model classes | [dinomaly_core/models/uad.py](../dinomaly_core/models/uad.py), [vision_transformer.py](../dinomaly_core/models/vision_transformer.py), [vit_encoder.py](../dinomaly_core/models/vit_encoder.py) | Dinomaly model, decoder blocks, backbone loader | VERIFIED |
| Metrics, loss, scheduler | [dinomaly_core/utils.py](../dinomaly_core/utils.py) | loss, anomaly maps, metrics, AUPRO | VERIFIED |
| Data | [dinomaly_core/dataset.py](../dinomaly_core/dataset.py), [dataset_ops/layout.py](../dataset_ops/layout.py) | transforms, test dataset, dataset readiness | VERIFIED |
| Post-processing | [dataset_ops/postprocess.py](../dataset_ops/postprocess.py), [dataset_ops/yolo_zones.py](../dataset_ops/yolo_zones.py) | gating maps by YOLO zones and green mask | CODE VERIFIED |
| Backbone code | [dinomaly_core/dinov2/](../dinomaly_core/dinov2), [dinomaly_core/dinov3/](../dinomaly_core/dinov3) | vendored Meta implementations | DINOv2 VERIFIED; DINOv3 see §4 |

---

## 3. Data

### 3.1 Dataset layout (MVTec style)

```text
<dataset>/
├── train/good/*                 training images (good only)
├── test/good/*                  good test images (label 0)
├── test/<defect>/*              any other folder = anomalous (label 1)
└── ground_truth/<defect>/<stem>.png|.bmp   optional pixel masks, matched by file stem
```

* A dataset is "ready" for training when `train/good` contains images ([layout.py](../dataset_ops/layout.py));
  uploads with `good/` and `bad/` folders are first **split** into this layout by the platform (see
  [03 — Features](03_FEATURES_AND_WORKFLOWS.md)).
* **Multi-category datasets**: a folder with a `.dinomaly-categories.json` marker listing ready sub-datasets. Training
  concatenates every category's `train` set into **one model** ([runner.py:355](../dinomaly_core/runner.py#L355));
  evaluation runs per category into `categories/<name>/` and reports the mean over categories
  ([runner.py:723](../dinomaly_core/runner.py#L723), [:744-747](../dinomaly_core/runner.py#L744-L747)).
* Masks are optional. Pixel-level metrics are computed only if **every** anomalous test image has a mask; otherwise the
  evaluation is image-level only.

### 3.2 Preprocessing — CODE VERIFIED

[get_data_transforms](../dinomaly_core/dataset.py#L24-L37), identical for training and testing:

1. `Resize((448, 448))` — square, aspect ratio **not** kept.
2. `ToTensor` → `CenterCrop(392)`.
3. `Normalize` with ImageNet mean `[0.485, 0.456, 0.406]` and std `[0.229, 0.224, 0.225]`.

448/392 are the YAML defaults; both must be multiples of the patch size (14 for DINOv2, 16 for DINOv3). There is **no
data augmentation**. Evaluation and visualisation re-use the image/crop size stored in the checkpoint.

### 3.3 Colour modes

| Mechanism | Values | Notes |
|---|---|---|
| On-the-fly `input_mode` (training option) | `rgb`, `lab_a`, `hs`, `hsv`, `auto` | **`auto` always means RGB** ([runner.py:343-352](../dinomaly_core/runner.py#L343-L352)), contrary to the YAML comment "auto picks the mode recorded for the dataset". The resolved mode is stored in the checkpoint and re-used at evaluation. |
| Offline converted copy (dataset operation) | `hsv`, `hs`, `lab_a`, `hue` | writes a converted dataset; post-processing refuses converted datasets ([evaluation_service.py:109](../backend/app/services/evaluation_service.py#L109)) |

All production trainings used RGB (evidence PRD-13).

---

## 4. Model

### 4.1 Architecture — VERIFIED (built by every production training)

Built by [build_model](../dinomaly_core/runner.py#L418) and [`Dinomaly`](../dinomaly_core/models/uad.py):

| Part | Details |
|---|---|
| Encoder | pretrained ViT from [vit_encoder.load](../dinomaly_core/models/vit_encoder.py#L19); frozen (run under `no_grad`, not in the optimizer). Taps 8 blocks: small/base `[2..9]`, large `[4, 6, …, 18]` |
| Bottleneck ("noisy") | mean of the 8 tapped layers → `Linear(D,256)+Dropout` → `Linear(256,4D)+GELU+Dropout+Linear(4D,D)+Dropout`; dropout 0.4 acts as noise |
| Decoder | 8 ViT blocks with **linear attention** (`LinearAttention2`), MLP ratio 4 |
| Layer grouping (`lc`) | encoder and decoder layers compared in groups; default `lc=2` = `[[0-3],[4-7]]` ([runner.py:406-415](../dinomaly_core/runner.py#L406-L415)) |
| Recentering | encoder patch tokens minus the CLS token, then layer norm |
| Anomaly signal | 1 − cosine similarity between encoder and decoder features, per group |

Embedding size / heads: small 384/6, base 768/12, large 1024/16.

### 4.2 Backbones: production vs. available vs. broken

| Backbone name | Weight file in `/weights` | Status | Evidence |
|---|---|---|---|
| `dinov2reg_vit_base_14` | present | **VERIFIED** — used by 9 production checkpoints (most at 560/560) | PRD-13 |
| `dinov2reg_vit_small_14` | present | **VERIFIED** — 1 production checkpoint (448/392) | PRD-13 |
| `dinov2reg_vit_large_14` | present | CODE VERIFIED, never trained in production | PRD-13 |
| `dinov3_vit_base_16` | present (symlink) | **VERIFIED loadable** (builds and runs a forward pass in an isolated test); **never trained** in production | ML-11 |
| `dinov3_vit_small_16` | none of its own — code points it at the **base** file ([vit_encoder.py:37-41](../dinomaly_core/models/vit_encoder.py#L37-L41)) | **BROKEN (VERIFIED)**: `RuntimeError … size mismatch for cls_token [1,1,768] vs [1,1,384]`. Validation does not block it, so a job would be accepted and fail in the worker. The UI note "loads the base weights" ([TrainPage.tsx:305-306](../frontend/src/pages/TrainPage.tsx#L305-L306)) is wrong. | ML-11 |
| `dinov3_vit_large_16` | missing (`dinov3_vitl16_pretrain_lvd1689m-8aa4cbdd.pth`) | **BROKEN (VERIFIED)**: refused at submission by `validate_run` ([train.py:134](../training/execution/train.py#L134)); a direct load fails with "No such file" | ML-11 |

Loader details:

* **DINOv2**: file `dinov2_vit{s,b,l}14_reg4_pretrain.pth`, loaded with `strict=False`. If the file is missing the loader
  tries to download it from Meta's server, which fails on the read-only mount ([vit_encoder.py](../dinomaly_core/models/vit_encoder.py)).
* **DINOv3**: the vendored package is imported under the top-level name `dinov3` by inserting `dinomaly_core/` into
  `sys.path`; weights are loaded through `torch.hub`, which first **copies the file into `$HOME/.cache/torch/hub`**.
  In the runner `$HOME` is `/tmp/home` on a 512 MB in-memory tmpfs, so a DINOv3-base job would use 327 MB of it
  (evidence ML-11). Not tested with a real training run — NEEDS VERIFICATION before relying on DINOv3.

### 4.3 Training recipe — CODE VERIFIED

[train_model](../dinomaly_core/runner.py#L487):

| Item | Value |
|---|---|
| Iterations | `total_iters` (YAML default 40 000); batch from the form (V100: ViT-base 560 px fits batch ≤ 8) |
| Optimizer | **StableAdamW** ([optimizers/StableAdamW.py](../dinomaly_core/optimizers/StableAdamW.py)), lr 2e-3 (2e-4 for the first bottleneck layer), betas 0.9/0.999, weight decay 1e-4 ([runner.py:528](../dinomaly_core/runner.py#L528)) |
| LR schedule | 100 warm-up iterations, then **constant** — `final_ratio=1.0` makes the cosine decay a no-op ([runner.py:540](../dinomaly_core/runner.py#L540)) |
| Loss | `global_cosine_hm_percent`: global cosine loss where gradients of the easiest points are scaled by 0.1; the hard share ramps to `loose_ratio` 0.9 over 1 000 iterations ([runner.py:562-563](../dinomaly_core/runner.py#L562-L563), [utils.py:45](../dinomaly_core/utils.py#L45)) |
| Gradient clipping | max norm 0.1 ([runner.py:566](../dinomaly_core/runner.py#L566)) |
| Seed / determinism | YAML seed 1, `cudnn.deterministic=True` ([runner.py:476](../dinomaly_core/runner.py#L476)) |
| Validation during training | none (no early stopping) |
| Progress | `progress.json` every 10 iterations, a log line every 100 ([runner.py:571](../dinomaly_core/runner.py#L571)); the UI reads both |

### 4.4 Checkpoints — VERIFIED

* Path: `<project>/checkpoints/<name>.pth` with a unique `_vN` suffix; never overwritten.
* Content: `model_state_dict` (including the frozen encoder), `optimizer_state_dict`, and `metadata` (training config,
  resolved input mode, dataset summary, final loss, git info) ([runner.py:579-603](../dinomaly_core/runner.py#L579-L603)).
  Written to a temporary file then renamed atomically.
* Sidecar `<name>.json` next to it, rewritten with project provenance by
  [publish_finished_checkpoint](../training/execution/train.py#L185).
* Experiment folder: `<project>/experiments/<dataset>_vN/{config.json, progress.json, train.log}`.
* The API reads checkpoint metadata with a restricted unpickler that skips tensors; workers load checkpoints with
  `torch.load(weights_only=False)` (full pickle trust — see [10](10_SECURITY_AND_TECHNICAL_DEBT.md)).

---

## 5. Evaluation (the platform's "inference") — VERIFIED (18 finished evaluations)

[evaluate_model](../dinomaly_core/runner.py#L787), run by `evaluation_worker` with fixed overrides
`device=cuda, workers=2, batch_size=16, input_mode=auto` ([evaluate.py:12](../training/execution/evaluate.py#L12)).
Image size, crop, backbone, dropout and `lc` come from the checkpoint.

### 5.1 From image to score

1. Model forward → `cal_anomaly_maps`: per group `1 − cos(encoder, decoder)`, upsampled to the crop size, averaged
   ([utils.py:68](../dinomaly_core/utils.py#L68)).
2. Resize to 256 × 256 and Gaussian blur (kernel 5, σ 4) ([utils.py:84](../dinomaly_core/utils.py#L84)).
3. **Image score = mean of the top 1 % pixels** of that map ([utils.py:95](../dinomaly_core/utils.py#L95), [runner.py:871](../dinomaly_core/runner.py#L871)).

### 5.2 Metrics and thresholds

| Test set has | Metrics |
|---|---|
| good + anomalous images, all with masks | `Sample_AUROC`, `Sample_AP`, `Sample_F1` (best F1), `Pixel_AUROC`, `Pixel_AP`, `Pixel_F1`, `Pixel_AUPRO` (FPR < 0.3), `Optimal_Threshold_F1` |
| good + anomalous, masks missing | `Sample_AUROC`, `Sample_AP`, `Optimal_Threshold_F1` (image level only) |
| one class only | baseline statistics: mean, std, max, `Threshold_3sigma`, `Threshold_5sigma` |

`Optimal_Threshold_F1` is the score threshold that maximises F1 on the test set ([utils.py:134](../dinomaly_core/utils.py#L134),
[runner.py:877](../dinomaly_core/runner.py#L877)). It is **reported, not applied**: evaluations do not classify images
with it; visualisations choose their own thresholds (§7).

### 5.3 Outputs

`<project>/checkpoints/evaluations/<checkpoint>/evaluation_vN/`: `config.json`, `test.log`, `metrics.json`,
`metrics.csv`, `individual_scores.csv` (image, label, score); gated runs add `gated_scores.csv`; multi-category runs add
`metrics_by_category.csv` and `categories/<name>/`. Metrics are also copied to `evaluation_jobs.metrics` (JSONB) so the
UI can list them ([evaluation_worker.py:59](../training/workers/evaluation_worker.py#L59)).

---

## 6. Post-processing: YOLO zones and green mask — CODE VERIFIED

Optional, per evaluation, chosen on the Checkpoints page. Implemented in
[_evaluate_gated](../dinomaly_core/runner.py#L657) and [dataset_ops/postprocess.py](../dataset_ops/postprocess.py);
ported from the original stand-alone YOLO-gated inference script (since removed from the repository).

1. **Zones (optional)**: an ultralytics YOLO model (`<project>/yolo_models/*.pt`) runs on the full original image
   (`imgsz` 640, confidence default 0.40, allowed 0.01–0.99). The best box per kept class becomes the region of interest;
   by default every class except DataMatrix codes is kept ([yolo_zones.py:19-29](../dataset_ops/yolo_zones.py#L19-L29)).
   The anomaly map outside the kept boxes is set to zero; with no box, the full map is kept.
2. **Green mask (optional)**: HSV range (35,25,25)–(100,255,255) with morphological opening and closing (radius 0–15,
   1–5 iterations) marks the green board; those pixels are zeroed ([postprocess.py:27-31](../dataset_ops/postprocess.py#L27-L31)).
3. Score = mean of the top 1 % of the **non-zero** pixels ([postprocess.py:182](../dataset_ops/postprocess.py#L182)).

Constraints: the checkpoint must use RGB and the dataset must not be a converted copy; the YOLO file must exist
([runner.py:829-834](../dinomaly_core/runner.py#L829-L834)). Post-processing is not available for visualisations.

Comparability warning: gated and ungated metrics are computed differently (blur at crop resolution instead of 256,
a different AUPRO function `aupro_to_fpr`, mask binarised at 0.5 instead of "any non-zero"). Do not compare the two
numbers directly. ultralytics is used **in production** for this feature; the repository README saying it is unused is
outdated (evidence ML-06, DEP-02; [11](11_DEPENDENCIES_AND_TECH_STACK.md)). Whether ultralytics makes outbound network
calls when loading a model is NEEDS VERIFICATION.

---

## 7. Visualisation — CODE VERIFIED (3 production runs, all before 2026-11-08)

`POST /api/visualize` creates an evaluation row with `kind='visualization'`; the worker calls
[render_visualization](../dinomaly_core/visualization.py#L189) via [evaluate.py:42-47](../training/execution/evaluate.py#L42-L47).

1. **Score every test image** with the evaluation recipe (§5.1).
2. **Choose the threshold per category**: a per-category value given by the user, else a global value given by the
   user, else the best-F1 threshold of that category's images, or mean + 3σ when the category has only one class
   ([visualization.py:156-181](../dinomaly_core/visualization.py#L156-L181)). Decision: `score >= threshold`
   ([visualization.py:240](../dinomaly_core/visualization.py#L240)).
3. **Render** all images, or a reproducible random sample of `limit` images: the map is normalised per image and placed
   back into the original photo geometry; **heatmap** mode overlays a JET colour map, **boxes** mode draws one red box
   around the hottest region of images judged anomalous (hot levels 235→130, min area 0.1 %)
   ([visualization.py:55-60](../dinomaly_core/visualization.py#L55-L60)).
4. **Write** `visualization_vN/panels/*.jpg` (original | result, JPEG q90), `records.json` and `visualization.json`
   with counts, the thresholds used and a **confusion matrix overall and per category**.

History: until 2026-11-08 the runner ran an older image whose renderer did not produce the confusion matrix or
per-category thresholds, so the three existing visualisation results lack them (evidence PRD-04). Since the runner was
recreated on `v1` (and now `v2`) the code is present (evidence PRD-14); no visualisation has run since, so this is CODE VERIFIED, not
yet VERIFIED by a production result.

The older CLI renderer `runner.visualize_model` (strict `>` threshold, banner text) is reachable only from
`training.cli.visualize` — LEGACY, see §10.

---

## 8. GPU and CPU handling

| Topic | Behaviour | Code |
|---|---|---|
| Device | `cuda` for every queued job; no CPU fallback in workers | [train.py](../training/execution/train.py), [evaluate.py:12](../training/execution/evaluate.py#L12) |
| One job per process | GPU memory is freed when the worker exits; `torch.cuda.empty_cache()` only between categories | [runner.py:744-747](../dinomaly_core/runner.py#L744-L747) |
| Training memory guard | measured V100 peak table + margins; refuses with `DOES_NOT_FIT` and the largest batch that fits | [training_memory.py](../backend/app/services/training_memory.py), [gpu_service.py:227](../backend/app/services/gpu_service.py#L227) |
| Evaluation memory | measured `EVALUATION_PEAK_MIB` per backbone and crop, +20 % + 512 MiB, +256 MiB with YOLO | [gpu_service.py:56-70](../backend/app/services/gpu_service.py#L56-L70) |
| Concurrency | one training at a time; one evaluation at a time, allowed next to a training only if it fits | [04 §5](04_SYSTEM_ARCHITECTURE.md#5-background-work-queue-gpu-guard-and-job-execution) |
| Data loading | training DataLoader `num_workers` from the form (YAML 4), evaluation 2; `shm_size: 1gb` in Compose | [runner.py:510](../dinomaly_core/runner.py#L510) |

The memory tables are specific to the V100-16GB; the DINOv3-small entry is aliased to base on the (wrong) assumption
that it loads as base. On another GPU, re-measure with `backend/cli/measure_training_memory.py` ([09](09_REPRODUCTION_ON_NEW_SERVER.md)).

---

## 9. Error handling and logs

| Event | Result | Where to look |
|---|---|---|
| Invalid settings (sizes, iterations, missing DINOv3-large weights, unknown layer group) | 400 at submission | [validate_run](../training/execution/train.py#L81) |
| Settings that would not fit in GPU memory | 400 `DOES_NOT_FIT` at submission | [queue_service.py:292-297](../backend/app/services/queue_service.py#L292-L297) |
| Exception in training (incl. CUDA OOM, DINOv3-small) | job `failed`, error stored, **traceback** in `train.log` | [train_worker.py:45-55](../training/workers/train_worker.py#L45-L55) |
| Exception in evaluation / visualisation | job `failed`, error message in `test.log` (no traceback) | [evaluation_worker.py:46-65](../training/workers/evaluation_worker.py#L46-L65) |
| Worker killed (host OOM, SIGKILL) | runner marks `failed` with an OOM hint | [training/runner.py:146](../training/runner.py#L146) |
| User stop | process group killed after 3 s grace (no in-loop stop check) | [training/runner.py:164](../training/runner.py#L164) |

Logs: training → `<project>/experiments/<run>/train.log`; evaluation/visualisation → `<output folder>/test.log`.
Both are viewable and downloadable in the UI (`/api/projects/{id}/runs/{job}/log`, `/evaluations/{id}/log`).

---

## 10. Not part of the production pipeline

| Component | Location | Status | Note |
|---|---|---|---|
| Upstream Dinomaly research scripts (MVTec, VisA, Real-IAD, few-shot, multiview, 3D) | [scripts/](../scripts) | LEGACY (evidence ML-09) | not in the Docker image; imported by nothing; `scripts/dataset.py` is an older copy of `dinomaly_core/dataset.py` |
| GPU memory measurement | [backend/cli/measure_training_memory.py](../backend/cli/measure_training_memory.py) | MAINTENANCE | in the image (with `backend/`) but run by hand: regenerates the memory tables |
| Terminal CLIs (`training.cli.train`, `train_lc3`, `evaluate`, `visualize`, `prepare_dataset`) | [training/cli/](../training/cli) | DEVELOPMENT ONLY | in the image but never called in production; bypass the queue and GPU guard |
| Older renderer `runner.visualize_model` | [runner.py:976](../dinomaly_core/runner.py#L976) | LEGACY | CLI only |
| 8 other optimizers (AdaBelief, RAdam, AdamW, …) | `dinomaly_core/optimizers/` | DEAD CODE | imported at start-up, never instantiated; **kept** (upstream code, not modified). Only `StableAdamW` is used |
| `dinomaly_core/adeval` | [dinomaly_core/adeval/](../dinomaly_core/adeval) | DEAD CODE in production | imported by `utils.py` at module load, used only by a research script. **Must stay**: removing it breaks `import dinomaly_core.utils` |
| `DinomalyRGBD`, extra datasets and model blocks | [uad.py](../dinomaly_core/models/uad.py), [dataset.py](../dinomaly_core/dataset.py) | DEAD CODE in production | research scripts only |
| DINOv3 checkpointer / FSDP / ConvNeXt code | [dinomaly_core/dinov3/](../dinomaly_core/dinov3) | DEAD CODE | never reached |

Full list with evidence: [13 — Dead code and unused components](13_DEAD_CODE_AND_UNUSED_COMPONENTS.md).

---

## 11. Known pipeline defects (source-verified)

| # | Defect | Impact | Evidence |
|---|---|---|---|
| 1 | DINOv3-small loads the ViT-base weight file | any such training fails at model construction | ML-11, [vit_encoder.py:37-41](../dinomaly_core/models/vit_encoder.py#L37-L41) |
| 2 | `input_mode: auto` always means RGB | misleading option and YAML comment | ML-03, [runner.py:343-352](../dinomaly_core/runner.py#L343-L352) |
| 3 | Test images with extensions `.PNG`, `.JPEG`, `.tif`, `.tiff`, `.webp` are counted by the UI but **silently skipped** by evaluation and visualisation (glob accepts only `png, jpg, jpeg, JPG, bmp`) | metrics on fewer images than shown | ML-05, [dataset.py:85-89](../dinomaly_core/dataset.py#L85-L89) |
| 4 | LR schedule constant after warm-up (`final_ratio=1.0`) | cosine decay intended upstream is disabled | ML-04, [runner.py:540](../dinomaly_core/runner.py#L540) |
| 5 | Ungated evaluation runs inference over the test set twice (metrics, then scores for the CSV) | evaluation time ×2 | [runner.py:844-872](../dinomaly_core/runner.py#L844-L872) |
| 6 | Gated and ungated metrics use different map resolution, AUPRO function and mask binarisation | numbers not comparable | §6 |
| 7 | No in-loop stop; stops kill the process | partial outputs possible on stop | [training/runner.py:164](../training/runner.py#L164) |

Recommendations and priorities are in [10 — Security and technical debt](10_SECURITY_AND_TECHNICAL_DEBT.md).
