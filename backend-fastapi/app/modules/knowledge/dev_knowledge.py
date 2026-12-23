"""Synthetic development knowledge, used when KNOWLEDGE_RAG_ENABLED is not "true".

Ported from src/knowledge/services/development-knowledge.service.ts.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

from app.core.jstext import js_trim

logger = logging.getLogger("DevelopmentKnowledgeService")

SYNTHETIC_FIXTURES: list[dict[str, Any]] = [
    {
        "documentId": "dev-doc-diabetes",
        "version": "1.0",
        "title": "Diabetes Overview & Health Guide",
        "source": "National Health Portal Guide",
        "domain": "disease",
        "category": "clinical_guidelines",
        "language": "hi",
        "keywords": ["diabetes", "डायबिटीज", "मधुमेह", "sugar", "शुगर", "glucose"],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] डायबिटीज (मधुमेह) एक पुरानी स्थिति है जहां शरीर रक्त शर्करा (ग्लूकोज) को "
        "प्रभावी ढंग से संसाधित नहीं कर पाता है। मुख्य प्रकारों में टाइप 1 और टाइप 2 डायबिटीज शामिल हैं। नियमित व्यायाम, "
        "संतुलित आहार, और समय पर दवाएं इसे नियंत्रित रखने में मदद करती हैं।",
    },
    {
        "documentId": "dev-doc-hba1c",
        "version": "1.0",
        "title": "HbA1c Laboratory Test Explanation",
        "source": "Clinical Diagnostic Guidelines 2026",
        "domain": "laboratory",
        "category": "diagnostic_education",
        "language": "hi",
        "keywords": ["hba1c", "hb a1c", "एचबीए1सी", "lab", "report", "रिपोर्ट", "test"],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] HbA1c (ग्लाइकेटेड हीमोग्लोबिन) परीक्षण पिछले 2 से 3 महीनों के औसत रक्त शर्करा "
        "(ब्लड शुगर) स्तर को मापता है। सामान्य स्तर 5.7% से कम होता है; 5.7% से 6.4% प्री-डायबिटीज दर्शाता है, और 6.5% या "
        "उससे अधिक डायबिटीज का संकेत देता है।",
    },
    {
        "documentId": "dev-doc-hypertension",
        "version": "1.0",
        "title": "Hypertension Management Guidelines",
        "source": "Indian Medical Practice Standards",
        "domain": "disease",
        "category": "clinical_guidelines",
        "language": "hi",
        "keywords": ["hypertension", "blood pressure", "bp", "हाई बीपी", "उच्च रक्तचाप"],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] उच्च रक्तचाप (हाइपरटेंशन) तब होता है जब धमनियों में रक्त का दबाव लगातार अधिक "
        "रहता है। सामान्य बीपी 120/80 mmHg होता है। नमक का सेवन कम करना, तनाव प्रबंधन और नियमित जांच बीपी नियंत्रण में सहायक "
        "हैं।",
    },
    {
        "documentId": "dev-doc-metformin",
        "version": "1.0",
        "title": "Metformin Medication Patient Information",
        "source": "National Formulary Education",
        "domain": "medication",
        "category": "medication_education",
        "language": "hi",
        "keywords": ["metformin", "मेटफॉर्मिन", "medicine", "दवा", "tablet", "गोली"],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] मेटफॉर्मिन टाइप 2 डायबिटीज के इलाज में व्यापक रूप से इस्तेमाल की जाने वाली दवा "
        "है। यह यकृत द्वारा उत्पादित ग्लूकोज की मात्रा को कम करती है और इंसुलिन संवेदनशीलता में सुधार करती है। इसे आमतौर पर "
        "भोजन के साथ लिया जाता है।",
    },
    {
        "documentId": "dev-doc-pmjay",
        "version": "1.0",
        "title": "Ayushman Bharat PM-JAY Scheme Guide",
        "source": "National Health Authority (NHA)",
        "domain": "government_schemes",
        "category": "ayushman_bharat",
        "language": "hi",
        "keywords": [
            "pmjay",
            "pm-jay",
            "ayushman",
            "आयुष्मान",
            "scheme",
            "योजना",
            "card",
            "कार्ड",
            "5 lakh",
            "५ लाख",
        ],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] आयुष्मान भारत प्रधानमंत्री जन आरोग्य योजना (PM-JAY) पात्र परिवारों को प्रति वर्ष "
        "प्रति परिवार ₹5 लाख तक का मुफ्त द्वितीयक और तृतीयक अस्पताल में इलाज की सुरक्षा प्रदान करती है। इसमें कैशलैश और "
        "पेपरलेस अस्पताल में भर्ती शामिल है।",
    },
    {
        "documentId": "dev-doc-facilities",
        "version": "1.0",
        "title": "Primary Healthcare Facilities Directory (PHC/CHC)",
        "source": "Ministry of Health & Family Welfare",
        "domain": "healthcare_facilities",
        "category": "clinics",
        "language": "hi",
        "keywords": ["phc", "chc", "hospital", "अस्पताल", "clinic", "क्लिनिक", "facility", "सुविधा", "doctor"],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] प्राथमिक स्वास्थ्य केंद्र (PHC) और सामुदायिक स्वास्थ्य केंद्र (CHC) ग्रामीण और "
        "शहरी क्षेत्रों में प्राथमिक और आपातकालीन चिकित्सा सेवाएं प्रदान करते हैं। इनमें मुफ्त टीकाकरण, मातृ एवं शिशु स्वास्थ्य "
        "देखभाल, और आवश्यक दवाएं उपलब्ध हैं।",
    },
    {
        "documentId": "dev-doc-referral",
        "version": "1.0",
        "title": "Clinical Referral Pathways & Emergency Care Protocols",
        "source": "Indian Referral Health Standards",
        "domain": "referral_protocols",
        "category": "referral_protocols",
        "language": "hi",
        "keywords": [
            "referral",
            "refer",
            "रिफर",
            "pathway",
            "tertiary",
            "district hospital",
            "जिला अस्पताल",
            "emergency",
        ],
        "content": "[SYNTHETIC-DEV-KNOWLEDGE] यदि किसी मरीज को विशेष उपचार या सर्जरी की आवश्यकता होती है, तो PHC/CHC "
        "चिकित्सक द्वारा मरीज को जिला अस्पताल या मेडिकल कॉलेज (तृतीयक केंद्र) के लिए रेफरल पर्ची जारी की जाती है। आपातकालीन मामलों में "
        "एम्बुलेंस (108) सहायता उपलब्ध है।",
    },
]


def js_slice_end(length: int, end: float) -> int:
    """The `end` argument of Array.prototype.slice(0, end) as a Python index (ToIntegerOrInfinity, then clamp)."""
    if math.isnan(end):
        return 0
    if math.isinf(end):
        return length if end > 0 else 0
    n = int(end)  # truncates toward zero, as ToIntegerOrInfinity does
    return max(length + n, 0) if n < 0 else min(n, length)


def format_knowledge_prompt(chunks: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[KNOWLEDGE SOURCE]\nTitle: {c['title']}\nSource: {c['source']} (v{c['documentVersion']})\n"
        f"Domain: {c['domain']}\nContent:\n{c['content']}\n[/KNOWLEDGE SOURCE]"
        for c in chunks
    )


def source_citations(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Array.from(new Set(documentIds)).map(first chunk of that document → {title, source, version, domain})."""
    seen: dict[Any, dict[str, Any]] = {}
    for c in chunks:
        if c["documentId"] not in seen:
            seen[c["documentId"]] = {
                "title": c["title"],
                "source": c["source"],
                "version": c["documentVersion"],
                "domain": c["domain"],
            }
    return list(seen.values())


# ported from src/knowledge/services/development-knowledge.service.ts
async def health_check() -> bool:
    return True


async def retrieve(query: str | None = "", options: dict[str, Any] | None = None) -> dict[str, Any]:
    """`options` uses the old camelCase KnowledgeRetrievalOptions keys (absent key = undefined)."""
    start = time.time()
    opts = options or {}
    q_lower = js_trim((query or opts.get("query") or "").lower())
    target_domain = opts.get("domain")
    max_results = opts.get("maxResults")
    if not max_results or (isinstance(max_results, float) and math.isnan(max_results)):
        max_results = 5

    logger.info(
        '[DevelopmentKnowledgeService] Searching synthetic knowledge query="%s" domain="%s"',
        q_lower,
        target_domain or "ALL",
    )

    matches = [
        f
        for f in SYNTHETIC_FIXTURES
        if not (
            target_domain
            and f["domain"] != target_domain
            # Allow domain mapping override if explicitly targeted
            and target_domain != "general"
            and target_domain != "preventive_health"
        )
    ]
    if q_lower:
        matches = [f for f in matches if any(kw in q_lower or q_lower in kw for kw in f["keywords"])]
    if not matches and q_lower:
        # Fallback: general diabetes knowledge if a query was given but no keyword matched.
        matches = [SYNTHETIC_FIXTURES[0]]

    matched_chunks = [
        {
            "chunkId": f"dev-chunk-{m['documentId']}-{idx}",
            "documentId": m["documentId"],
            "documentVersion": m["version"],
            "title": m["title"],
            "content": m["content"],
            "source": m["source"],
            "language": m["language"],
            "domain": m["domain"],
            "category": m["category"],
            "relevanceScore": max(0.75, 0.95 - idx * 0.05),
        }
        for idx, m in enumerate(matches[: js_slice_end(len(matches), float(max_results))])
    ]
    return {
        "matchedChunks": matched_chunks,
        "sources": source_citations(matched_chunks),
        "formattedKnowledgePrompt": format_knowledge_prompt(matched_chunks),
        "retrievedCount": len(matched_chunks),
        "intent": opts.get("intent") or "GENERAL_HEALTH_QUERY",
        "providerType": "development_fixtures",
        "latencyMs": int(time.time() * 1000) - int(start * 1000),
    }
