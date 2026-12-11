"""All parity scenarios, in port order (docs/migration-guide.md §6)."""

from parity.scenarios import g1_core, g2_directory, g3_medications, g4_documents, g5_knowledge, g6_chat, g7_rest

ALL = [
    *g1_core.SCENARIOS,
    *g2_directory.SCENARIOS,
    *g3_medications.SCENARIOS,
    *g4_documents.SCENARIOS,
    *g5_knowledge.SCENARIOS,
    *g6_chat.SCENARIOS,
    *g7_rest.SCENARIOS,
]
