# Training datasets

## Five-dataset build (model v3)

The notebook `ISG_YOLO11_Colab_Training.ipynb` downloads the five public datasets below, converts their labels to YOLO format with eight shared classes and removes images that appear in more than one source. The images are not stored in this repository; run the notebook in Google Colab to rebuild the dataset. A Roboflow API key is needed for the first two sources. The notebook asks for it at run time, so do not write the key into the notebook.

| Source | Images used | Licence |
|---|---|---|
| Construction Site Safety (Roboflow Universe Projects, v27) | 2,776 | CC BY 4.0 |
| Hard Hat Workers (Roboflow, v1) | 5,321 | Public domain |
| SHWD – Safety Helmet Wearing Dataset (njvisionpower) | 3,040 of 7,581 | MIT |
| CHV – Color Helmet and Vest (Wang et al., 2021) | 1,330 | Free use, no licence stated |
| Pictor-PPE, Pictor-v3 (Nath et al., 2020) | 773 of 1,472 | No licence stated, citation requested |
| **Total after duplicate removal** | **13,240** | |

Split: 10,590 training, 1,984 validation and 666 test images (seed 42).

### Class mapping notes

- In SHWD the `person` label marks a bare head, so it is mapped to `no_hardhat`.
- The four CHV helmet colours (blue, red, white, yellow) are merged into `hardhat`.
- Pictor-v3 classes are mapped as hat → `hardhat`, vest → `safety_vest`, worker → `person`.
- Mask and no-mask boxes are dropped.

### Label counts (all splits)

| Class | Boxes |
|---|---|
| hardhat | 35,322 |
| no_hardhat | 28,989 |
| person | 17,170 |
| machinery | 5,337 |
| safety_vest | 5,084 |
| no_safety_vest | 4,153 |
| safety_cone | 3,306 |
| vehicle | 1,617 |

The counts of the last build are also in `dataset_manifest.json`.

## Deployed model (model v2)

The model used by the server (`backend/weights/ppe.pt`) has 15 classes, including harness, gloves, goggles, boots and mask. It was trained on three Roboflow datasets: Construction Site Safety v2 (Fahim Shahriar, CC BY 4.0), a harness dataset (v2) and construction-equipment (v9, merged as machinery), 12,101 training images in total. Missing hard-hat and vest labels were filled in by model v1. The training notebook, data details and results are in [`model_v2/`](../../model_v2/README.md).

Model v3 has no harness or small-PPE classes, so it does not replace model v2. Its results are in [`model_v3/`](../../model_v3/README.md).
