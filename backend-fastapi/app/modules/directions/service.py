"""The directions service: the patient's village (or phone GPS) and what they need -> which centre, how far, how long,
and a short answer in Hindi (and English for the logs and the doctor's screen).

Reads one data file (app/data/directions/directions_bundle.json, built offline by facility-geocoding's
scripts/build_directions_bundle.py). It makes NO network calls: the patient's location never leaves the server.

Safety rules built in:
- emergency: the answer always starts with "call 108", even when the village is not known;
- if the village is unclear the answer asks ("A or B?") instead of guessing;
- unchecked landmarks are never spoken;
- every answer carries a confidence and the reasons, so a weak answer can be caught.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.modules.directions.names import alike, name_key

Json = dict[str, Any]

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "directions"

# What the patient needs -> lowest facility level that can give it (0 sub-centre, 1 PHC, 2 CHC/FRU, 3 SDH, 4 DH).
NEEDS: dict[str, Json] = {
    "routine": {"min_rank": 0, "hi": "सरकारी स्वास्थ्य केंद्र", "en": "government health centre"},
    "doctor": {"min_rank": 1, "hi": "सरकारी डॉक्टर वाला केंद्र", "en": "government centre with a doctor"},
    "hospital": {"min_rank": 2, "hi": "सरकारी अस्पताल", "en": "government hospital"},
    "emergency": {"min_rank": 2, "hi": "सरकारी अस्पताल", "en": "government hospital"},
}
WALK_KM = 1.2  # up to this road distance we say "on foot"
WALK_KMH = 4.5
AUTO_FACTOR = 1.5  # shared auto / tempo: about 1.5 x the car time from the routing table
NEAREST_VILLAGE_KM = 3.0  # GPS outside every boundary: take the nearest village point only if this close
NAME_SURE, NAME_MAYBE, NAME_TIE = 0.86, 0.75, 0.04
CONFIDENCE_ORDER = ["low", "medium", "high"]
POINT_CONFIDENCE = {"A": "high", "B": "medium", "C": "medium", "D": "low", "-": "low"}
POINT_REASON = {
    "B": "facility point is from OpenStreetMap, not yet checked at the gate",
    "C": "facility point is the 2019 government (NIN) point, not yet checked at the gate",
    "D": "we only know the facility's village, not where in the village it is",
    "-": "we have no point for this facility",
}
LANDMARK_ORDER = ["checked", "confirmed_by_visitors", "address", "candidate"]
FILLER_WORDS = {
    "gaon", "gaav", "gav", "gaanv", "gram", "graam", "village", "vill", "mera", "mere", "main", "mai", "se", "hu",
    "hoon", "hun", "ka", "ki", "ke", "me", "mein", "ji", "near", "from",
    "hum", "ham", "hai", "hain", "rehte", "rahte", "rehti", "rahti", "rehta", "rahta", "hamara", "hamare", "naam",
    "wala", "wali", "wale", "i", "am", "we", "live", "in", "my", "is", "the", "of",
    "गाँव", "गांव", "गाव", "ग्राम", "मेरा", "मेरे", "मैं", "से", "हूँ", "हूं", "का", "की", "के", "में", "जी", "पास",
    "हम", "है", "हैं", "रहते", "रहती", "रहता", "रहे", "हमारा", "हमारे", "नाम", "वाला", "वाली", "वाले",
}  # fmt: skip
# A spoken sentence ("सीकरी गाँव में रहते हैं") is matched one to three words at a time too; a part of the sentence
# counts a little less than the whole of it.
PART_OF_SENTENCE = 0.97
SOS = {  # Dr. Garima's wording (questionnaire Q55, 15 Dec)
    "hi": "यह गंभीर लक्षण हो सकता है। तुरंत एम्बुलेंस बुलाएँ (108 या 112) या तुरंत नज़दीकी अस्पताल जाएँ। कृपया देर न करें। ",
    "en": "This may be an emergency situation. Call an ambulance now (108 or 112) or go to the nearest hospital "
    "immediately. Please do not delay. ",
}

Ring = list[list[float]]
Polygons = list[list[Ring]]


@dataclass
class Answer:
    status: str  # ok | ask | abstain
    need: str
    text_hi: str
    text_en: str
    confidence: str = "low"
    reasons: list[str] = field(default_factory=list)
    village: Json | None = None  # code, name, name_hi, block, how (boundary / nearest point / name)
    question_hi: str = ""  # when status == "ask"
    choices: list[Json] = field(default_factory=list)  # villages to choose from when status == "ask"
    facility: Json | None = None  # id, name, name_hi, level, phone, confidence
    road_km: float | None = None
    minutes: int | None = None
    mode: str = ""  # walk | auto | in_village
    landmark: Json | None = None
    route: Json | None = None  # villages, canal/railway crossings and main road on the way
    map_link: str = ""  # geo: URI with the facility point only
    alternatives: list[Json] = field(default_factory=list)

    def to_dict(self) -> Json:
        return asdict(self)


# ---------- small helpers ----------


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(a))


def _in_ring(x: float, y: float, ring: Ring) -> bool:
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_polygons(x: float, y: float, polys: Polygons) -> bool:
    """polys: [[outer ring, hole, ...], ...] in (lon, lat)."""
    return any(_in_ring(x, y, p[0]) and not any(_in_ring(x, y, h) for h in p[1:]) for p in polys)


def _metres_to_edge(lat: float, lon: float, polys: Polygons) -> float:
    """Shortest distance (m) from the point to the polygon outline; flat-earth sums are fine at village scale."""
    kx, ky = 111320 * math.cos(math.radians(lat)), 110540
    best = float("inf")
    for p in polys:
        for ring in p:
            for (x1, y1), (x2, y2) in itertools.pairwise(ring):
                ax, ay = (x1 - lon) * kx, (y1 - lat) * ky
                bx, by = (x2 - lon) * kx, (y2 - lat) * ky
                dx, dy = bx - ax, by - ay
                t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
                best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def _lower(a: str, b: str) -> str:
    return a if CONFIDENCE_ORDER.index(a) <= CONFIDENCE_ORDER.index(b) else b


def km_hi(km: float) -> str:
    """Distance as it is said in Hindi: 0.5 -> 'आधा', 1.5 -> 'डेढ़', 2.5 -> 'ढाई', 3.5 -> 'साढ़े 3'."""
    if km >= 10:
        return str(round(km))
    half = max(0.5, round(km * 2) / 2)
    whole = int(half)
    if half == whole:
        return str(whole)
    return {0: "आधा", 1: "डेढ़", 2: "ढाई"}.get(whole, f"साढ़े {whole}")


def minutes_hi(m: int) -> str:
    if m < 60:
        return f"{m} मिनट"
    h, rest = divmod(m, 60)
    if rest == 30:
        return {1: "डेढ़ घंटा", 2: "ढाई घंटे"}.get(h, f"साढ़े {h} घंटे")
    hours = "1 घंटा" if h == 1 else f"{h} घंटे"
    return hours + (f" {rest} मिनट" if rest else "")


def minutes_en(m: int) -> str:
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min".replace(" 0 min", "")


def phone_spoken(phone: str | None) -> str:
    """'8168109296' -> '81681 09296': how a 10-digit number is written for reading."""
    digits = re.sub(r"\D", "", phone or "")
    return f"{digits[:5]} {digits[5:]}" if len(digits) == 10 else (phone or "")


def _spell_phone(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return " ".join(digits[:5]) + ", " + " ".join(digits[5:])


def spoken(text: str, lang: str = "hi") -> str:
    """The text as it should be read aloud: phone numbers digit by digit ('81681 09296' -> '8 1 6 8 1, 0 9 2 9 6')
    and short units written out, so text-to-speech does not say "eighty-one thousand"."""
    out = re.sub(r"(?<!\d)\d{5}[\s-]?\d{5}(?!\d)", _spell_phone, text)
    if lang == "hi":
        return re.sub(r"(?<=\s)किमी\b|(?<=\d)\s*किमी", " किलोमीटर", out).replace("  ", " ")
    return re.sub(r"(?<=\d)\s*km\b", " kilometres", out)


def _round5(x: float) -> int:
    return max(5, math.ceil(x / 5.0) * 5)


# ---------- the service ----------


class DirectionsService:
    def __init__(self, bundle_path: Path | None = None) -> None:
        b = json.loads((bundle_path or DATA_DIR / "directions_bundle.json").read_text(encoding="utf-8"))
        self.built_on: str = b["built_on"]
        self.villages: dict[str, Json] = {v["code"]: v for v in b["villages"]}
        self.facilities: dict[str, Json] = {f["id"]: f for f in b["facilities"]}
        self.routes: dict[str, dict[str, list[float]]] = b["routes"]
        self.landmarks: dict[str, list[Json]] = b["landmarks"]
        self.route_hints: dict[str, Json] = b.get("route_landmarks", {})
        self.boundaries: dict[str, tuple[float, float, float, float, Polygons]] = {}
        for code, polys in b["boundaries"].items():
            xs = [x for p in polys for x, _ in p[0]]
            ys = [y for p in polys for _, y in p[0]]
            self.boundaries[code] = (min(xs), min(ys), max(xs), max(ys), polys)
        self._name_index: list[tuple[str, str, str, str]] = []
        for v in b["villages"]:
            for n in v["names"]:
                words = [w for w in re.split(r"[\s\-]+", n) if w and not w.isdigit() and not w.startswith("(")]
                self._name_index.append((v["code"], n, name_key(n), name_key(words[0]) if len(words) > 1 else ""))

    # ----- where is the patient? -----

    def village_from_gps(
        self, lat: float, lon: float, accuracy_m: float | None = None
    ) -> tuple[Json | None, str, list[str], list[str]]:
        """(village or None, how, reasons, other possible villages)."""
        inside = [
            c
            for c, (x0, y0, x1, y1, polys) in self.boundaries.items()
            if x0 <= lon <= x1 and y0 <= lat <= y1 and _in_polygons(lon, lat, polys)
        ]
        reasons: list[str] = []
        others: list[str] = []
        if inside:
            code = inside[0]
            if accuracy_m:
                edge = _metres_to_edge(lat, lon, self.boundaries[code][4])
                if edge < accuracy_m:
                    others = [
                        c
                        for c, (x0, y0, x1, y1, polys) in self.boundaries.items()
                        if c != code
                        and x0 - 0.01 <= lon <= x1 + 0.01
                        and y0 - 0.01 <= lat <= y1 + 0.01
                        and _metres_to_edge(lat, lon, polys) < accuracy_m
                    ]
                    if others:
                        reasons.append(
                            f"GPS point is within {round(edge)} m of the village border "
                            f"(phone accuracy {round(accuracy_m)} m)"
                        )
            return self.villages.get(code), "phone GPS inside the village boundary", reasons, others
        with_point = [v for v in self.villages.values() if v["lat"] is not None]
        near = min(with_point, key=lambda v: _km(lat, lon, v["lat"], v["lon"]))
        d = _km(lat, lon, near["lat"], near["lon"])
        if d <= NEAREST_VILLAGE_KM:
            reasons.append(f"GPS point is outside our village boundaries; nearest village centre is {d:.1f} km away")
            return near, "phone GPS, nearest village centre", reasons, []
        return None, "", [f"GPS point is {d:.0f} km from the nearest village we know: outside the area we cover"], []

    def _scores(self, text: str | None, block: str | None = None) -> dict[str, tuple[float, str]]:
        """{village code: (best score, name matched)} for what the patient typed or said."""
        words = [w for w in re.split(r"[\s,.।?!]+", text or "") if w and w.lower() not in FILLER_WORDS]
        query = " ".join(words)
        if not query:
            return {}
        queries = {query: 1.0}
        if len(words) > 1:
            for n in (1, 2, 3):
                for i in range(len(words) - n + 1):
                    part = " ".join(words[i : i + n])
                    if part != query and len(name_key(part)) >= 3:
                        queries.setdefault(part, PART_OF_SENTENCE)
        best: dict[str, tuple[float, str]] = {}
        for q, weight in queries.items():
            qkey = name_key(q)
            for code, name, key, first_key in self._name_index:
                v = self.villages[code]
                if block and block.lower() not in (v["block"] + " " + v["subdistrict"]).lower():
                    continue
                if key == qkey:
                    score = 1.0
                elif first_key and first_key == qkey:
                    score = 0.9  # 'Panehra' could be Panehra Khurd or Panehra Kalan
                else:
                    score = alike(q, name)
                score *= weight
                if score > best.get(code, (0.0, ""))[0]:
                    best[code] = (score, name)
        return best

    def village_matches(self, text: str | None, limit: int = 6, min_score: float = 0.6) -> list[tuple[float, Json]]:
        """Villages for a search box: best match first, pilot villages first among equals."""
        best = self._scores(text)
        ranked = sorted(
            ((s, self.villages[c]) for c, (s, _) in best.items() if s >= min_score),
            key=lambda sv: (-round(sv[0], 2), not sv[1].get("pilot"), sv[1]["name"]),
        )
        return ranked[:limit]

    def village_from_name(
        self, text: str | None, block: str | None = None
    ) -> tuple[str, Json | None, list[Json], float]:
        """(status, village or None, choices, score). status: sure | maybe | ambiguous | unknown."""
        best = self._scores(text, block)
        if not best:
            return "unknown", None, [], 0.0
        ranked = sorted(best.items(), key=lambda kv: -kv[1][0])
        if ranked[0][1][0] < NAME_MAYBE:
            return "unknown", None, [self.villages[c] for c, _ in ranked[:3]], ranked[0][1][0]
        top_code, (top, _) = ranked[0]
        exact = [c for c, (s, _) in ranked if s >= 0.999]
        if len(exact) == 1:
            return "sure", self.villages[exact[0]], [], 1.0
        close = [c for c, (s, _) in ranked if s >= max(NAME_MAYBE, top - NAME_TIE)]
        if len(close) > 1:
            return "ambiguous", None, [self.villages[c] for c in close[:4]], top
        if top >= NAME_SURE:
            return "sure", self.villages[top_code], [], top
        return "maybe", self.villages[top_code], [], top

    # ----- which facility? -----

    def _routes_from(self, village: Json) -> dict[str, list[float]]:
        return self.routes.get(village.get("route_code") or village["code"], {})

    def candidates(self, village: Json, need: str, include_private: bool = False) -> list[tuple[float, float, Json]]:
        """(car minutes, road km, facility) for every centre that can give [need], nearest first."""
        min_rank = NEEDS[need]["min_rank"]
        rows: list[tuple[float, float, Json]] = []
        routes = self._routes_from(village)
        for f in self.facilities.values():
            if not f["general_public"]:
                continue
            if f["ownership"] == "Public":
                if f["level_rank"] is None or f["level_rank"] < min_rank:
                    continue
            elif not (include_private and need in ("hospital", "emergency")):
                continue
            if f["id"] in routes:
                km, car_min = routes[f["id"]]
                rows.append((car_min, km, f))
            elif f["home_village"] == village["code"]:
                rows.append((0.0, 0.0, f))  # in this village, but we have no point for it
        rows.sort(key=lambda r: (r[0], -(r[2]["level_rank"] or 0)))
        return rows

    def route_to(self, village: Json, facility_id: str) -> tuple[float, float, Json] | None:
        """(car minutes, road km, facility) to one chosen facility, or None without a road distance for it."""
        f = self.facilities.get(facility_id)
        if f is None:
            return None
        routes = self._routes_from(village)
        if facility_id in routes:
            km, car_min = routes[facility_id]
            return car_min, km, f
        if f["home_village"] == village["code"]:
            return 0.0, 0.0, f
        return None

    @staticmethod
    def travel(village: Json, f: Json, km: float, car_min: float) -> tuple[str, int | None]:
        """How the patient gets there: (mode, minutes). in_village has no minutes."""
        if f["home_village"] == village["code"] and km < 0.3:
            return "in_village", None
        if km <= WALK_KM:
            return "walk", _round5(km / WALK_KMH * 60)
        return "auto", _round5(car_min * AUTO_FACTOR)

    def _landmark(self, f: Json) -> Json | None:
        """Best landmark we may speak: checked at the gate > named by 3+ visitors > official address.
        OpenStreetMap candidates are never spoken."""
        usable = [lm for lm in self.landmarks.get(f["id"], []) if lm["status"] != "candidate"]
        usable.sort(key=lambda lm: LANDMARK_ORDER.index(lm["status"]) if lm["status"] in LANDMARK_ORDER else 9)
        return usable[0] if usable else None

    # ----- the answer -----

    def directions(
        self,
        need: str = "routine",
        village_text: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        accuracy_m: float | None = None,
        block: str | None = None,
        include_private: bool = False,
        village_code: str | None = None,
        facility_id: str | None = None,
    ) -> Answer:
        """village_code: a village the patient already chose in the app. facility_id: the way to that one facility
        (a centre the patient tapped), instead of the nearest for the need."""
        if need not in NEEDS:
            raise ValueError(f"need must be one of {sorted(NEEDS)}")
        reasons: list[str] = []
        village: Json | None = None
        how, confidence = "", "high"
        sos_hi = SOS["hi"] if need == "emergency" else ""
        sos_en = SOS["en"] if need == "emergency" else ""

        if village_code is not None:
            village = self.villages.get(str(village_code))
            how = "chosen by the patient in the app" if village else ""
        if village is None and lat is not None and lon is not None:
            village, how, more, others = self.village_from_gps(float(lat), float(lon), accuracy_m)
            reasons += more
            if others or (village and "nearest" in how):
                confidence = "medium"
        if village is None and village_text:
            status, v, choices, score = self.village_from_name(village_text, block)
            if status in ("ambiguous", "maybe"):
                opts = choices if status == "ambiguous" or v is None else [v]
                labels = [self._village_label(c, opts) for c in opts]
                q = (" या ".join([", ".join(labels[:-1]), labels[-1]]) if len(labels) > 1 else labels[0]) + "?"
                question = ("आपका गाँव कौन सा है: " + q) if status == "ambiguous" else f"क्या आपका गाँव {q}"
                return Answer(
                    "ask",
                    need,
                    sos_hi + question,
                    sos_en + "Which village: " + " / ".join(c["name"] for c in opts) + "?",
                    "low",
                    [*reasons, f"village name is not clear (score {score:.2f})"],
                    question_hi=question,
                    choices=[self.village_dict(c, "") for c in opts],
                )
            if status == "sure" and v is not None:
                village, how = v, "name" + ("" if score >= 0.999 else f" (spelling close, {score:.2f})")
                if score < 0.999:
                    confidence = "medium"
        if village is None:
            why = reasons or (
                ["no village given"] if not village_text else [f"no village like '{village_text}' in the list"]
            )
            question = "आप किस गाँव से हैं?" if not reasons else "आप अभी किस गाँव के पास हैं?"
            return Answer(
                "abstain", need, sos_hi + question, sos_en + "Which village are you in?", "low", why,
                question_hi=question,
            )  # fmt: skip

        if village.get("route_via"):
            confidence = "low"
            reasons.append(
                f"we have no location for {village['name']}; distances are from its gram panchayat "
                f"village {village['route_via']}"
            )
        if facility_id is not None:
            chosen = self.route_to(village, facility_id)
            options = [chosen] if chosen else []
        else:
            options = self.candidates(village, need, include_private)
        if not options:
            if village["lat"] is None and not village.get("route_via"):
                msg = f"we do not know where {village['name']} is yet"
            elif facility_id is not None:
                msg = f"no road distance from {village['name']} to that facility"
            else:
                msg = f"no {NEEDS[need]['en']} with a known location near {village['name']}"
            return Answer(
                "abstain",
                need,
                sos_hi + "माफ़ कीजिए, अभी हमारे पास इसकी सही जानकारी नहीं है। आशा दीदी से पूछें।",
                sos_en + msg,
                "low",
                [*reasons, msg],
                village=self.village_dict(village, how),
            )

        car_min, km, f = options[0]
        mode, minutes = self.travel(village, f, km, car_min)
        confidence = _lower(confidence, POINT_CONFIDENCE[f["confidence"]])
        if f["confidence"] in POINT_REASON:
            reasons.append(POINT_REASON[f["confidence"]])
        if str(village.get("name_hi_source") or "").startswith("draft"):
            reasons.append("the village's Hindi name is our draft spelling")
        lm = self._landmark(f)
        if lm and lm["status"] == "address":
            reasons.append("landmark is from the facility's official address, not checked on the ground")
        if f.get("doubtful"):
            confidence = "low"
            reasons.append(f"{f.get('visitors_not_found', 0)} visitors could not find the facility at this point")
        route = self.route_hints.get(f"{village['code']}|{f['id']}") if mode == "auto" else None

        text_hi, text_en = self._say(need, village, f, km, mode, minutes, lm, route, chosen=facility_id is not None)
        located = f["lat"] is not None and f["confidence"] in ("A", "B", "C")
        return Answer(
            "ok",
            need,
            sos_hi + text_hi,
            sos_en + text_en,
            confidence,
            reasons,
            village=self.village_dict(village, how),
            facility={k: f[k] for k in ("id", "name", "name_hi", "level", "ownership", "pmjay", "phone", "confidence")},
            road_km=round(km, 1),
            minutes=minutes,
            mode=mode,
            landmark=lm,
            route=route,
            map_link=f"geo:{f['lat']},{f['lon']}?q={f['lat']},{f['lon']}" if located else "",
            alternatives=[
                {"id": g["id"], "name": g["name"], "road_km": round(k, 1), "car_minutes": round(c)}
                for c, k, g in options[1:3]
            ],
        )

    # ----- wording -----

    @staticmethod
    def _village_label(v: Json, among: list[Json]) -> str:
        label = str(v["name_hi"] or v["name"])
        if sum(1 for o in among if (o["name_hi"] or o["name"]) == label) > 1:
            label += f" ({v['block'] or v['subdistrict']})"
        return label

    @staticmethod
    def village_dict(v: Json, how: str) -> Json:
        return {"code": v["code"], "name": v["name"], "name_hi": v["name_hi"], "block": v["block"], "how": how}

    def _say(
        self,
        need: str,
        village: Json,
        f: Json,
        km: float,
        mode: str,
        minutes: int | None,
        lm: Json | None,
        route: Json | None = None,
        chosen: bool = False,
    ) -> tuple[str, str]:
        origin = self.villages.get((village.get("route_via") and village.get("route_code")) or "") or village
        v_hi = village["name_hi"] or village["name"]
        o_hi, o_en = origin["name_hi"] or origin["name"], origin["name"]  # distances are measured from here
        f_hi = f["name_hi"] or f["name"]
        kind_hi = "प्राइवेट अस्पताल" if f["ownership"] != "Public" else NEEDS[need]["hi"]
        kind_en = "private hospital" if f["ownership"] != "Public" else NEEDS[need]["en"]
        # A facility the patient chose is not "the nearest", so it is only named.
        first_hi = f"{f_hi}" if chosen else f"आपके सबसे पास का {kind_hi} {f_hi} है।"
        first_en = f"{f['name']}" if chosen else f"Nearest {kind_en}: {f['name']}"
        if mode == "in_village" or minutes is None:
            hi = [f"{first_hi} यह {v_hi} में ही है।" if not chosen else f"{f_hi} {v_hi} में ही है।"]
            en = [f"{first_en}. It is in {village['name']} itself."]
        else:
            how_hi = (
                f"पैदल लगभग {minutes_hi(minutes)}" if mode == "walk" else f"ऑटो या टेम्पो से लगभग {minutes_hi(minutes)}"
            )
            how_en = f"about {minutes_en(minutes)} " + ("on foot" if mode == "walk" else "by auto/tempo")
            where_hi = f"{o_hi} से लगभग {km_hi(km)} किलोमीटर दूर है, {how_hi}।"
            hi = [f"{f_hi} {where_hi}" if chosen else f"{first_hi} यह {where_hi}"]
            en = [f"{first_en}, about {km:.1f} km by road from {o_en}, {how_en}."]
        if route:
            hi.append(route["text_hi"])
            en.append(route["text_en"])
        if lm:
            rel = lm.get("relation_hi") or "के पास"
            metres = ""
            if lm.get("metres") and not lm.get("relation_hi"):
                metres = f" (लगभग {round(float(lm['metres']) / 50.0) * 50 or 50} मीटर)"
            if lm["status"] == "address":
                hi.append(f"पते के अनुसार यह {lm['label_hi']} {rel} है।")
                en.append(f"Its address says: {lm.get('quote') or lm['label_hi']}.")
            else:
                hi.append(f"पहचान: {lm['label_hi']} {rel}{metres}।")
                en.append(
                    f"Landmark: {lm['label_hi']} {rel}" + (f" ({lm['metres']} m)" if lm.get("metres") else "") + "."
                )
        if f.get("doubtful"):
            hi.append("कुछ लोगों को यह जगह यहाँ नहीं मिली, इसलिए जाने से पहले फ़ोन करके पूछ लें।")
            en.append("Some visitors could not find it here: call before going.")
        elif f["confidence"] in ("D", "-") and mode != "in_village":
            hi.append("वहाँ पहुँचकर सही जगह किसी से पूछ लें।")
            en.append("Ask locally for the exact spot when you get there.")
        elif f["confidence"] in ("D", "-"):
            hi.append("सही जगह आशा दीदी या आसपास किसी से पूछ लें।")
            en.append("Ask the ASHA or a neighbour for the exact spot.")
        if f["ownership"] != "Public" and f.get("pmjay") == "Yes":
            hi.append("यह अस्पताल आयुष्मान भारत (PM-JAY) योजना से जुड़ा है।")
            en.append("This hospital is on the PM-JAY (Ayushman Bharat) list.")
        if f.get("phone") and need != "routine":
            hi.append(f"फ़ोन नंबर: {phone_spoken(f['phone'])}।")
            en.append(f"Phone: {f['phone']}.")
        return " ".join(hi), " ".join(en)
