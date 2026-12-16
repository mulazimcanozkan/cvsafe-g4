"""Regression checks for worker warnings covering faces or other warnings."""
import cv2
import numpy as np
import pytest

from app import detector


def _overlap(a, b):
    return (min(a[2], b[2]) > max(a[0], b[0])
            and min(a[3], b[3]) > max(a[1], b[1]))


@pytest.mark.parametrize("boxes", [
    [(230, 200, 330, 430)],
    [(230, 0, 330, 300)],
    [(540, 30, 639, 430)],
    [(150, 210, 250, 330), (280, 170, 400, 450)],
])
def test_warning_rows_avoid_workers_and_each_other(monkeypatch, boxes):
    persons = [detector.Person(
        idx=i, box=box, conf=0.9, kps=None,
        ppe={"hardhat": {"state": False, "conf": 0.68},
             "vest": {"state": False, "conf": 0.8}},
        violations=["no_hardhat", "no_vest"],
    ) for i, box in enumerate(boxes)]
    rows = []
    original_label = detector._label

    def capture(img, text, org, color, fs, th, below=False):
        bottom = original_label(img, text, org, color, fs, th, below)
        (width, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, fs, th)
        rows.append((org[0], org[1], org[0] + width + 6, bottom))
        return bottom

    monkeypatch.setattr(detector, "_label", capture)
    image = np.full((480, 640, 3), 120, dtype=np.uint8)
    result = detector.FrameResult(persons, [], 640, 480, 0, "baseline")
    annotated = detector.Detector.__new__(detector.Detector).annotate(image, result)

    assert annotated.shape == image.shape
    assert len(rows) == 3 * len(boxes)
    for i, row in enumerate(rows):
        assert 0 <= row[0] < row[2] < 640
        assert 0 <= row[1] < row[3] < 480
        assert not any(_overlap(row, box) for box in boxes)
        assert not any(_overlap(row, previous) for previous in rows[:i])
    for x1, y1, x2, y2 in boxes:
        np.testing.assert_array_equal(annotated[y1 + 5:y2 - 5, x1 + 5:x2 - 5],
                                      image[y1 + 5:y2 - 5, x1 + 5:x2 - 5])


def test_long_warning_stack_fits_small_frame():
    lines = ["[W-17] VIOLATION", "x NO HARD HAT 68%", "x NO HI-VIS VEST 80%",
             "x DANGER ZONE", "x POSSIBLE FALL", "x NEAR MACHINERY",
             "x NO HARNESS AT HEIGHT"]
    rect, fs = detector._place_labels(lines, (50, 50, 100, 180), [], 160, 200, 0.6, 1)
    assert 0 <= rect[0] < rect[2] < 160
    assert 0 <= rect[1] < rect[3] < 200
    assert fs < 0.6
