# VDA data model (ERD)

Generated on 26 Nov 2026 from the 28 TypeORM entities in `src/database/entities`. Postgres 16 with pgvector.

**How to read it:**
- **Solid lines** are relations declared in TypeORM (`@ManyToOne` / `@OneToMany` / `@OneToOne`).
- **Dotted lines** are links held as plain id columns, with no foreign key constraint.
- **Tenant id:** every table except `consent_events`, `knowledge_embeddings` and `tenants` itself carries `tenantId`. The tenant lines are left out of the diagram to keep it readable.
- **Patient reference:** `patientRef` points at either a `mobile_users` row (`mobile:<id>`) or a `synthetic_patients` row (`synthetic:<id>`).

```mermaid
erDiagram
    tenants ||--o{ users : has
    tenants ||--o{ mobile_users : has
    tenants ||--o{ sessions : has
    tenants ||--o{ consent_artifacts : has

    consent_artifacts ||--o{ consent_events : logs
    consent_artifacts ||--o{ sessions : governs
    sessions ||--o{ conversation_turns : contains
    sessions ||..o{ clinical_escalations : raises
    conversation_turns ||..o| clinical_escalations : "flagged as"
    sessions ||..o{ prescriptions : "uploaded in"

    mobile_users ||..o{ mobile_refresh_sessions : "signs in with"
    mobile_users ||..o{ mobile_push_devices : registers
    mobile_users ||..o{ prescriptions : patientRef
    synthetic_patients ||..o{ prescriptions : patientRef
    synthetic_patients ||..o{ synthetic_patient_feedback : receives

    prescriptions ||..o{ medications : sourcePrescriptionId
    prescriptions ||..o| prescriptions : supersedes
    prescriptions ||..o{ prescription_push_deliveries : notifies
    mobile_push_devices ||..o{ prescription_push_deliveries : receives
    medications ||..o{ medication_adherence_events : tracks
    mobile_users ||..o{ medical_reports : patientRef
    consent_artifacts ||..o{ medical_reports : "consent for"

    knowledge_documents ||--o{ knowledge_chunks : "split into"
    knowledge_chunks ||--|| knowledge_embeddings : "embedded as"
    knowledge_documents ||..o{ schemes : sourceDocumentId
    knowledge_documents ||..o{ facilities : sourceDocumentId
    facilities ||..o{ facility_schemes : offers
    schemes ||..o{ facility_schemes : "accepted at"
    facilities ||..o| facility_iphs_overlays : "IPHS level"
    facilities ||..o{ facility_demo_capabilities : "demo services"

    tenants {
        uuid id PK
        string name
        string domain
        string status
    }
    users {
        uuid id PK
        uuid tenantId FK
        string externalId
        string role "ADMIN CLINICIAN SYSTEM"
    }
    mobile_users {
        uuid id PK
        uuid tenantId FK
        string phone "unique"
        string pinHash "bcrypt"
        string state
        string district
        string preferredLanguage
    }
    sessions {
        uuid id PK
        uuid tenantId FK
        string subjectAbhaRef
        uuid consentArtifactId FK
        string status
        timestamp idleExpiresAt
        timestamp absoluteExpiresAt
    }
    conversation_turns {
        uuid id PK
        uuid sessionId FK
        int turnNumber
        text inputText
        text outputText
        string intent
        string selectedAgent
        string safetyStatus
        boolean conversationRetentionGranted
    }
    clinical_escalations {
        uuid id PK
        uuid sessionId
        uuid turnId
        string tier
        string status
        string responseReviewerId
    }
    prescriptions {
        uuid id PK
        string patientRef
        string verificationStatus
        string verifiedBy
        string verifierRole
        bytea sourceFile
        int planRevision
    }
    medications {
        uuid id PK
        string patientRef
        uuid sourcePrescriptionId
        string name
        string frequency
        string status
    }
    medication_adherence_events {
        uuid id PK
        uuid medicationId
        string scheduledDate
        string status "TAKEN MISSED SKIPPED UNKNOWN"
        string source
    }
    knowledge_documents {
        uuid id PK
        string title
        string version
        string domain
        string category
        string status
        string checksum
        timestamp reviewDate
    }
    knowledge_chunks {
        uuid id PK
        uuid documentId FK
        string documentVersion
        text content
        string domain
    }
    knowledge_embeddings {
        uuid id PK
        uuid chunkId FK
        vector embedding
        string embeddingModel
    }
    schemes {
        uuid id PK
        string schemeId
        string geographyScope
        string state
        uuid sourceDocumentId
        string sourceVersion
    }
    facilities {
        uuid id PK
        string facilityId
        string name
        string hospitalType
        string state
        string district
    }
    audit_events {
        uuid id PK
        string subjectAbhaRefHash "HMAC"
        string actingPrincipal
        string action
        string entityName
        string entityId
    }
```

**Tables not linked in the diagram:**
- `audit_events`: an append-only log, keyed by tenant and correlation id.
- `rag_evaluation_traces`: RAGAS scores per Gemini reply.
- `clinical_follow_up_attendance`: follow-up visit attendance, keyed by event id.
- `mobile_refresh_sessions`: also links to itself through `familyId` and `replacedById` for refresh-token rotation.

The migrations in `src/database/migrations` are the source of truth for exact columns, types and indexes.
