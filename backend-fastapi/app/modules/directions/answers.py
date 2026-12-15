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
from pathlib import Path
from typing import Any

from app.modules.directions.service import (
    DATA_DIR,
    NEEDS,
    Answer,
    DirectionsService,
    Json,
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


def _join_hi(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " और " + names[-1]


def _join_en(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


class DirectionsAnswers:
    def __init__(self, service: DirectionsService, data_dir: Path = DATA_DIR) -> None:
        self.service = service
        lines = data_dir / "route_lines.json"
        self.lines: dict[str, Json] = json.loads(lines.read_text(encoding="utf-8"))["lines"] if lines.exists() else {}
        ids = data_dir / "pmjay_ids.json"
        # The backend's hospital list uses PM-JAY ids (HOSP6G...): the app matches its cards with these.
        self.pmjay_ids: dict[str, str] = json.loads(ids.read_text(encoding="utf-8")) if ids.exists() else {}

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
        rows.sort(key=lambda r: (r[0], r[1]))
        return {"status": "ok", "village": self.village(village), "facilities": [r[2] for r in rows]}

    def facility(self, f: Json) -> Json:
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
