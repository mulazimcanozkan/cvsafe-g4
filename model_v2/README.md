# Model v2 – deployed PPE model (15 classes)

This is the model the CVSAFE server uses: `backend/weights/ppe.pt`. It detects hard hats, safety vests, harnesses, gloves, goggles, boots and masks (each as worn / missing) and construction machinery.

The notebook `CVSAFE_PPE_Training_v2.ipynb` in this folder downloads the data, merges it and trains the model in Google Colab. It asks for a Roboflow API key when the download cell runs; do not write the key into the notebook.

## Data

Three Roboflow datasets, merged into one with the 15 CVSAFE classes:

| Dataset (Roboflow workspace / project, version) | Used for |
|---|---|
| fahim-shahriar-2frao / construction-site-safety-v5wfl, v2 (CC BY 4.0) | hard hat, vest, gloves, goggles, boots, mask |
| myproj-1feo9 / harness-guni2, v2 | harness |
| project-dvd12 / construction-equipment-b9fth, v9 | machinery (dump truck, excavator) |

- Classes: Hardhat, NO-Hardhat, Safety Vest, NO-Safety Vest, harness, NO-harness, machinery, Gloves, NO-Gloves, Goggles, NO-Goggles, Boots, NO-Boots, Mask, NO-Mask
- Images: 12,101 train, 2,099 validation, 759 test
- Person and car labels from the harness dataset are dropped.
- The harness and machinery images had most hard hats and vests unlabelled. Model v1 filled these in with its own predictions (confidence ≥ 0.5): 1,885 boxes were added this way.

Training boxes per class:

| Class | Boxes | Class | Boxes |
|---|---|---|---|
| Hardhat | 6,840 | NO-Hardhat | 2,949 |
| Safety Vest | 5,114 | NO-Safety Vest | 3,221 |
| harness | 800 | machinery | 3,888 |
| Gloves | 909 | NO-Gloves | 1,437 |
| Goggles | 1,525 | NO-Goggles | 1,436 |
| Boots | 735 | NO-Boots | 531 |
| Mask | 1,545 | NO-Mask | 2,831 |

There are no NO-harness examples in the data, so the server decides "no harness" from the work-at-height zone rule, not from this class.

## Training

- YOLO11s, starting from model v1 (7 classes). The detection head was extended to 15 classes; the 7 shared classes keep their v1 weights.
- 640 × 640, batch 16, AdamW (chosen automatically, lr 0.000526), patience 15, extra augmentation: hsv_v 0.5, rotation ±5°, mixup 0.1
- Google Colab, Tesla T4. The Colab session dropped once and training was resumed from `last.pt` at epoch 18; it then stopped during epoch 48 of 50. The best weights are from epoch 47.

## Validation results (2,099 images, 6,012 objects)

From the training log:

| Epoch | Precision | Recall | mAP@0.5 | mAP@0.5:0.95 |
|---|---|---|---|---|
| 18 | 0.822 | 0.794 | 0.834 | 0.495 |
| 25 | 0.862 | 0.815 | 0.859 | 0.526 |
| 30 | 0.856 | 0.812 | 0.860 | 0.532 |
| 35 | 0.865 | 0.822 | 0.868 | 0.540 |
| 40 | 0.874 | 0.820 | 0.868 | 0.541 |
| 45 | 0.887 | 0.826 | 0.876 | 0.552 |
| **47 (best)** | **0.894** | **0.821** | **0.877** | **0.556** |

The project target (NFR-01) is mAP@0.5 ≥ 0.85, so model v2 meets it. Per-class results and a test-set evaluation have not been run yet; section 8 of the notebook does this.

`backend/weights/ppe.pt` is the epoch-47 weights with the optimizer state removed (19 MB instead of 90 MB); the predictions are the same.
