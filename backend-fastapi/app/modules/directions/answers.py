"""The JSON the app's directions screens use (Flutter: lib/features/directions/domain/directions_models.dart).

Three calls:
- villages(query)       the village search box ("harfla" -> हरफला)
- nearby(village_code)  every centre the patient can see, nearest first, with distance and time
- directions(...)       one answer: the centre, distance, time, numbered steps, the road line for the map, a Hindi
                        text to read aloud, and how sure we are

No network. The patient's GPS point is used only to find the village and is never kept or logged.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from app.modules.directions.service import (
    AUTO_FACTOR,
    DATA_DIR,
    NEEDS,
    Answer,
    DirectionsService,
    Json,
    _km,
    _round5,
    km_hi,
    minutes_en,
    minutes_hi,
    spoken,
)

MAX_STEPS = 5
KIND_HI = {
    "SHC": "उप स्वास्थ्य केंद्र", "PHC": "प्राथमिक स्वास्थ्य केंद्र", "CHC": "सामुदायिक स्वास्थ्य केंद्र",
    "SDH": "उप-मंडल अस्पताल", "DH": "ज़िला अस्पताल", "UNKNOWN": "अस्पताल",
}  # fmt: skip
KIND_EN = {
    "SHC": "sub-centre", "PHC": "PHC", "CHC": "CHC", "SDH": "sub-divisional hospital", "DH": "district hospital",
    "UNKNOWN": "hospital",
}  # fmt: skip
NOTE_UNSURE = {
    "hi": "गेट की सही जगह अभी पक्की नहीं है: वहाँ पहुँचकर किसी से पूछ लें।",
    "en": "The exact gate is not confirmed yet: ask someone when you get there.",
}
NOTE_DOUBTFUL = {
    "hi": "कुछ लोगों को यह जगह यहाँ नहीं मिली: जाने से पहले फ़ोन करके पूछ लें।",
    "en": "Some visitors could not find it here: call before going.",
}


COMPASS = [
    ("उत्तर", "north"),
    ("उत्तर-पूर्व", "north-east"),
    ("पूर्व", "east"),
    ("दक्षिण-पूर्व", "south-east"),
    ("दक्षिण", "south"),
    ("दक्षिण-पश्चिम", "south-west"),
    ("पश्चिम", "west"),
    ("उत्तर-पश्चिम", "north-west"),
]


def _compass(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[str, str]:
    """Which way the centre lies from the village, in eight directions."""
    deg = math.degrees(math.atan2((lon2 - lon1) * math.cos(math.radians(lat1)), lat2 - lat1)) % 360
    return COMPASS[int((deg + 22.5) // 45) % 8]


def _join_hi(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " और " + names[-1]


def _join_en(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# ----- days and times as words: "Mon–Sat 9 AM–1 PM", "सोम–शनि, सुबह 9 से दोपहर 1 बजे" -----

DAY_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DAY_EN_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_HI = ["सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि"]
DAY_HI_FULL = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]


def _days_text(days: list[int], hi: bool) -> str:
    """ISO days (1 = Monday) as words: every day, one day in full, runs of three or more as "Mon–Sat"."""
    days = sorted(set(days))
    if days == list(range(1, 8)):
        return "हर दिन" if hi else "Daily"
    if len(days) == 1:
        return (DAY_HI_FULL if hi else DAY_EN_FULL)[days[0] - 1]
    short = DAY_HI if hi else DAY_EN
    runs: list[list[int]] = []
    for d in days:
        if runs and d == runs[-1][-1] + 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    parts: list[str] = []
    for run in runs:
        if len(run) >= 3:
            parts.append(f"{short[run[0] - 1]}–{short[run[-1] - 1]}")
        else:
            parts.extend(short[d - 1] for d in run)
    return ", ".join(parts)


def _hm(clock: str) -> tuple[int, int]:
    h, m = clock.split(":")
    return int(h), int(m)


def _clock_en(clock: str, meridiem: bool = True) -> str:
    h, m = _hm(clock)
    h12 = h % 12 or 12
    text = f"{h12}:{m:02d}" if m else f"{h12}"
    return f"{text} {'AM' if h < 12 else 'PM'}" if meridiem else text


def _period_hi(h: int) -> str:
    return "सुबह" if 4 <= h < 12 else "दोपहर" if 12 <= h < 16 else "शाम" if 16 <= h < 19 else "रात"


def _clock_hi(clock: str) -> tuple[str, str]:
    h, m = _hm(clock)
    h12 = h % 12 or 12
    return _period_hi(h), f"{h12}:{m:02d}" if m else f"{h12}"


def time_range(start: str, end: str, hi: bool) -> str:
    """ "9 AM–1 PM", "2–3 PM"; "सुबह 9 से दोपहर 1 बजे", "दोपहर 2 से 3 बजे"."""
    if hi:
        (p1, t1), (p2, t2) = _clock_hi(start), _clock_hi(end)
        return f"{p1} {t1} से {t2} बजे" if p1 == p2 else f"{p1} {t1} से {p2} {t2} बजे"
    same = (_hm(start)[0] < 12) == (_hm(end)[0] < 12)
    return f"{_clock_en(start, meridiem=not same)}–{_clock_en(end)}"


def schedule_text(times: list[Json], hi: bool) -> str:
    """A service's days and times as words; empty when the list gives none ("call to ask")."""
    parts: list[str] = []
    for t in times:
        if t.get("allDay"):
            parts.append("24 घंटे, हर दिन" if hi else "24 hours, every day")
            continue
        when = time_range(t["from"], t["to"], hi)
        days = t.get("days")
        if not days:
            parts.append(when)
        else:
            parts.append(f"{_days_text(days, hi)}, {when}" if hi else f"{_days_text(days, hi)} {when}")
    return " · ".join(parts)


class DirectionsAnswers:
    def __init__(self, service: DirectionsService, data_dir: Path = DATA_DIR) -> None:
        self.service = service
        lines = data_dir / "route_lines.json"
        self.lines: dict[str, Json] = json.loads(lines.read_text(encoding="utf-8"))["lines"] if lines.exists() else {}
        ids = data_dir / "pmjay_ids.json"
        # The backend's hospital list uses PM-JAY ids (HOSP6G...): the app matches its cards with these.
        self.pmjay_ids: dict[str, str] = json.loads(ids.read_text(encoding="utf-8")) if ids.exists() else {}
        services = data_dir / "services.json"
        # Which services each centre offers, and when: only Dr. Garima's list for the pilot area (received 23 Dec
        # 2026; facility-geocoding/scripts/build_services_from_field_list.py). A centre she does not list offers
        # nothing in the app: no guess from the IPHS standard (Harish, 23 Dec: "act on what she gives").
        catalogue: Json = json.loads(services.read_text(encoding="utf-8")) if services.exists() else {}
        self.services: list[Json] = list(catalogue.get("services", []))
        self.listed: dict[str, Json] = dict(catalogue.get("facilities", {}))
        self.service_note = {"hi": catalogue.get("noteHi", ""), "en": catalogue.get("noteEn", "")}
        # Her spelling is the one shown ("Sub-centre Nariyala"); the census spelling stays as a second name, so a
        # patient who types or says either one still finds it.
        for fid, entry in self.listed.items():
            f = service.facilities.get(fid)
            if f is None or not entry.get("name") or f["name"] == entry["name"]:
                continue
            f["aliases"] = [*f.get("aliases", []), f["name"]]
            f["name"] = entry["name"]
        # The patient's own sub-centre and its PHC, from the villages each sub-centre serves (her list).
        self.home_centres: dict[str, list[str]] = {}
        for fid, entry in self.listed.items():
            for code in entry.get("villageCodes", []):
                self.home_centres.setdefault(code, [fid, *([entry["under"]] if entry.get("under") else [])])

    def facility_services(self, f: Json) -> list[str]:
        """The service ids a centre offers, from Dr. Garima's list; none for a centre she does not list."""
        listed = self.listed.get(f["id"])
        if listed is None:
            return []
        return list(dict.fromkeys(o["service"] for o in listed["offers"]))

    def offers(self, f: Json) -> list[Json]:
        """Each service of the centre with its days and times, and the same as words ("Mon–Sat 9 AM–1 PM")."""
        listed = self.listed.get(f["id"])
        if listed is None:
            return []
        return [
            {
                "service": o["service"],
                "en": o["en"],
                "hi": o["hi"],
                "times": o["times"],
                "whenEn": schedule_text(o["times"], hi=False),
                "whenHi": schedule_text(o["times"], hi=True),
            }
            for o in listed["offers"]
        ]

    def service_catalogue(self) -> Json:
        return {
            "services": [
                {"id": s["id"], "hi": s["hi"], "en": s["en"], "top": bool(s.get("top"))} for s in self.services
            ],
            "serviceNote": self.service_note,
        }

    # ----- villages -----

    def villages(self, query: str, limit: int = 6) -> Json:
        status, sure, _, _ = self.service.village_from_name(query)
        matches = self.service.village_matches(query, limit=limit, min_score=0.72)
        return {
            "status": status,  # sure | maybe | ambiguous | unknown
            "villages": [dict(self.village(v), score=round(s, 2)) for s, v in matches],
            "best": sure["code"] if status == "sure" and sure else None,
        }

    @staticmethod
    def village(v: Json) -> Json:
        return {
            "code": v["code"],
            "name": v["name"],
            "nameHi": v["name_hi"] or v["name"],
            "block": v["block"],
            "pilot": bool(v.get("pilot")),
        }

    # ----- the village the phone is in -----

    ROUGH_M = 1500.0  # a position less exact than this (Android's "approximate") cannot tell villages apart
    NEAR_KM = 1.5  # outside every boundary: a village centre this close still counts (48 villages have no boundary)

    def locate(self, lat: float, lon: float, accuracy: float | None = None) -> Json:
        """The village at the phone's position (rounded to about 100 m first), for distances by road from it.
        "rough": the phone's position is too inexact; "outside": not in or near a village we cover."""
        if accuracy is not None and accuracy > self.ROUGH_M:
            return {"status": "rough", "village": None}
        lat, lon = round(lat, 3), round(lon, 3)
        v, how, _, others = self.service.village_from_gps(lat, lon, accuracy)
        inside = how == "phone GPS inside the village boundary"
        if v is None or not (inside or _km(lat, lon, v["lat"], v["lon"]) <= self.NEAR_KM):
            return {"status": "outside", "village": None}  # e.g. in the city: distances stay from the phone itself
        return {
            "status": "ok",
            "village": self.village(v),
            "inside": inside,
            "others": [self.village(self.service.villages[c]) for c in others if c in self.service.villages][:3],
        }

    # ----- nearby centres -----

    def nearby(self, village_code: str) -> Json:
        s = self.service
        village = s.villages.get(str(village_code))
        if village is None:
            return {"status": "unknown_village", "village": None, "facilities": []}
        routes = s.routes.get(village.get("route_code") or village["code"], {})
        rows: list[tuple[float, float, Json]] = []
        for f in s.facilities.values():
            if not (f["general_public"] or f.get("pmjay") == "Yes"):
                continue
            if f["id"] in routes:
                km, car_min = routes[f["id"]]
            elif f["home_village"] == village["code"]:
                km, car_min = 0.0, 0.0
            else:
                continue
            mode, minutes = s.travel(village, f, km, car_min)
            row = {
                **self.facility(f),
                **self.trip(km, mode, minutes),
                "hasLine": f"{village['code']}|{f['id']}" in self.lines,
            }
            rows.append((car_min, km, row))
        # By the time by auto the patient is told (rounded to 5 minutes), then by km: two centres both "50 minutes" are
        # listed shorter first, so the list never shows 19.6 km above 19.1 km (18 Dec phone test, Mohna, X-ray).
        rows.sort(key=lambda r: (_round5(r[0] * AUTO_FACTOR), r[1]))
        here = {"lat": village["lat"], "lon": village["lon"]} if village["lat"] is not None else None
        shown = {r[2]["id"] for r in rows}
        return {
            "status": "ok",
            "village": self.village(village),
            "villagePoint": here,  # where the map starts when the phone's own position is not shown
            "facilities": [r[2] for r in rows],
            # The village's own sub-centre and its PHC (Dr. Garima's list), when the village is on it.
            "homeCentres": [fid for fid in self.home_centres.get(village["code"], []) if fid in shown],
            **self.service_catalogue(),
        }

    def facility(self, f: Json) -> Json:
        located = f["lat"] is not None and f["lon"] is not None
        return {
            "id": f["id"],
            "pmjayId": self.pmjay_ids.get(f["id"]),
            "name": f["name"],
            "nameHi": f["name_hi"] or f["name"],
            "level": f["level"],
            "kindHi": KIND_HI.get(f["level"], ""),
            "ownership": "PUBLIC" if f["ownership"] == "Public" else "PRIVATE",
            "pmjay": f.get("pmjay") == "Yes",
            "phone": f["phone"] or None,
            "pointConfidence": f["confidence"],
            # The facility's own point, for the map and "open in Google Maps" (public data, never the patient's).
            # approximate: only an OpenStreetMap or gate point (A, B) is the building itself; C and D are estimates.
            "point": {"lat": f["lat"], "lon": f["lon"], "approximate": f["confidence"] not in ("A", "B")}
            if located
            else None,
            "services": self.facility_services(f),
            **self.listed_details(f),
        }

    def listed_details(self, f: Json) -> Json:
        """For a centre on Dr. Garima's list: its services with days and times, its tests, other facts (ambulance),
        the villages a sub-centre serves and the PHC above it. Nothing for any other centre."""
        listed = self.listed.get(f["id"])
        if listed is None:
            return {}
        return {
            "aliases": list(f.get("aliases", [])),
            "offers": self.offers(f),
            "tests": listed.get("tests", []),
            "facts": listed.get("facts", []),
            "villagesServed": listed.get("villages", []),
            "under": listed.get("under"),
        }

    @staticmethod
    def trip(km: float, mode: str, minutes: int | None) -> Json:
        if mode == "in_village" or minutes is None:
            time_hi, time_en = "गाँव में ही", "in your village"
        elif mode == "walk":
            time_hi, time_en = f"पैदल {minutes_hi(minutes)}", f"{minutes_en(minutes)} on foot"
        else:
            time_hi, time_en = f"ऑटो से {minutes_hi(minutes)}", f"{minutes_en(minutes)} by auto"
        return {
            "roadKm": round(km, 1),
            "minutes": minutes,
            "mode": mode,
            "distanceHi": f"{km_hi(km)} किमी" if km >= 0.3 else "पास में",
            "distanceEn": f"{km:.1f} km",
            "timeHi": time_hi,
            "timeEn": time_en,
        }

    # ----- one answer -----

    def directions(
        self,
        need: str = "routine",
        village_code: str | None = None,
        village_text: str | None = None,
        gps: Json | None = None,
        facility_id: str | None = None,
        include_private: bool = False,
    ) -> Json:
        if need not in NEEDS:
            return {"status": "bad_request", "error": f"need must be one of {sorted(NEEDS)}"}
        lat = lon = accuracy = None
        if gps:
            lat, lon, accuracy = gps.get("lat"), gps.get("lon"), gps.get("accuracy")
        a = self.service.directions(
            need=need,
            village_text=village_text,
            lat=lat,
            lon=lon,
            accuracy_m=accuracy,
            include_private=include_private,
            village_code=village_code,
            facility_id=facility_id,
        )
        s = self.service
        out: Json = {
            "status": a.status,
            "need": need,
            "confidence": a.confidence,
            "reasons": a.reasons,
            "textHi": a.text_hi,
            "textEn": a.text_en,
            "speakHi": spoken(a.text_hi, "hi"),
            "speakEn": spoken(a.text_en, "en"),
            "emergency": need == "emergency",
            "village": self.village(s.villages[a.village["code"]]) if a.village else None,
        }
        if a.status == "ask":
            out.update(questionHi=a.question_hi, choices=[self.village(s.villages[c["code"]]) for c in a.choices])
        if a.status != "ok" or a.facility is None or a.village is None or a.road_km is None:
            return out
        f = s.facilities[a.facility["id"]]
        village = s.villages[a.village["code"]]
        origin = s.villages.get(village.get("route_code") or village["code"]) or village
        line = self.lines.get(f"{village['code']}|{f['id']}", {}).get("line", [])
        unsure = f["confidence"] in ("D", "-")
        alternatives = []
        for x in a.alternatives:
            g = s.facilities[x["id"]]
            alternatives.append(
                {**self.facility(g), **self.trip(x["road_km"], *s.travel(village, g, x["road_km"], x["car_minutes"]))}
            )
        out.update(
            facility=self.facility(f),
            **self.trip(a.road_km, a.mode, a.minutes),
            steps=self._steps(origin, f, a),
            note=NOTE_DOUBTFUL if f.get("doubtful") else NOTE_UNSURE if unsure else None,
            start={"lat": origin["lat"], "lon": origin["lon"], "nameHi": origin["name_hi"] or origin["name"]}
            if origin.get("lat") is not None
            else None,
            end={"lat": f["lat"], "lon": f["lon"], "approximate": unsure} if f["lat"] is not None else None,
            routeLine=line,
            alternatives=alternatives,
        )
        return out

    def _steps(self, origin: Json, f: Json, a: Answer) -> list[Json]:
        """At most five short steps, each one thing to look for. Every word comes from our data."""
        o_hi, o_en = origin["name_hi"] or origin["name"], origin["name"]
        f_hi = f["name_hi"] or f["name"]
        steps: list[Json] = []
        if a.mode == "in_village":
            return [{"kind": "arrive", "hi": f"{f_hi} आपके गाँव में ही है", "en": f"{f['name']} is in your village"}]
        steps.append({"kind": "start", "hi": f"{o_hi} से निकलें", "en": f"Start from {o_en}"})
        hint: dict[str, Any] = a.route or {}
        if hint.get("via_hi"):
            steps.append(
                {"kind": "via", "hi": f"{_join_hi(hint['via_hi'])} होते हुए जाएँ", "en": f"Go via {_join_en(hint['via'])}"}
            )
        if hint.get("main_road_hi"):
            steps.append(
                {"kind": "road", "hi": f"ज़्यादातर {hint['main_road_hi']} से", "en": f"Mostly on {hint['main_road']}"}
            )
        crossings = dict.fromkeys(zip(hint.get("crossings_hi", []), hint.get("crossings", []), strict=False))
        for hi, en in list(crossings)[:2]:
            kind = "rail" if "रेलवे" in hi else "canal"
            steps.append({"kind": kind, "hi": f"{hi} पार करें", "en": f"Cross {en}"})
        if a.mode == "auto" and len(steps) == 1 and origin.get("lat") is not None and f["lat"] is not None:
            # No village, crossing or named road on the way (Mohna -> Chhainsa is one straight road): still say
            # which way, towards the centre's village.
            d_hi, d_en = _compass(origin["lat"], origin["lon"], f["lat"], f["lon"])
            to = self.service.villages.get(f.get("home_village") or "")
            if to and to["code"] != origin["code"]:
                steps.append(
                    {
                        "kind": "road",
                        "hi": f"{to['name_hi'] or to['name']} की ओर जाएँ ({d_hi} दिशा)",
                        "en": f"Head {d_en} towards {to['name']}",
                    }
                )
            else:
                steps.append({"kind": "road", "hi": f"{d_hi} दिशा में जाएँ", "en": f"Head {d_en}"})
        if a.mode == "walk" and a.minutes is not None:
            steps.append(
                {
                    "kind": "walk",
                    "hi": f"पैदल लगभग {minutes_hi(a.minutes)}",
                    "en": f"About {minutes_en(a.minutes)} on foot",
                }
            )
        steps = steps[: MAX_STEPS - 1]
        lm = a.landmark
        if lm and lm.get("status") != "candidate":
            rel = lm.get("relation_hi") or "के पास"
            said = "पते के अनुसार " if lm["status"] == "address" else ""
            steps.append(
                {
                    "kind": "arrive",
                    "hi": f"{said}{lm['label_hi']} {rel}",
                    "en": lm.get("quote") or f"Near {lm['label_hi']}",
                    "source": lm["status"],
                }
            )
            return steps
        home = self.service.villages.get(f.get("home_village") or "")
        if home and f["confidence"] in ("D", "-") and home["code"] != origin["code"]:
            # We only know its village: say what to ask for there.
            steps.append(
                {
                    "kind": "arrive",
                    "hi": f"{home['name_hi'] or home['name']} पहुँचकर {KIND_HI.get(f['level'], 'स्वास्थ्य केंद्र')} पूछें",
                    "en": f"Reach {home['name']} and ask for the {KIND_EN.get(f['level'], 'health centre')}",
                }
            )
        else:
            steps.append({"kind": "arrive", "hi": f"{f_hi} पहुँचें", "en": f"Reach {f['name']}"})
        return steps
