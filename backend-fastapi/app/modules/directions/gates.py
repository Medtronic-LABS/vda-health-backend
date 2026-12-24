"""Gate readings: a health worker standing at a centre's gate saves where the gate is.

Most centres are known only by their village or town centre, or by an unchecked map point; a phone reading at the gate
fixes that. Readings are written to a CSV in the format the facility-geocoding pipeline reads
(raw/field/gate_points.csv), and are used after a person has looked at them and the directions data is rebuilt:
nothing changes for patients the moment a reading is saved.

A gate is "confirmed" when two different people saved it within 30 m of each other. Who may save: any health worker
login (ASHA, ANM, CHO), and the app logins listed in DIRECTIONS_GATE_SAVERS (a field team, for a pilot). The reading is
the gate's position, not a patient's; the saver is kept only as a short one-way code, to tell two people apart.
"""

from __future__ import annotations

import csv
import hashlib
import math
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from app.core.security.identity import HostIdentity

FIELDS = ["vda_id", "lat", "lon", "accuracy_m", "taken_on", "taken_by_role", "taken_by", "photo_file", "note"]
WORKER_ROLES = ("ASHA", "ANM", "CHO")
GOOD_ACCURACY_M = 30.0  # a reading less sure than this is not saved: "stand in the open and try again"
AGREE_M = 30.0  # two people's readings this close confirm the gate
TOO_FAR_KM = 5.0  # further than this from the centre's point now: probably another centre's gate

_lock = threading.Lock()


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


def may_save(identity: HostIdentity, savers: set[str]) -> bool:
    if identity.auth_type != "MOBILE" and identity.worker_role in WORKER_ROLES:
        return True
    return bool(identity.mobile_user_id) and identity.mobile_user_id in savers


def role(identity: HostIdentity) -> str:
    return identity.worker_role if identity.worker_role in WORKER_ROLES else "field team"


def saver_code(identity: HostIdentity) -> str:
    """Tells two savers apart without keeping who they are."""
    return hashlib.sha256(f"{identity.tenant_id}:{identity.external_id}".encode()).hexdigest()[:12]


def confirmed(readings: list[dict[str, str]]) -> tuple[bool, float | None]:
    """(two different people agree within AGREE_M, the widest gap between readings in metres)."""
    points = [(float(r["lat"]), float(r["lon"]), r.get("taken_by") or f"row{i}") for i, r in enumerate(readings)]
    if len(points) < 2:
        return False, None
    spread = max(metres(a[0], a[1], b[0], b[1]) for a in points for b in points)
    agree = any(
        a[2] != b[2] and metres(a[0], a[1], b[0], b[1]) <= AGREE_M
        for i, a in enumerate(points)
        for b in points[i + 1 :]
    )
    return agree, round(spread)


def gate_point(readings: list[dict[str, str]]) -> tuple[float, float] | None:
    """The middle of the readings: what the pipeline uses once the gate is confirmed."""
    if not readings:
        return None
    return median(float(r["lat"]) for r in readings), median(float(r["lon"]) for r in readings)


class GateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def readings(self, facility_id: str) -> list[dict[str, str]]:
        if not self.path.exists():
            return []
        with _lock, open(self.path, encoding="utf-8-sig", newline="") as fh:
            return [r for r in csv.DictReader(fh) if r.get("vda_id") == facility_id and r.get("lat") and r.get("lon")]

    def add(self, row: dict[str, str]) -> None:
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.path.exists() or self.path.stat().st_size == 0
            with open(self.path, "a", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow(row)

    def status(self, facility_id: str) -> dict[str, object]:
        rows = self.readings(facility_id)
        sure, spread = confirmed(rows)
        return {
            "readings": len(rows),
            "people": len({r.get("taken_by") or f"row{i}" for i, r in enumerate(rows)}),
            "confirmed": sure,
            "spreadM": spread,
        }


def new_row(facility_id: str, lat: float, lon: float, accuracy: float, identity: HostIdentity) -> dict[str, str]:
    return {
        "vda_id": facility_id,
        "lat": f"{lat:.6f}",
        "lon": f"{lon:.6f}",
        "accuracy_m": f"{accuracy:.0f}",
        "taken_on": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "taken_by_role": role(identity),
        "taken_by": saver_code(identity),
        "photo_file": "",
        "note": "app",
    }


# ---- landmarks at the gate: "बस अड्डे के सामने" -------------------------------------------------------------------
# A health worker at the gate says what is next to it, the way villagers give directions. Sarvam writes the words down;
# fixed patterns (no model) find "<place> <relation>" in them; the worker sees the result and confirms it before
# anything is saved. Saved in the pipeline's raw/field/landmarks.csv format; spoken after the data is rebuilt.

LANDMARK_FIELDS = [
    "vda_id", "landmark_hi", "landmark_en", "kind", "relation_hi", "side", "metres", "visible_from_gate",
    "checked_on", "checked_by_role", "photo_file", "note",
]  # fmt: skip
# (how it is said back, the ways people say it); the longer ways first
RELATIONS: list[tuple[str, tuple[str, ...]]] = [
    ("के सामने", ("के बिल्कुल सामने", "के ठीक सामने", "के सामने", "के साम्ने", "ke saamne", "ke samne", "ke samane")),
    ("के बगल में", ("के बगल में", "के बगल", "के साथ में", "ke bagal mein", "ke bagal me", "ke bagal")),
    ("के पास", ("के पास में", "के पास", "के नज़दीक", "के नजदीक", "के करीब", "ke paas", "ke pass", "ke pas")),
    ("के पीछे", ("के पीछे", "ke peeche", "ke piche", "ke pichhe")),
    ("के अंदर", ("के अंदर", "के अन्दर", "ke andar")),
]
EN_RELATIONS: list[tuple[str, tuple[str, ...]]] = [
    ("के सामने", ("opposite to", "opposite", "in front of")),
    ("के बगल में", ("next to", "beside")),
    ("के पास", ("near to", "near", "close to")),
    ("के पीछे", ("behind",)),
    ("के अंदर", ("inside",)),
]
# Words that are about the centre itself or are filler, never the landmark ("गेट जो है वो मंदिर के सामने")
NOT_A_PLACE = {
    "गेट", "अस्पताल", "हॉस्पिटल", "केंद्र", "सेंटर", "यह", "ये", "वह", "वो", "जो", "है", "हैं", "था", "तो", "जी", "हाँ", "हां",
    "बिल्कुल", "ठीक", "एकदम", "और", "भी", "का", "की", "के", "में", "से", "हम", "हमारा", "इसका", "इसके", "उसके", "यहाँ",
    "gate", "hospital", "centre", "center", "the", "is", "it", "its", "it's", "our", "a", "an", "and", "of", "just",
    "right", "ji", "haan", "to", "wo", "ye", "jo", "hai", "aur", "also", "this", "that", "phc", "chc", "sdh",
}  # fmt: skip
MAX_LANDMARKS = 3
MAX_LABEL = 40


def _clauses(said: str) -> list[str]:
    parts = re.split(r"[,।.;!?\n]+|\s(?:और|फिर|aur|phir|fir|and|then)\s", " " + said + " ")
    return [p.strip() for p in parts if p.strip()]


def _place(words: list[str]) -> str:
    """The last few words that name a place (filler and the centre's own words dropped from both ends)."""
    kept = [w for w in words if w.strip("\"'“”")]
    while kept and kept[0].lower() in NOT_A_PLACE:
        kept.pop(0)
    while kept and kept[-1].lower() in NOT_A_PLACE:
        kept.pop()
    return " ".join(kept[-3:])


def understand_landmarks(said: str) -> list[dict[str, str]]:
    """[{labelHi, relationHi}] found in what was said: "बस अड्डे के सामने, मंदिर के पास" -> two landmarks."""
    found: list[dict[str, str]] = []
    for clause in _clauses(said):
        low = f" {clause.lower()} "
        hit = None
        for relation, ways in RELATIONS:
            for way in ways:
                i = low.find(f" {way} ") if way.isascii() else low.find(way)
                if i >= 0:
                    hit = (relation, low[:i].split(), "before")
                    break
            if hit:
                break
        if hit is None:
            for relation, ways in EN_RELATIONS:
                for way in ways:
                    i = low.find(f" {way} ")
                    if i >= 0:
                        hit = (relation, low[i + len(way) + 2 :].split(), "after")
                        break
                if hit:
                    break
        if hit is None:
            continue
        relation, words, where = hit
        if where == "after":
            words = words[:3]
        label = _place(words)
        if label and len(label) <= MAX_LABEL and all(f["labelHi"] != label for f in found):
            found.append({"labelHi": label, "relationHi": relation})
        if len(found) == MAX_LANDMARKS:
            break
    return found


def landmark_rows(facility_id: str, landmarks: list[dict[str, str]], identity: HostIdentity) -> list[dict[str, str]]:
    on = datetime.now(UTC).strftime("%Y-%m-%d")
    return [
        {
            "vda_id": facility_id,
            "landmark_hi": lm["labelHi"],
            "landmark_en": "",
            "kind": "",
            "relation_hi": lm["relationHi"],
            "side": "",
            "metres": "",
            "visible_from_gate": "yes",
            "checked_on": on,
            "checked_by_role": role(identity),
            "photo_file": "",
            "note": f"app; saver {saver_code(identity)}",
        }
        for lm in landmarks
    ]


def add_landmark_rows(path: Path, rows: list[dict[str, str]]) -> None:
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists() or path.stat().st_size == 0
        with open(path, "a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=LANDMARK_FIELDS)
            if new:
                writer.writeheader()
            writer.writerows(rows)
