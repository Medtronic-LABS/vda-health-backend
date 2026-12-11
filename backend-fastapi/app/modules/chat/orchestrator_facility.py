"""Facility answers from AiOrchestratorService (TS lines 1230-1720): directoryFacilityResults, facilityContent and
iphs2022Evidence, ported line by line. Patient texts verbatim; pinned by differential tests against the old class.

Search results may hold ORM rows (app.modules.facilities.search) or plain dicts; both are read through camelCase
JSON views, exactly the property names the TS code reads.
"""

from __future__ import annotations

from typing import Any

from app.core.db import row_json
from app.core.jsjson import UNDEFINED, _js_number, js_stringify
from app.core.jsregex import js_re, js_test
from app.core.jstext import js_str, js_trim
from app.modules.chat.orchestrator_support import GOVERNMENT_LIST_LIMIT, SERVICE_NAMES_HI
from app.modules.knowledge.retrieval import iphs_service_term_pattern


def _view(obj: Any) -> dict[str, Any] | None:
    if obj is None or obj is UNDEFINED:
        return None
    return obj if isinstance(obj, dict) else row_json(obj)


def _num(value: Any) -> str:
    return _js_number(value) if isinstance(value, int | float) and not isinstance(value, bool) else str(value)


def directory_facility_results(entries: list[dict[str, Any]], source: dict[str, str] | None) -> list[dict[str, Any]]:
    """Adapts the read-only NHA pilot directory to the facility result shape (transient, never persisted)."""
    out = []
    for e in entries:
        level = e.get("iphsLevel")
        referral = (
            "DISTRICT" if level == "DH"
            else "SECONDARY" if level in ("CHC", "SDH")
            else "UNKNOWN" if level == "UNKNOWN"
            else "PRIMARY"
        )  # fmt: skip
        out.append(
            {
                "facility": {
                    "id": f"directory:{e['facilityId']}",
                    "tenantId": "",
                    "facilityId": e["facilityId"],
                    "name": e["name"],
                    "state": e["state"],
                    "district": e["district"],
                    "city": e.get("city", UNDEFINED),
                    "address": e.get("address", UNDEFINED),
                    "contactNumber": e.get("contact", UNDEFINED),
                    "hospitalType": "Government" if e.get("ownership") == "GOVERNMENT" else "Private",
                    "pmjayStatus": js_test(r"^pm-?jay$", "i", e.get("scheme") or ""),
                    "latitude": None if e.get("latitude") is None else _num(e["latitude"]),
                    "longitude": None if e.get("longitude") is None else _num(e["longitude"]),
                    "specialityCodes": [],
                    "sourceDocumentId": None,
                    "sourceVersion": (source or {}).get("version") or "Unknown",
                    "sourceUrl": None,
                    "active": True,
                },
                "schemes": [e["scheme"]] if e.get("scheme") else [],
                "iphsOverlay": {
                    "tenantId": "",
                    "facilityId": f"directory:{e['facilityId']}",
                    "state": js_re(r"\s+", "g").sub("_", e["state"].upper()),
                    "iphsLevel": level,
                    "iphsClassification": "CHC_NOT_SUBCLASSIFIED" if level == "CHC" else level,
                    "iphsServices": {"status": "NOT_VERIFIED", "services": []},
                    "emergencyCapability": "UNKNOWN",
                    "referralLevel": referral,
                    "iphsSource": (source or {}).get("source") or "NHA PM-JAY facility directory",
                    "iphsVerified": False,
                    "classificationBasis": f"sourceDirectory.iphsLevel:{level}",
                    "active": True,
                },
                "demoCapabilities": [],
                "distanceKm": None,
                "travelTimeMinutes": None,
            }
        )
    return out


def _lc(value: str) -> str:
    return js_trim(value).lower()


def facility_content(
    results: list[dict[str, Any]],
    location: dict[str, Any],
    language: str,
    scheme: str | None = None,
    emergency: bool = False,
    service_context: dict[str, Any] | None = None,
    government_list: bool = False,
) -> dict[str, Any]:
    rows = [{**r, "facility": _view(r["facility"]) or {}, "iphsOverlay": _view(r.get("iphsOverlay"))} for r in results]
    scope = location.get("locality") or location.get("district") or location.get("city") or location.get("state")
    matched_values = {_lc(v) for v in (service_context or {}).get("matchedSourceValues", [])}

    def demo_match(cap: dict[str, Any]) -> bool:
        return _lc(cap["serviceCode"]) in matched_values or _lc(cap["serviceName"]) in matched_values

    matched_demo_caps = [c for r in rows for c in r["demoCapabilities"] if demo_match(c)]
    demo_ids = {r["facility"].get("id") for r in rows if any(demo_match(c) for c in r["demoCapabilities"])}
    source_ids = {
        r["facility"].get("id")
        for r in rows
        if any(
            isinstance(v, str) and _lc(v) in matched_values
            for v in [*(r["facility"].get("supportedServices") or []), *(r["facility"].get("specialityCodes") or [])]
        )
    }
    uses_demo = len(demo_ids) > 0
    has_source_evidence = len(source_ids) > 0
    mixed = (0 < len(source_ids) < len(rows)) or (0 < len(demo_ids) < len(rows))
    unmatched = len(
        [r for r in rows if r["facility"].get("id") not in source_ids and r["facility"].get("id") not in demo_ids]
    )
    has_level = len((service_context or {}).get("appropriateIphsLevels") or []) > 0
    hi = language.startswith("hi")
    place = scope or ("आपके इलाके" if hi else "your area")
    requested = (service_context or {}).get("requestedService")
    service = (SERVICE_NAMES_HI.get(_lc(requested)) or requested) if hi and requested else requested
    call_first = "जाने से पहले अस्पताल को फ़ोन करके पूछ लें।" if hi else "Please call the hospital before you go."
    not_sure = (
        f"अभी {service} होता है या नहीं, यह पक्का नहीं है।" if hi else f"I do not know if they offer {service} right now."
    )
    low_cost = (
        (
            f"आपने कम खर्च पूछा था, इसलिए सरकारी और आयुष्मान योजना वाले अस्पताल पहले दिखाए हैं। {service} का खर्च अस्पताल से पूछ लें।"
            if hi
            else f"You asked for low cost, so government and Ayushman scheme hospitals are shown first. Ask the hospital about the {service} cost."
        )
        if (service_context or {}).get("lowCostPreference")
        else ""
    )
    if service_context:
        if rows:
            if uses_demo and len(demo_ids) == len(rows):
                summary = (
                    f"{place} में {service} के ये नाम सिर्फ़ पायलट की जानकारी हैं, पक्के नहीं। {call_first}"
                    if hi
                    else f"These {service} results in {place} are pilot data only, not confirmed. {call_first}"
                )
            elif mixed:
                parts = [
                    (
                        "कुछ अस्पतालों के रिकॉर्ड में " + f"{service} लिखा है।"
                        if hi
                        else f"Some hospital records list {service}."
                    )
                    if source_ids
                    else "",
                    (
                        "कुछ नाम सिर्फ़ पायलट की जानकारी से हैं, पक्के नहीं।"
                        if hi
                        else "Some names come only from pilot data and are not confirmed."
                    )
                    if demo_ids
                    else "",
                    (
                        f"सरकारी मानकों के अनुसार, बाकी अस्पतालों में {service} की सुविधा मिल सकती है।"
                        if hi
                        else f"As per government standards, the others may offer {service}."
                    )
                    if unmatched
                    else "",
                    not_sure,
                    call_first,
                    low_cost,
                ]
                summary = " ".join(p for p in parts if p)
            elif has_source_evidence:
                summary = (
                    f"{place} में इन अस्पतालों के रिकॉर्ड में {service} लिखा है। {call_first}"
                    if hi
                    else f"Records for these hospitals in {place} list {service}. {call_first}"
                )
            elif has_level:
                first = (
                    f"सरकारी मानकों के अनुसार, {place} के इन अस्पतालों में {service} की सुविधा मिल सकती है। कृपया जाने से पहले सुविधा उपलब्ध होने की पुष्टि कर लें।"
                    if hi
                    else f"As per government standards, these hospitals in {place} may offer {service}. Please confirm {service} is available before you go."
                )
                summary = " ".join(p for p in (first, low_cost) if p)
            else:
                summary = " ".join(
                    [
                        f"{place} में ये अस्पताल आपके पास हैं।" if hi else f"These hospitals are near you in {place}.",
                        not_sure,
                        call_first,
                    ]
                )
        elif service_context.get("iphsEvidenceStatus") == "UNAVAILABLE":
            summary = (
                "अभी अस्पतालों की जानकारी नहीं मिल पाई। कृपया थोड़ी देर बाद दोबारा कोशिश करें।"
                if hi
                else "I could not get hospital information right now. Please try again in a little while."
            )
        elif has_level:
            summary = (
                f"{place} में {service} के लिए सही अस्पताल नहीं मिला। आप पास का कोई दूसरा ज़िला बता सकते हैं।"
                if hi
                else f"I could not find the right hospital for {service} in {place}. You can tell me another nearby district."
            )
        else:
            summary = (
                f"{place} में {service} की जानकारी नहीं मिली। जाने से पहले पास के अस्पताल से पूछ लें।"
                if hi
                else f"I could not find {service} information for {place}. Please ask a nearby hospital before you go."
            )
    elif rows:
        if government_list:
            summary = (
                f"{place} के ये सरकारी अस्पताल और स्वास्थ्य केंद्र पास में हैं। पूरी सूची 'अस्पताल व योजनाएं' में देखें।"
                if hi
                else f"These government hospitals and health centres are near you in {place}. See the full list under 'Hospitals & Schemes'."
            )
        else:
            summary = (
                f"{place} में ये अस्पताल हैं। योजना से इलाज मिलेगा या नहीं, यह अस्पताल में पूछना होगा।"
                if hi
                else f"These hospitals are in {place}. Ask the hospital whether your scheme covers your treatment."
            )
    else:
        summary = (
            f"मुझे {place}{f' में {scheme}' if scheme else ''} के लिए कोई अस्पताल नहीं मिला। आप दूसरा ज़िला बता सकते हैं।"
            if hi
            else f"I could not find a hospital for {place}{f' and {scheme}' if scheme else ''}. You can tell me another district."
        )
    emergency_confirmed = any(
        ((r["iphsOverlay"] or {}).get("emergencyCapability") == "SOURCE_REPORTED_CAPABLE")
        or r["facility"].get("emergencyAvailable") is True
        for r in rows
    )
    if emergency and rows:
        tail = (
            (
                "जिन अस्पतालों में इमरजेंसी सुविधा दर्ज है, वे पहले दिखाए हैं।"
                if hi
                else "Hospitals with emergency care in their records are shown first."
            )
            if emergency_confirmed
            else (
                "इन अस्पतालों में इमरजेंसी सुविधा पक्की नहीं है।" if hi else "Emergency care at these hospitals is not confirmed."
            )
        )
        final_summary = f"{summary} {tail}"
    else:
        final_summary = summary
    cards = []
    for r in rows[: GOVERNMENT_LIST_LIMIT if government_list else 3]:
        f = r["facility"]
        government = js_test(r"government|public|goi", "i", f.get("hospitalType") or "")
        if not service_context:
            evidence = None
        elif f.get("id") in demo_ids:
            evidence = "पायलट जानकारी, पक्की नहीं" if hi else "Pilot data, not confirmed"
        elif f.get("id") in source_ids:
            evidence = f"रिकॉर्ड में {service} लिखा है" if hi else f"Records list {service}"
        elif has_level:
            evidence = f"{service} के लिए सही स्तर" if hi else f"Right level for {service}"
        else:
            evidence = "आपके इलाके में" if hi else "Near your area"
        parts = [p for p in (f.get("locality") or f.get("city"), f.get("district"), f.get("state")) if p]
        area = ", ".join(
            p for i, p in enumerate(parts) if next(j for j, o in enumerate(parts) if o.lower() == p.lower()) == i
        )
        subtitle_parts = [
            ("सरकारी अस्पताल" if government else "प्राइवेट अस्पताल")
            if hi
            else ("Government hospital" if government else "Private hospital"),
            *[
                ("आयुष्मान योजना में शामिल" if hi else "Part of Ayushman Bharat (PM-JAY)")
                if js_test(r"^(?:pm-?jay|ayushman_bharat)$", "i", item)
                else item.replace("_", " ")
                for item in r["schemes"]
            ],
            evidence,
            (f"{_num(r['distanceKm'])} km दूर" if hi else f"{_num(r['distanceKm'])} km away")
            if r.get("distanceKm") is not None
            else None,
            (f"{_num(r['travelTimeMinutes'])} मिनट" if hi else f"{_num(r['travelTimeMinutes'])} min")
            if r.get("travelTimeMinutes") is not None
            else None,
            f"{'फ़ोन' if hi else 'Phone'}: {f['contactNumber']}" if f.get("contactNumber") else None,
        ]
        cards.append({"title": f.get("name"), "value": area, "subtitle": "\n".join(p for p in subtitle_parts if p)})

    def facility_result(r: dict[str, Any]) -> dict[str, Any]:
        f, o = r["facility"], r["iphsOverlay"] or {}
        matched_sources: Any = UNDEFINED
        provenance: Any = UNDEFINED
        if service_context:
            candidates = [
                *(f.get("supportedServices") or []),
                *(f.get("specialityCodes") or []),
                *[v for c in r["demoCapabilities"] for v in (c["serviceCode"], c["serviceName"])],
            ]
            matched_sources = [
                v for v in candidates if any(_lc(m) == _lc(v) for m in service_context["matchedSourceValues"])
            ]
            provenance = [
                {
                    k: c.get(k, UNDEFINED)
                    for k in (
                        "facilityId", "state", "district", "areaLocality", "serviceCode", "serviceName",
                        "availability", "sourceType", "source", "verified", "demoOnly", "classificationBasis",
                    )
                }
                for c in r["demoCapabilities"]
                if demo_match(c)
            ]  # fmt: skip
        return {
            "name": f.get("name", UNDEFINED),
            "state": f.get("state", UNDEFINED),
            "district": f.get("district", UNDEFINED),
            "locality": f.get("locality", UNDEFINED),
            "hospitalType": f.get("hospitalType", UNDEFINED),
            "schemes": r["schemes"],
            "specialityCodes": f.get("specialityCodes", UNDEFINED),
            "supportedServices": f.get("supportedServices", UNDEFINED),
            "contactNumber": f.get("contactNumber", UNDEFINED),
            "emergencyAvailable": f.get("emergencyAvailable", UNDEFINED),
            "distanceKm": r.get("distanceKm", UNDEFINED),
            "travelTimeMinutes": r.get("travelTimeMinutes", UNDEFINED),
            "iphsLevel": o.get("iphsLevel") or "UNKNOWN",
            "iphsClassification": o.get("iphsClassification") or "UNKNOWN",
            "iphsServices": o.get("iphsServices") or {"status": "NOT_VERIFIED", "services": []},
            "emergencyCapability": o.get("emergencyCapability") or "UNKNOWN",
            "referralLevel": o.get("referralLevel") or "UNKNOWN",
            "iphsSource": o.get("iphsSource") or None,
            "iphsVerified": o.get("iphsVerified") or False,
            "source": f.get("sourceVersion") or "Structured facility source",
            "matchedSourceServices": matched_sources,
            "demoCapabilityProvenance": provenance,
        }

    if service_context:
        if len(demo_ids) == len(rows) and rows:
            availability: Any = "DEMO_PILOT_NOT_VERIFIED"
        elif len(source_ids) == len(rows) and rows:
            availability = "SOURCE_VERIFIED"
        else:
            availability = "NOT_VERIFIED"
    else:
        availability = UNDEFINED
    demo_sources: dict[str, dict[str, Any]] = {}
    for c in matched_demo_caps:
        demo_sources[f"{c['sourceType']}:{c['source']}"] = {
            "title": "Synthetic facility capability mapping",
            "source": c["source"],
            "version": c["sourceType"],
            "verified": c["verified"],
            "demoOnly": c["demoOnly"],
        }
    return {
        "summary": final_summary,
        language: final_summary,
        "cards": cards,
        "facility_results": [facility_result(r) for r in rows],
        "requestedService": (service_context or {}).get("requestedService", UNDEFINED),
        "serviceAvailability": availability,
        "appropriateIphsLevels": (service_context or {}).get("appropriateIphsLevels", UNDEFINED),
        "iphsEvidenceStatus": (service_context or {}).get("iphsEvidenceStatus", UNDEFINED),
        "knowledge_sources": [
            *[
                {
                    "title": r["facility"].get("name"),
                    "source": "Structured facility source",
                    "version": r["facility"].get("sourceVersion") or "Unknown",
                }
                for r in rows
            ],
            *demo_sources.values(),
            *((service_context or {}).get("iphsSources") or []),
        ],
    }


def iphs2022_evidence(result: dict[str, Any], evidence_terms: list[str] | None = None) -> dict[str, Any]:
    """Keeps facility-level reasoning restricted to governed IPHS 2022 chunks."""
    terms = evidence_terms or []
    kept = []
    for chunk in result["matchedChunks"]:
        provenance = " ".join(
            "" if x is None or x is UNDEFINED else str(x)  # Array.join: null/undefined become ""
            for x in (
                chunk.get("title"),
                chunk.get("source"),
                chunk.get("documentVersion"),
                js_stringify(chunk.get("metadata") or {}),
            )
        )
        if not (js_test(r"IPHS|INDIAN PUBLIC HEALTH STANDARDS", "i", provenance) and js_test(r"2022", "i", provenance)):
            continue
        if terms and not any(
            (pattern := iphs_service_term_pattern(term)) and js_test(pattern, "i", chunk["content"]) for term in terms
        ):
            continue
        kept.append(chunk)
    kept = kept[: 8 if terms else len(result["matchedChunks"])]
    return {
        **result,
        "matchedChunks": kept,
        "retrievedCount": len(kept),
        "sources": [
            s
            for s in result["sources"]
            if any(c.get("title") == s.get("title") and c.get("documentVersion") == s.get("version") for c in kept)
        ],
        "formattedKnowledgePrompt": "\n\n".join(
            f"[IPHS 2022 SOURCE]\nTitle: {js_str(c.get('title'))}\nSource: {js_str(c.get('source'))}\nVersion: "
            f"{js_str(c.get('documentVersion'))}\nContent:\n{c['content']}\n[/IPHS 2022 SOURCE]"
            for c in kept
        ),
    }
