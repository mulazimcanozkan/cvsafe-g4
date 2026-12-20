"""
İSG (İş Sağlığı ve Güvenliği) Gerçek Zamanlı İhlal Tespit ve Kural Motoru
========================================================================
Eğitilen YOLO11 (isg_yolo11_best.pt) modeli üzerinde:
  1) Kıyafet (PPE) İhlalleri:
     - Baret eksikliği (no_hardhat / baret eşleşmeyen kişi)
     - Yelek eksikliği (no_safety_vest / yelek eşleşmeyen kişi)
  2) Kıyafetten Bağımsız İSG Kuralları (Konumsal & Davranışsal):
     - Yasak Bölge / Asansör Altı / Vinç Yük Altı İhlali (Polygon ROI + süre eşiği)
     - İş Makinesi / Şantiye Aracı Yakınlık İhlali (Güvenli mesafe kontrolü)
  3) İnteraktif Bölge Çizimi (--draw-zones) & Kanıt Kaydı (alerts/ + violations.jsonl)

Kullanım Örnekleri:
  # 1) Kamera/video karesi üzerinde fareyle 'Asansör Altı' gibi yasak bölgeleri çizip kaydet:
  python isg_monitor/rule_engine.py --source video.mp4 --draw-zones --zones isg_monitor/zones.json

  # 2) Eğitilmiş model ile gerçek zamanlı izleme (CPU veya GPU):
  python isg_monitor/rule_engine.py --weights isg_yolo11_best.pt --source 0 --zones isg_monitor/zones.json
"""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from ultralytics import YOLO


# Birleşik 8 sınıf indeksleri (Colab notebook ile birebir aynı)
CLASS_NAMES = {
    0: "person",
    1: "hardhat",
    2: "no_hardhat",
    3: "safety_vest",
    4: "no_safety_vest",
    5: "machinery",
    6: "vehicle",
    7: "safety_cone",
}


@dataclass
class DangerZone:
    name: str
    rule_type: str  # Örn: "ASANSOR_ALTI", "VINC_YUK_ALTI", "YASAK_BOLGE"
    # Normalize [0..1] koordinatlar: [[x1, y1], [x2, y2], ...] -> farklı çözünürlüklerle uyumlu
    polygon_norm: List[List[float]]
    dwell_seconds: float = 1.0  # Yanlış alarmı önlemek için bölgede kalma süresi eşiği
    color_bgr: Tuple[int, int, int] = (0, 0, 255)

    def to_pixel_poly(self, width: int, height: int) -> np.ndarray:
        pts = [[int(x * width), int(y * height)] for x, y in self.polygon_norm]
        return np.array(pts, dtype=np.int32)


@dataclass
class Detection:
    cls_id: int
    cls_name: str
    conf: float
    xyxy: Tuple[float, float, float, float]
    track_id: Optional[int] = None

    @property
    def center(self) -> Tuple[float, float]:
        x1, y1, x2, y2 = self.xyxy
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)

    @property
    def foot_point(self) -> Tuple[float, float]:
        """Kişinin bastığı zemin noktası (bbox alt-orta) — yasak bölge kontrolü için en doğru nokta."""
        x1, y1, x2, y2 = self.xyxy
        return ((x1 + x2) / 2.0, y2)

    @property
    def width(self) -> float:
        return max(1.0, self.xyxy[2] - self.xyxy[0])

    @property
    def height(self) -> float:
        return max(1.0, self.xyxy[3] - self.xyxy[1])


@dataclass
class ViolationEvent:
    timestamp: str
    rule_code: str
    message: str
    severity: str  # "HIGH" | "CRITICAL"
    track_id: Optional[int]
    bbox: Tuple[int, int, int, int]
    zone_name: Optional[str] = None


def box_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(1.0, (ax2 - ax1) * (ay2 - ay1))
    area_b = max(1.0, (bx2 - bx1) * (by2 - by1))
    return inter / (area_a + area_b - inter)


def box_inside_ratio(inner: Tuple[float, float, float, float], outer: Tuple[float, float, float, float]) -> float:
    """inner kutusunun ne kadarının outer kutusunun içinde kaldığını [0..1] döndürür."""
    ix1, iy1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix2, iy2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    inner_area = max(1.0, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return inter / inner_area


def load_zones(zones_path: Optional[Path]) -> List[DangerZone]:
    if not zones_path or not zones_path.exists():
        return []
    raw = json.loads(zones_path.read_text(encoding="utf-8"))
    zones: List[DangerZone] = []
    for item in raw.get("zones", []):
        zones.append(
            DangerZone(
                name=item["name"],
                rule_type=item.get("rule_type", "YASAK_BOLGE"),
                polygon_norm=item["polygon_norm"],
                dwell_seconds=float(item.get("dwell_seconds", 1.0)),
                color_bgr=tuple(item.get("color_bgr", [0, 0, 255])),
            )
        )
    return zones


def interactive_draw_zones(source: str, output_path: Path) -> None:
    """İlk kare üzerinde fareyle tıklayarak yasak bölgeler (ör. Asansör Altı) çizer ve JSON'a kaydeder."""
    cap = cv2.VideoCapture(int(source) if source.isdigit() else source)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise RuntimeError(f"Görüntü kaynağı açılamadı: {source}")

    h, w = frame.shape[:2]
    zones_data: List[dict] = []
    current_pts: List[Tuple[int, int]] = []

    win = "ISG Bolge Cizimi | Sol Tik: Nokta | N: Bolgeyi Kaydet | U: Geri Al | Q: Bitir"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            current_pts.append((x, y))

    cv2.setMouseCallback(win, on_mouse)

    while True:
        canvas = frame.copy()
        for z in zones_data:
            poly = np.array([[int(px * w), int(py * h)] for px, py in z["polygon_norm"]], dtype=np.int32)
            cv2.polylines(canvas, [poly], True, (0, 0, 255), 2)
            cv2.putText(canvas, z["name"], tuple(poly[0]), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        for i, pt in enumerate(current_pts):
            cv2.circle(canvas, pt, 5, (0, 255, 255), -1)
            if i > 0:
                cv2.line(canvas, current_pts[i - 1], pt, (0, 255, 255), 2)

        cv2.putText(
            canvas,
            f"Kayitli bolge: {len(zones_data)} | Mevcut nokta: {len(current_pts)} | [N] Kaydet [U] Geri [Q] Cikis",
            (15, 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (255, 255, 255),
            2,
        )
        cv2.imshow(win, canvas)
        key = cv2.waitKey(30) & 0xFF
        if key == ord("u") and current_pts:
            current_pts.pop()
        elif key == ord("n") and len(current_pts) >= 3:
            z_name = input("Bölge adı (ör. Asansör Altı): ").strip() or f"Yasak_Bolge_{len(zones_data)+1}"
            r_type = input("Kural kodu (ör. ASANSOR_ALTI / VINC_YUK_ALTI): ").strip() or "ASANSOR_ALTI"
            dwell = input("Süre eşiği saniye [1.0]: ").strip()
            dwell_sec = float(dwell) if dwell else 1.0
            zones_data.append(
                {
                    "name": z_name,
                    "rule_type": r_type,
                    "dwell_seconds": dwell_sec,
                    "color_bgr": [0, 0, 255],
                    "polygon_norm": [[round(px / w, 4), round(py / h, 4)] for px, py in current_pts],
                }
            )
            current_pts.clear()
        elif key == ord("q"):
            break

    cv2.destroyAllWindows()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps({"zones": zones_data}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] {len(zones_data)} yasak bölge kaydedildi -> {output_path}")


class ISGRuleEngine:
    def __init__(
        self,
        zones: List[DangerZone],
        proximity_factor: float = 0.85,
        alert_cooldown_sec: float = 5.0,
        require_ppe_on_person: bool = True,
        log_dir: Path = Path("alerts"),
    ):
        self.zones = zones
        self.proximity_factor = proximity_factor
        self.alert_cooldown_sec = alert_cooldown_sec
        self.require_ppe_on_person = require_ppe_on_person
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.log_dir / "violations.jsonl"

        # (zone_name, track_id) -> ilk giriş zamanı
        self._zone_enter_ts: Dict[Tuple[str, int], float] = {}
        # (rule_code, track_id, zone_name) -> son log zamanı (spam engelleme)
        self._last_alert_ts: Dict[Tuple[str, Optional[int], Optional[str]], float] = {}

    def _should_emit_log(self, event: ViolationEvent, now: float) -> bool:
        key = (event.rule_code, event.track_id, event.zone_name)
        prev = self._last_alert_ts.get(key, 0.0)
        if now - prev >= self.alert_cooldown_sec:
            self._last_alert_ts[key] = now
            return True
        return False

    def evaluate(self, detections: List[Detection], frame_w: int, frame_h: int) -> List[ViolationEvent]:
        now = time.time()
        ts_str = datetime.now().isoformat(timespec="seconds")
        events: List[ViolationEvent] = []

        persons = [d for d in detections if d.cls_name == "person"]
        hardhats = [d for d in detections if d.cls_name == "hardhat"]
        no_hardhats = [d for d in detections if d.cls_name == "no_hardhat"]
        vests = [d for d in detections if d.cls_name == "safety_vest"]
        no_vests = [d for d in detections if d.cls_name == "no_safety_vest"]
        machines = [d for d in detections if d.cls_name in {"machinery", "vehicle"}]

        # --- KURAL 1: Doğrudan Model Tespitli PPE İhlalleri ---
        for nh in no_hardhats:
            events.append(
                ViolationEvent(
                    timestamp=ts_str,
                    rule_code="NO_HARDHAT",
                    message="İHLAL: Baretsiz kişi tespit edildi!",
                    severity="HIGH",
                    track_id=nh.track_id,
                    bbox=tuple(map(int, nh.xyxy)),
                )
            )

        for nv in no_vests:
            events.append(
                ViolationEvent(
                    timestamp=ts_str,
                    rule_code="NO_SAFETY_VEST",
                    message="İHLAL: Yeleksiz kişi tespit edildi!",
                    severity="HIGH",
                    track_id=nv.track_id,
                    bbox=tuple(map(int, nv.xyxy)),
                )
            )

        # --- KURAL 2: Kişi Bazlı PPE Eksiklik Kontrolü (Ek Güvenlik Katmanı) ---
        if self.require_ppe_on_person:
            for p in persons:
                has_hat = any(box_inside_ratio(h.xyxy, p.xyxy) > 0.35 for h in hardhats)
                already_flagged_no_hat = any(box_inside_ratio(nh.xyxy, p.xyxy) > 0.35 for nh in no_hardhats)
                if not has_hat and not already_flagged_no_hat and p.height > 60:
                    events.append(
                        ViolationEvent(
                            timestamp=ts_str,
                            rule_code="MISSING_HARDHAT_CHECK",
                            message=f"İHLAL: Kişi #{p.track_id or '?'} üzerinde baret tespit edilmedi!",
                            severity="HIGH",
                            track_id=p.track_id,
                            bbox=tuple(map(int, p.xyxy)),
                        )
                    )

                has_vest = any(box_inside_ratio(v.xyxy, p.xyxy) > 0.35 for v in vests)
                already_flagged_no_vest = any(box_inside_ratio(nv.xyxy, p.xyxy) > 0.35 for nv in no_vests)
                if not has_vest and not already_flagged_no_vest and p.height > 80:
                    events.append(
                        ViolationEvent(
                            timestamp=ts_str,
                            rule_code="MISSING_VEST_CHECK",
                            message=f"İHLAL: Kişi #{p.track_id or '?'} üzerinde İSG yeleği yok!",
                            severity="HIGH",
                            track_id=p.track_id,
                            bbox=tuple(map(int, p.xyxy)),
                        )
                    )

        # --- KURAL 3: Kıyafetten Bağımsız İSG — Yasak Bölge (Asansör Altı / Vinç Yük Altı) ---
        active_zone_keys = set()
        for zone in self.zones:
            poly = zone.to_pixel_poly(frame_w, frame_h)
            for idx, p in enumerate(persons):
                tid = p.track_id if p.track_id is not None else -(idx + 1)
                fx, fy = p.foot_point
                inside = cv2.pointPolygonTest(poly, (float(fx), float(fy)), False) >= 0
                zkey = (zone.name, tid)
                if inside:
                    active_zone_keys.add(zkey)
                    if zkey not in self._zone_enter_ts:
                        self._zone_enter_ts[zkey] = now
                    dwell = now - self._zone_enter_ts[zkey]
                    if dwell >= zone.dwell_seconds:
                        events.append(
                            ViolationEvent(
                                timestamp=ts_str,
                                rule_code=f"DANGER_ZONE:{zone.rule_type}",
                                message=f"KRİTİK İHLAL: Kişi #{p.track_id or '?'} '{zone.name}' yasak bölgesinde ({dwell:.1f}s)!",
                                severity="CRITICAL",
                                track_id=p.track_id,
                                bbox=tuple(map(int, p.xyxy)),
                                zone_name=zone.name,
                            )
                        )

        # Bölgeden çıkanları temizle
        for stale_key in list(self._zone_enter_ts.keys()):
            if stale_key not in active_zone_keys:
                del self._zone_enter_ts[stale_key]

        # --- KURAL 4: Kıyafetten Bağımsız İSG — İş Makinesi / Araç Yakınlık İhlali ---
        for p in persons:
            px, py = p.center
            for m in machines:
                mx, my = m.center
                dist = math.hypot(px - mx, py - my)
                # Güvenli mesafe eşiği: makine ve kişi boyutuna göre ölçekli piksel yarıçapı
                safe_radius = self.proximity_factor * (max(m.width, m.height) * 0.65 + p.width * 0.8)
                if dist < safe_radius or box_iou(p.xyxy, m.xyxy) > 0.05:
                    events.append(
                        ViolationEvent(
                            timestamp=ts_str,
                            rule_code="MACHINERY_PROXIMITY",
                            message=f"KRİTİK İHLAL: Kişi #{p.track_id or '?'} iş makinesine/araca tehlikeli derecede yakın!",
                            severity="CRITICAL",
                            track_id=p.track_id,
                            bbox=tuple(map(int, p.xyxy)),
                        )
                    )
                    break

        return events

    def record_events(self, events: List[ViolationEvent], annotated_frame: np.ndarray) -> None:
        now = time.time()
        to_log = [e for e in events if self._should_emit_log(e, now)]
        if not to_log:
            return
        snap_name = f"alert_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.jpg"
        cv2.imwrite(str(self.log_dir / snap_name), annotated_frame)
        with open(self.log_file, "a", encoding="utf-8") as f:
            for e in to_log:
                rec = {
                    "timestamp": e.timestamp,
                    "rule_code": e.rule_code,
                    "severity": e.severity,
                    "message": e.message,
                    "track_id": e.track_id,
                    "zone_name": e.zone_name,
                    "bbox": list(e.bbox),
                    "snapshot": snap_name,
                }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                print(f"[{e.severity}] {e.timestamp} | {e.rule_code} | {e.message}")


def draw_overlay(
    frame: np.ndarray,
    detections: List[Detection],
    zones: List[DangerZone],
    events: List[ViolationEvent],
) -> np.ndarray:
    h, w = frame.shape[:2]
    out = frame.copy()

    # 1. Yasak bölgeleri yarı saydam çiz
    overlay = out.copy()
    for z in zones:
        poly = z.to_pixel_poly(w, h)
        cv2.fillPoly(overlay, [poly], z.color_bgr)
        cv2.polylines(out, [poly], True, z.color_bgr, 2)
        cv2.putText(out, f"{z.name} ({z.rule_type})", tuple(poly[0]), cv2.FONT_HERSHEY_SIMPLEX, 0.6, z.color_bgr, 2)
    cv2.addWeighted(overlay, 0.22, out, 0.78, 0, out)

    # 2. Tespit kutularını çiz
    color_map = {
        "person": (255, 200, 0),
        "hardhat": (0, 220, 0),
        "safety_vest": (0, 220, 120),
        "no_hardhat": (0, 0, 255),
        "no_safety_vest": (0, 60, 255),
        "machinery": (255, 120, 0),
        "vehicle": (255, 160, 0),
        "safety_cone": (0, 165, 255),
    }
    for d in detections:
        x1, y1, x2, y2 = map(int, d.xyxy)
        col = color_map.get(d.cls_name, (200, 200, 200))
        cv2.rectangle(out, (x1, y1), (x2, y2), col, 2)
        lbl = f"{d.cls_name} {d.conf:.2f}" + (f" #{d.track_id}" if d.track_id is not None else "")
        cv2.putText(out, lbl, (x1, max(20, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.52, col, 2)

    # 3. Aktif İSG ihlal afişi
    if events:
        cv2.rectangle(out, (0, 0), (w, 34 + 24 * min(4, len(events))), (0, 0, 170), -1)
        cv2.putText(out, f"ISG IHLALI TESPIT EDILDI ({len(events)})", (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (255, 255, 255), 2)
        for idx, ev in enumerate(events[:4]):
            cv2.putText(out, f"- [{ev.rule_code}] {ev.message}", (12, 50 + idx * 22), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1)
    else:
        cv2.rectangle(out, (0, 0), (260, 32), (0, 130, 0), -1)
        cv2.putText(out, "ISG DURUMU: NORMAL", (12, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)

    return out


def run_monitor(args: argparse.Namespace) -> None:
    zones = load_zones(Path(args.zones)) if args.zones else []
    engine = ISGRuleEngine(
        zones=zones,
        proximity_factor=args.proximity,
        alert_cooldown_sec=args.cooldown,
        require_ppe_on_person=not args.disable_person_ppe_check,
        log_dir=Path(args.alert_dir),
    )

    model = YOLO(args.weights)
    source = int(args.source) if str(args.source).isdigit() else args.source
    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise RuntimeError(f"Video/kamera kaynağı açılamadı: {args.source}")

    writer = None
    if args.save_video:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        writer = cv2.VideoWriter(args.save_video, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            h, w = frame.shape[:2]
            res = model.track(frame, persist=True, conf=args.conf, tracker="bytetrack.yaml", verbose=False)[0]
            dets: List[Detection] = []
            if res.boxes is not None and len(res.boxes) > 0:
                xyxys = res.boxes.xyxy.cpu().numpy()
                clss = res.boxes.cls.cpu().numpy().astype(int)
                confs = res.boxes.conf.cpu().numpy()
                ids = res.boxes.id.cpu().numpy().astype(int) if res.boxes.id is not None else [None] * len(clss)
                for xyxy, c, cf, tid in zip(xyxys, clss, confs, ids):
                    dets.append(
                        Detection(
                            cls_id=int(c),
                            cls_name=res.names.get(int(c), CLASS_NAMES.get(int(c), str(c))),
                            conf=float(cf),
                            xyxy=(float(xyxy[0]), float(xyxy[1]), float(xyxy[2]), float(xyxy[3])),
                            track_id=int(tid) if tid is not None else None,
                        )
                    )

            events = engine.evaluate(dets, w, h)
            annotated = draw_overlay(frame, dets, zones, events)
            if events:
                engine.record_events(events, annotated)

            if writer is not None:
                writer.write(annotated)
            if not args.no_display:
                cv2.imshow("ISG Canli Izleme (Cikis: Q)", annotated)
                if (cv2.waitKey(1) & 0xFF) == ord("q"):
                    break
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        cv2.destroyAllWindows()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="İSG Görüntü İşleme & Yasak Bölge Kural Motoru")
    p.add_argument("--weights", type=str, default="ppe.pt", help="Colab'da eğitilen YOLO11 ağırlık dosyası")
    p.add_argument("--source", type=str, default="0", help="Kamera indeksi (0), video dosyası veya RTSP linki")
    p.add_argument("--zones", type=str, default="isg_monitor/zones_example.json", help="Yasak bölge (ROI) JSON dosyası")
    p.add_argument("--draw-zones", action="store_true", help="İlk kare üzerinde interaktif yasak bölge çizim modunu aç")
    p.add_argument("--conf", type=float, default=0.35, help="Tespit güven eşiği")
    p.add_argument("--proximity", type=float, default=0.85, help="İş makinesi yakınlık ihlali çarpanı")
    p.add_argument("--cooldown", type=float, default=5.0, help="Aynı ihlal için tekrar loglama bekleme süresi (sn)")
    p.add_argument("--disable-person-ppe-check", action="store_true", help="Sadece doğrudan no_hardhat/no_safety_vest kutularını kullan")
    p.add_argument("--alert-dir", type=str, default="alerts", help="İhlal ekran görüntüleri ve JSONL log klasörü")
    p.add_argument("--save-video", type=str, default="", help="İşaretlenmiş çıktı videosunu kaydet (.mp4)")
    p.add_argument("--no-display", action="store_true", help="Ekranda pencere açmadan çalıştır")
    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.draw_zones:
        interactive_draw_zones(args.source, Path(args.zones))
    else:
        run_monitor(args)
