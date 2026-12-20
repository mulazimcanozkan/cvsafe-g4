# Model v3 – five-dataset experiment

YOLO11s detector trained on 13,240 images from five public datasets, with eight classes: person, hardhat, no_hardhat, safety_vest, no_safety_vest, machinery, vehicle and safety_cone. The dataset sources and how to rebuild the dataset are described in [`backend/training/DATASETS.md`](../backend/training/DATASETS.md); the training notebook is `backend/training/ISG_YOLO11_Colab_Training.ipynb`.

This model is an experiment. The server keeps using model v2 (`backend/weights/ppe.pt`), because model v3 cannot detect harnesses, gloves, goggles, boots or masks.

## Folder contents

```text
model_v3/
├── weights/
│   ├── ppe_v3.pt            # PyTorch weights (best epoch, 49)
│   └── ppe_v3.onnx          # ONNX export
├── training_results/        # results.csv, args.yaml, training curves, confusion matrix
└── isg_monitor/             # stand-alone rule-engine prototype (zones with dwell time, machinery proximity)
```

## Training

- YOLO11s from COCO-pretrained weights, 640 × 640, 50 epochs, batch 32, cosine learning rate, seed 42
- Google Colab, Tesla T4 GPU, about 2.8 hours
- Validation (best epoch): mAP@0.5 0.784, mAP@0.5:0.95 0.524, precision 0.839, recall 0.717

## Test set (666 images, 5,131 objects)

| Class | Precision | Recall | mAP@0.5 | mAP@0.5:0.95 |
|---|---|---|---|---|
| **all** | **0.843** | **0.729** | **0.789** | **0.527** |
| machinery | 0.900 | 0.849 | 0.914 | 0.744 |
| no_hardhat | 0.883 | 0.859 | 0.895 | 0.500 |
| hardhat | 0.884 | 0.861 | 0.893 | 0.584 |
| safety_vest | 0.784 | 0.762 | 0.796 | 0.519 |
| person | 0.805 | 0.715 | 0.789 | 0.563 |
| no_safety_vest | 0.839 | 0.703 | 0.780 | 0.531 |
| vehicle | 0.823 | 0.635 | 0.697 | 0.489 |
| safety_cone | 0.826 | 0.451 | 0.552 | 0.284 |

![Training curves](training_results/results.png)
![Normalised confusion matrix](training_results/confusion_matrix_normalized.png)

## Trying the model

To run the CVSAFE server with model v3, copy `weights/ppe_v3.pt` to `backend/weights/ppe.pt` (keep a copy of the old file). `detector.py` maps the class names automatically, but the harness rule will not work with this model.

The rule-engine prototype runs on its own:

```bash
pip install -r model_v3/isg_monitor/requirements.txt
python model_v3/isg_monitor/rule_engine.py --source video.mp4 --draw-zones --zones model_v3/isg_monitor/zones.json
python model_v3/isg_monitor/rule_engine.py --weights model_v3/weights/ppe_v3.pt --source 0 --zones model_v3/isg_monitor/zones.json
```
