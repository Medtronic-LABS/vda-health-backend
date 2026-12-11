--
-- PostgreSQL database dump
--

\restrict XqV63RVqR6ogytTFyNhMSCtGHLAGfZuzVykS9cbItyZtCfY5UMrClRqDKYkXLad

-- Dumped from database version 16.14 (Debian 16.14-1.pgdg12+1)
-- Dumped by pg_dump version 16.14 (Debian 16.14-1.pgdg12+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: uuid-ossp; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public;


--
-- Name: EXTENSION "uuid-ossp"; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION "uuid-ossp" IS 'generate universally unique identifiers (UUIDs)';


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: audit_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_events (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "subjectAbhaRefHash" character varying(255) NOT NULL,
    speaker character varying(50),
    "actingPrincipal" character varying(255) NOT NULL,
    "correlationId" character varying(255) NOT NULL,
    action character varying(100) NOT NULL,
    "entityName" character varying(100) NOT NULL,
    "entityId" character varying(255),
    details jsonb,
    "hmacKeyId" character varying(50) NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: clinical_escalations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.clinical_escalations (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "turnId" uuid NOT NULL,
    "subjectRefHash" character varying(255) NOT NULL,
    "correlationId" character varying(255) NOT NULL,
    tier character varying(2) NOT NULL,
    "clinicalCategory" character varying(100) NOT NULL,
    "ruleId" character varying(100) NOT NULL,
    "ruleVersion" character varying(50),
    language character varying(30),
    "sanitizedInputText" text,
    "patientSafeResponse" text,
    status character varying(30) DEFAULT 'OPEN'::character varying NOT NULL,
    "reviewOutcome" character varying(30),
    "reviewerId" character varying(255),
    "reviewerNote" text,
    "reviewedAt" timestamp with time zone,
    "reviewHistory" jsonb DEFAULT '[]'::jsonb NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL,
    "sessionId" uuid,
    "originalPatientResponse" text,
    "responseReviewDecision" character varying(30),
    "correctedPatientResponse" text,
    "responseReviewerId" character varying(255),
    "responseReviewedAt" timestamp with time zone,
    "originalResponseContext" jsonb,
    "teleconsultationOfferedAt" timestamp with time zone,
    "teleconsultationRequestedAt" timestamp with time zone,
    "clinicalConversationClosedAt" timestamp with time zone,
    "clinicalConversationClosedBy" character varying(255)
);


--
-- Name: clinical_follow_up_attendance; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.clinical_follow_up_attendance (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "patientRef" character varying NOT NULL,
    "eventId" character varying NOT NULL,
    "dueDate" date NOT NULL,
    "dateSource" character varying NOT NULL,
    "attendanceStatus" character varying NOT NULL,
    "respondedAt" timestamp with time zone NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: consent_artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_artifacts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "tenantId" uuid NOT NULL,
    "subjectId" character varying(255) NOT NULL,
    "consentVersion" character varying(50) NOT NULL,
    scopes text[] NOT NULL,
    language character varying(10) NOT NULL,
    "deliveryMode" character varying(50) NOT NULL,
    "retentionInfo" jsonb NOT NULL,
    status character varying(50) NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "withdrawnAt" timestamp with time zone
);


--
-- Name: consent_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "consentArtifactId" uuid NOT NULL,
    "eventType" character varying(50) NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: conversation_turns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.conversation_turns (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "sessionId" uuid NOT NULL,
    "turnNumber" integer NOT NULL,
    "correlationId" character varying(255) NOT NULL,
    speaker character varying(50) NOT NULL,
    "subjectRef" character varying(255) NOT NULL,
    "inputText" text,
    "outputText" text,
    "responseType" character varying(50) NOT NULL,
    intent character varying(100),
    "selectedAgent" character varying(100),
    latency integer NOT NULL,
    "safetyStatus" character varying(50) NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    status character varying(50) DEFAULT 'PROCESSING'::character varying NOT NULL,
    "idempotencyKey" character varying(255),
    "conversationRetentionGranted" boolean DEFAULT false NOT NULL,
    "processingStartedAt" timestamp with time zone,
    "clinicalEscalationId" uuid,
    "reportId" uuid
);


--
-- Name: facilities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.facilities (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "facilityId" character varying NOT NULL,
    name character varying NOT NULL,
    state character varying,
    district character varying,
    city character varying,
    locality character varying,
    address text,
    "contactNumber" character varying,
    "hospitalType" character varying,
    "empanelmentType" character varying,
    "pmjayStatus" boolean,
    latitude numeric(10,7),
    longitude numeric(10,7),
    "emergencyAvailable" boolean,
    "supportedServices" jsonb,
    "sourceDocumentId" uuid,
    "sourceVersion" character varying,
    "sourceUrl" character varying,
    active boolean DEFAULT true NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL,
    "specialityCodes" jsonb,
    "sourceUpdatedAt" timestamp with time zone
);


--
-- Name: facility_demo_capabilities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.facility_demo_capabilities (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "facilityId" character varying NOT NULL,
    "facilityRecordId" uuid NOT NULL,
    state character varying NOT NULL,
    district character varying NOT NULL,
    "areaLocality" character varying,
    "serviceCode" character varying NOT NULL,
    "serviceName" character varying NOT NULL,
    availability character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "sourceType" character varying DEFAULT 'MANUAL_DEMO_MAPPING'::character varying NOT NULL,
    source character varying DEFAULT 'VDA Pilot Facility Mapping'::character varying NOT NULL,
    verified boolean DEFAULT false NOT NULL,
    "demoOnly" boolean DEFAULT true NOT NULL,
    "iphsLevel" character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "classificationBasis" character varying,
    active boolean DEFAULT true NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: facility_iphs_overlays; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.facility_iphs_overlays (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "facilityId" uuid NOT NULL,
    state character varying NOT NULL,
    "iphsLevel" character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "iphsClassification" character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "iphsServices" jsonb DEFAULT '{"status": "NOT_VERIFIED", "services": []}'::jsonb NOT NULL,
    "emergencyCapability" character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "referralLevel" character varying DEFAULT 'UNKNOWN'::character varying NOT NULL,
    "iphsSource" character varying DEFAULT 'IPHS 2022'::character varying NOT NULL,
    "iphsVerified" boolean DEFAULT false NOT NULL,
    "classificationBasis" character varying,
    active boolean DEFAULT true NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: facility_schemes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.facility_schemes (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "facilityId" uuid NOT NULL,
    scheme character varying NOT NULL,
    status character varying,
    source character varying,
    "sourceUrl" character varying,
    active boolean DEFAULT true NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: knowledge_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.knowledge_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "documentId" uuid NOT NULL,
    "documentVersion" character varying(50) DEFAULT '1.0'::character varying NOT NULL,
    content text NOT NULL,
    "chunkIndex" integer NOT NULL,
    language character varying(20) DEFAULT 'hi'::character varying NOT NULL,
    domain character varying(100) NOT NULL,
    category character varying(100) NOT NULL,
    role character varying(100),
    state character varying(100),
    district character varying(100),
    source character varying(255) NOT NULL,
    metadata jsonb,
    "createdAt" timestamp without time zone DEFAULT now() NOT NULL,
    "tenantId" uuid
);


--
-- Name: knowledge_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.knowledge_documents (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title character varying(255) NOT NULL,
    description text,
    source character varying(255) NOT NULL,
    "sourceUrl" character varying(500),
    version character varying(50) DEFAULT '1.0'::character varying NOT NULL,
    language character varying(20) DEFAULT 'hi'::character varying NOT NULL,
    domain character varying(100) NOT NULL,
    category character varying(100) NOT NULL,
    role character varying(100),
    state character varying(100),
    district character varying(100),
    status character varying(50) DEFAULT 'UPLOADED'::character varying NOT NULL,
    "effectiveDate" timestamp without time zone,
    "reviewDate" timestamp without time zone,
    checksum character varying(64),
    metadata jsonb,
    "createdAt" timestamp without time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp without time zone DEFAULT now() NOT NULL,
    "tenantId" uuid
);


--
-- Name: knowledge_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.knowledge_embeddings (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "chunkId" uuid NOT NULL,
    embedding public.vector(384) NOT NULL,
    "embeddingModel" character varying(100) DEFAULT 'all-MiniLM-L6-v2'::character varying NOT NULL,
    "embeddingDimension" integer DEFAULT 384 NOT NULL,
    "createdAt" timestamp without time zone DEFAULT now() NOT NULL
);


--
-- Name: medical_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medical_reports (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "patientRef" character varying NOT NULL,
    "consentArtifactId" uuid NOT NULL,
    "uploadConsentAt" timestamp with time zone NOT NULL,
    filename character varying(160) NOT NULL,
    "mimeType" character varying(32) NOT NULL,
    checksum character varying(64) NOT NULL,
    "sourceFile" bytea NOT NULL,
    "extractedText" text,
    "extractedFacts" jsonb DEFAULT '{}'::jsonb NOT NULL,
    explanation text,
    "extractionStatus" character varying(24) NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    category character varying(40),
    "isCurrent" boolean DEFAULT true NOT NULL,
    "replacementOf" uuid
);


--
-- Name: medication_adherence_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medication_adherence_events (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "medicationId" uuid NOT NULL,
    "patientRef" character varying NOT NULL,
    "scheduledDate" date NOT NULL,
    "scheduleSlot" character varying,
    status character varying NOT NULL,
    "confirmedAt" timestamp with time zone NOT NULL,
    source character varying NOT NULL,
    notes text,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: medications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.medications (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "patientRef" character varying NOT NULL,
    "sourcePrescriptionId" character varying NOT NULL,
    name character varying NOT NULL,
    "normalizedName" character varying,
    strength character varying,
    dosage character varying,
    "dosageForm" character varying,
    frequency character varying,
    route character varying,
    timing character varying,
    duration character varying,
    "startDate" timestamp without time zone,
    "endDate" timestamp without time zone,
    instructions text,
    status character varying DEFAULT 'INACTIVE'::character varying NOT NULL,
    "verificationStatus" character varying DEFAULT 'VALIDATION_REQUIRED'::character varying NOT NULL,
    "sourceType" character varying NOT NULL,
    "sourceReference" character varying NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: migrations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.migrations (
    id integer NOT NULL,
    "timestamp" bigint NOT NULL,
    name character varying NOT NULL
);


--
-- Name: migrations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.migrations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: migrations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.migrations_id_seq OWNED BY public.migrations.id;


--
-- Name: mobile_push_devices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mobile_push_devices (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "userId" uuid NOT NULL,
    "tokenHash" character varying(64) NOT NULL,
    token text NOT NULL,
    platform character varying(16) DEFAULT 'android'::character varying NOT NULL,
    "disabledAt" timestamp with time zone,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: mobile_refresh_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mobile_refresh_sessions (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "userId" uuid NOT NULL,
    "familyId" uuid NOT NULL,
    "tokenHash" character varying(64) NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "expiresAt" timestamp with time zone NOT NULL,
    "revokedAt" timestamp with time zone,
    "replacedById" uuid
);


--
-- Name: mobile_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mobile_users (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "fullName" character varying(120) NOT NULL,
    phone character varying(10) NOT NULL,
    "pinHash" character varying(255) NOT NULL,
    age smallint NOT NULL,
    gender character varying(16) NOT NULL,
    state character varying(100) NOT NULL,
    district character varying(100) NOT NULL,
    "preferredLanguage" character varying(8) NOT NULL,
    "abhaNumber" character varying(50),
    "isActive" boolean DEFAULT true NOT NULL,
    "failedLoginAttempts" smallint DEFAULT 0 NOT NULL,
    "lockedUntil" timestamp with time zone,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: prescription_push_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.prescription_push_deliveries (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "userId" uuid NOT NULL,
    "prescriptionId" uuid NOT NULL,
    status character varying(24) NOT NULL,
    "deviceId" uuid NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    "nextAttemptAt" timestamp with time zone DEFAULT now() NOT NULL,
    "deliveredAt" timestamp with time zone,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: prescriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.prescriptions (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "patientRef" character varying NOT NULL,
    "prescriptionId" character varying NOT NULL,
    "prescriptionDate" timestamp without time zone,
    "prescriberName" character varying,
    "sourceDocumentId" character varying NOT NULL,
    filename character varying NOT NULL,
    checksum character varying NOT NULL,
    "extractedText" text NOT NULL,
    medications jsonb DEFAULT '[]'::jsonb NOT NULL,
    "extractionStatus" character varying DEFAULT 'REVIEW_REQUIRED'::character varying NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL,
    investigations jsonb DEFAULT '[]'::jsonb NOT NULL,
    "sessionId" uuid,
    "verificationStatus" character varying(32) DEFAULT 'UNVERIFIED'::character varying NOT NULL,
    "verifiedBy" character varying(160),
    "verifierRole" character varying(16),
    "verifiedAt" timestamp with time zone,
    "verificationNote" text,
    "planRevision" integer DEFAULT 1 NOT NULL,
    "supersedesPrescriptionId" uuid,
    "activePlan" boolean DEFAULT false NOT NULL,
    "sourceMimeType" character varying(120),
    "sourceFile" bytea,
    "verifiedMedications" jsonb,
    "verifiedInvestigations" jsonb,
    "patientReviewReason" text
);


--
-- Name: rag_evaluation_traces; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rag_evaluation_traces (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    query text NOT NULL,
    "normalizedQuery" text,
    intent character varying,
    agent character varying,
    language character varying,
    domain character varying,
    state character varying,
    "providerType" character varying,
    "retrievedChunkCount" integer DEFAULT 0 NOT NULL,
    "retrievalLatencyMs" integer DEFAULT 0 NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    chunks jsonb DEFAULT '[]'::jsonb NOT NULL,
    response text,
    "contextPrecision" double precision,
    "contextRecall" double precision,
    faithfulness double precision,
    "answerRelevancy" double precision,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: schemes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.schemes (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "schemeId" character varying NOT NULL,
    name character varying NOT NULL,
    description text,
    "geographyScope" character varying NOT NULL,
    state character varying,
    "eligibilityCriteria" text,
    "benefitsDescription" text,
    "coverageInformation" text,
    "requiredDocuments" jsonb,
    "applicationProcess" text,
    "officialUrl" character varying,
    helpline character varying,
    "sourceDocumentId" uuid NOT NULL,
    "sourceVersion" character varying,
    active boolean DEFAULT true NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "tenantId" uuid NOT NULL,
    "externalId" character varying(255) NOT NULL,
    "subjectAbhaRef" character varying(255) NOT NULL,
    speaker character varying(50) NOT NULL,
    "assistContextId" character varying(255),
    "consentArtifactId" uuid NOT NULL,
    "localeHint" character varying(10),
    "deviceClass" character varying(50),
    status character varying(50) DEFAULT 'ACTIVE'::character varying NOT NULL,
    "idleExpiresAt" timestamp with time zone NOT NULL,
    "absoluteExpiresAt" timestamp with time zone NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "closedAt" timestamp with time zone,
    "medicationState" jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: synthetic_patient_feedback; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.synthetic_patient_feedback (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "syntheticPatientId" character varying NOT NULL,
    "sessionId" uuid NOT NULL,
    "responseId" character varying,
    helpful boolean NOT NULL,
    reason character varying,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: synthetic_patients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.synthetic_patients (
    id uuid DEFAULT public.uuid_generate_v4() NOT NULL,
    "tenantId" uuid NOT NULL,
    "syntheticPatientId" character varying NOT NULL,
    name character varying NOT NULL,
    age integer NOT NULL,
    gender character varying NOT NULL,
    state character varying NOT NULL,
    district character varying NOT NULL,
    language character varying DEFAULT 'hi'::character varying NOT NULL,
    "phoneNumber" character varying,
    "clinicalProfile" jsonb DEFAULT '{}'::jsonb NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL,
    "dateOfBirth" date,
    city character varying,
    locality character varying,
    timezone character varying DEFAULT 'Asia/Kolkata'::character varying NOT NULL
);


--
-- Name: tenants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tenants (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name character varying(255) NOT NULL,
    domain character varying(255) NOT NULL,
    status character varying(50) DEFAULT 'ACTIVE'::character varying NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    "tenantId" uuid NOT NULL,
    "externalId" character varying(255) NOT NULL,
    email character varying(255) NOT NULL,
    role character varying(50) NOT NULL,
    status character varying(50) DEFAULT 'ACTIVE'::character varying NOT NULL,
    "createdAt" timestamp with time zone DEFAULT now() NOT NULL,
    "updatedAt" timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: migrations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.migrations ALTER COLUMN id SET DEFAULT nextval('public.migrations_id_seq'::regclass);


--
-- Name: migrations PK_8c82d7f526340ab734260ea46be; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.migrations
    ADD CONSTRAINT "PK_8c82d7f526340ab734260ea46be" PRIMARY KEY (id);


--
-- Name: medication_adherence_events PK_adherence; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medication_adherence_events
    ADD CONSTRAINT "PK_adherence" PRIMARY KEY (id);


--
-- Name: audit_events PK_audit_events_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events
    ADD CONSTRAINT "PK_audit_events_id" PRIMARY KEY (id);


--
-- Name: clinical_escalations PK_clinical_escalations; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clinical_escalations
    ADD CONSTRAINT "PK_clinical_escalations" PRIMARY KEY (id);


--
-- Name: clinical_follow_up_attendance PK_clinical_follow_up_attendance; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clinical_follow_up_attendance
    ADD CONSTRAINT "PK_clinical_follow_up_attendance" PRIMARY KEY (id);


--
-- Name: facilities PK_facilities_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facilities
    ADD CONSTRAINT "PK_facilities_id" PRIMARY KEY (id);


--
-- Name: facility_demo_capabilities PK_facility_demo_capabilities_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_demo_capabilities
    ADD CONSTRAINT "PK_facility_demo_capabilities_id" PRIMARY KEY (id);


--
-- Name: facility_iphs_overlays PK_facility_iphs_overlays_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_iphs_overlays
    ADD CONSTRAINT "PK_facility_iphs_overlays_id" PRIMARY KEY (id);


--
-- Name: facility_schemes PK_facility_schemes_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_schemes
    ADD CONSTRAINT "PK_facility_schemes_id" PRIMARY KEY (id);


--
-- Name: knowledge_chunks PK_knowledge_chunks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.knowledge_chunks
    ADD CONSTRAINT "PK_knowledge_chunks" PRIMARY KEY (id);


--
-- Name: knowledge_documents PK_knowledge_documents; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.knowledge_documents
    ADD CONSTRAINT "PK_knowledge_documents" PRIMARY KEY (id);


--
-- Name: knowledge_embeddings PK_knowledge_embeddings; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.knowledge_embeddings
    ADD CONSTRAINT "PK_knowledge_embeddings" PRIMARY KEY (id);


--
-- Name: medical_reports PK_medical_reports; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_reports
    ADD CONSTRAINT "PK_medical_reports" PRIMARY KEY (id);


--
-- Name: medications PK_medications; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medications
    ADD CONSTRAINT "PK_medications" PRIMARY KEY (id);


--
-- Name: mobile_push_devices PK_mobile_push_devices; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_push_devices
    ADD CONSTRAINT "PK_mobile_push_devices" PRIMARY KEY (id);


--
-- Name: mobile_refresh_sessions PK_mobile_refresh_sessions; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_refresh_sessions
    ADD CONSTRAINT "PK_mobile_refresh_sessions" PRIMARY KEY (id);


--
-- Name: mobile_users PK_mobile_users; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_users
    ADD CONSTRAINT "PK_mobile_users" PRIMARY KEY (id);


--
-- Name: prescription_push_deliveries PK_prescription_push_deliveries; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "PK_prescription_push_deliveries" PRIMARY KEY (id);


--
-- Name: prescriptions PK_prescriptions_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescriptions
    ADD CONSTRAINT "PK_prescriptions_id" PRIMARY KEY (id);


--
-- Name: rag_evaluation_traces PK_rag_evaluation_traces; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rag_evaluation_traces
    ADD CONSTRAINT "PK_rag_evaluation_traces" PRIMARY KEY (id);


--
-- Name: schemes PK_schemes_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.schemes
    ADD CONSTRAINT "PK_schemes_id" PRIMARY KEY (id);


--
-- Name: synthetic_patient_feedback PK_synthetic_patient_feedback; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.synthetic_patient_feedback
    ADD CONSTRAINT "PK_synthetic_patient_feedback" PRIMARY KEY (id);


--
-- Name: synthetic_patients PK_synthetic_patients; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.synthetic_patients
    ADD CONSTRAINT "PK_synthetic_patients" PRIMARY KEY (id);


--
-- Name: facilities UQ_facilities_tenant_facility; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facilities
    ADD CONSTRAINT "UQ_facilities_tenant_facility" UNIQUE ("tenantId", "facilityId");


--
-- Name: facility_demo_capabilities UQ_facility_demo_capabilities_tenant_facility_service; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_demo_capabilities
    ADD CONSTRAINT "UQ_facility_demo_capabilities_tenant_facility_service" UNIQUE ("tenantId", "facilityId", "serviceCode");


--
-- Name: facility_iphs_overlays UQ_facility_iphs_overlays_tenant_facility_state; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_iphs_overlays
    ADD CONSTRAINT "UQ_facility_iphs_overlays_tenant_facility_state" UNIQUE ("tenantId", "facilityId", state);


--
-- Name: facility_schemes UQ_facility_schemes_tenant_facility_scheme; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_schemes
    ADD CONSTRAINT "UQ_facility_schemes_tenant_facility_scheme" UNIQUE ("tenantId", "facilityId", scheme);


--
-- Name: mobile_push_devices UQ_mobile_push_token_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_push_devices
    ADD CONSTRAINT "UQ_mobile_push_token_hash" UNIQUE ("tokenHash");


--
-- Name: mobile_refresh_sessions UQ_mobile_refresh_token_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_refresh_sessions
    ADD CONSTRAINT "UQ_mobile_refresh_token_hash" UNIQUE ("tokenHash");


--
-- Name: mobile_users UQ_mobile_users_phone; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_users
    ADD CONSTRAINT "UQ_mobile_users_phone" UNIQUE (phone);


--
-- Name: prescription_push_deliveries UQ_prescription_push_delivery; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "UQ_prescription_push_delivery" UNIQUE ("prescriptionId", status, "deviceId");


--
-- Name: schemes UQ_schemes_tenant_scheme; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.schemes
    ADD CONSTRAINT "UQ_schemes_tenant_scheme" UNIQUE ("tenantId", "schemeId");


--
-- Name: synthetic_patients UQ_synthetic_patient_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.synthetic_patients
    ADD CONSTRAINT "UQ_synthetic_patient_id" UNIQUE ("syntheticPatientId");


--
-- Name: consent_artifacts consent_artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_artifacts
    ADD CONSTRAINT consent_artifacts_pkey PRIMARY KEY (id);


--
-- Name: consent_events consent_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_events
    ADD CONSTRAINT consent_events_pkey PRIMARY KEY (id);


--
-- Name: conversation_turns conversation_turns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_turns
    ADD CONSTRAINT conversation_turns_pkey PRIMARY KEY (id);


--
-- Name: sessions sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT sessions_pkey PRIMARY KEY (id);


--
-- Name: tenants tenants_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tenants
    ADD CONSTRAINT tenants_name_key UNIQUE (name);


--
-- Name: tenants tenants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tenants
    ADD CONSTRAINT tenants_pkey PRIMARY KEY (id);


--
-- Name: conversation_turns uq_session_idempotency; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_turns
    ADD CONSTRAINT uq_session_idempotency UNIQUE ("sessionId", "idempotencyKey");


--
-- Name: conversation_turns uq_session_turn; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_turns
    ADD CONSTRAINT uq_session_turn UNIQUE ("sessionId", "turnNumber");


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: IDX_adherence_medication_schedule; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_adherence_medication_schedule" ON public.medication_adherence_events USING btree ("tenantId", "medicationId", "scheduledDate", "scheduleSlot");


--
-- Name: IDX_audit_events_correlationId; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_audit_events_correlationId" ON public.audit_events USING btree ("correlationId");


--
-- Name: IDX_audit_events_subjectAbhaRefHash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_audit_events_subjectAbhaRefHash" ON public.audit_events USING btree ("subjectAbhaRefHash");


--
-- Name: IDX_audit_events_tenantId; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_audit_events_tenantId" ON public.audit_events USING btree ("tenantId");


--
-- Name: IDX_clinical_escalations_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_clinical_escalations_session" ON public.clinical_escalations USING btree ("sessionId");


--
-- Name: IDX_clinical_escalations_tenant_correlation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_clinical_escalations_tenant_correlation" ON public.clinical_escalations USING btree ("tenantId", "correlationId");


--
-- Name: IDX_clinical_escalations_tenant_status_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_clinical_escalations_tenant_status_created" ON public.clinical_escalations USING btree ("tenantId", status, "createdAt");


--
-- Name: IDX_clinical_escalations_turn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_clinical_escalations_turn" ON public.clinical_escalations USING btree ("turnId");


--
-- Name: IDX_clinical_follow_up_attendance_event; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "IDX_clinical_follow_up_attendance_event" ON public.clinical_follow_up_attendance USING btree ("tenantId", "patientRef", "eventId", "dueDate");


--
-- Name: IDX_conversation_turns_clinical_escalation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_conversation_turns_clinical_escalation" ON public.conversation_turns USING btree ("clinicalEscalationId");


--
-- Name: IDX_conversation_turns_reportId; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_conversation_turns_reportId" ON public.conversation_turns USING btree ("reportId");


--
-- Name: IDX_facilities_tenant_facility_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facilities_tenant_facility_code" ON public.facilities USING btree ("tenantId", "facilityId");


--
-- Name: IDX_facilities_tenant_state_district; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facilities_tenant_state_district" ON public.facilities USING btree ("tenantId", state, district);


--
-- Name: IDX_facility_demo_capabilities_facility_record; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facility_demo_capabilities_facility_record" ON public.facility_demo_capabilities USING btree ("tenantId", "facilityRecordId");


--
-- Name: IDX_facility_demo_capabilities_tenant_state_level; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facility_demo_capabilities_tenant_state_level" ON public.facility_demo_capabilities USING btree ("tenantId", state, district, "iphsLevel");


--
-- Name: IDX_facility_iphs_overlays_tenant_state_level; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facility_iphs_overlays_tenant_state_level" ON public.facility_iphs_overlays USING btree ("tenantId", state, "iphsLevel");


--
-- Name: IDX_facility_schemes_tenant_scheme; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_facility_schemes_tenant_scheme" ON public.facility_schemes USING btree ("tenantId", scheme);


--
-- Name: IDX_knowledge_chunks_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_knowledge_chunks_tenant" ON public.knowledge_chunks USING btree ("tenantId");


--
-- Name: IDX_knowledge_documents_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_knowledge_documents_tenant" ON public.knowledge_documents USING btree ("tenantId");


--
-- Name: IDX_medical_reports_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_medical_reports_owner" ON public.medical_reports USING btree ("tenantId", "patientRef", "createdAt");


--
-- Name: IDX_medications_patient_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_medications_patient_status" ON public.medications USING btree ("tenantId", "patientRef", "verificationStatus");


--
-- Name: IDX_mobile_push_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_mobile_push_owner" ON public.mobile_push_devices USING btree ("tenantId", "userId");


--
-- Name: IDX_mobile_refresh_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_mobile_refresh_expiry" ON public.mobile_refresh_sessions USING btree ("expiresAt");


--
-- Name: IDX_mobile_refresh_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_mobile_refresh_family" ON public.mobile_refresh_sessions USING btree ("familyId");


--
-- Name: IDX_mobile_refresh_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_mobile_refresh_user" ON public.mobile_refresh_sessions USING btree ("userId");


--
-- Name: IDX_mobile_users_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_mobile_users_tenant" ON public.mobile_users USING btree ("tenantId");


--
-- Name: IDX_prescription_push_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_prescription_push_due" ON public.prescription_push_deliveries USING btree ("nextAttemptAt") WHERE ("deliveredAt" IS NULL);


--
-- Name: IDX_prescriptions_tenant_patient; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_prescriptions_tenant_patient" ON public.prescriptions USING btree ("tenantId", "patientRef");


--
-- Name: IDX_prescriptions_tenant_patient_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_prescriptions_tenant_patient_session" ON public.prescriptions USING btree ("tenantId", "patientRef", "sessionId");


--
-- Name: IDX_prescriptions_verification_worklist; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_prescriptions_verification_worklist" ON public.prescriptions USING btree ("tenantId", "verificationStatus", "createdAt");


--
-- Name: IDX_rag_evaluation_traces_tenant_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_rag_evaluation_traces_tenant_created" ON public.rag_evaluation_traces USING btree ("tenantId", "createdAt");


--
-- Name: IDX_rag_evaluation_traces_tenant_intent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_rag_evaluation_traces_tenant_intent" ON public.rag_evaluation_traces USING btree ("tenantId", intent);


--
-- Name: IDX_schemes_tenant_state_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_schemes_tenant_state_active" ON public.schemes USING btree ("tenantId", state, active);


--
-- Name: IDX_synthetic_feedback_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_synthetic_feedback_tenant" ON public.synthetic_patient_feedback USING btree ("tenantId");


--
-- Name: IDX_synthetic_patients_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_synthetic_patients_tenant" ON public.synthetic_patients USING btree ("tenantId");


--
-- Name: IDX_turns_idempotency; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX "IDX_turns_idempotency" ON public.conversation_turns USING btree ("idempotencyKey");


--
-- Name: UQ_clinical_escalation_turn_idempotency; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "UQ_clinical_escalation_turn_idempotency" ON public.conversation_turns USING btree ("clinicalEscalationId", "idempotencyKey") WHERE (("clinicalEscalationId" IS NOT NULL) AND ("idempotencyKey" IS NOT NULL));


--
-- Name: UQ_knowledge_document_tenant_checksum; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "UQ_knowledge_document_tenant_checksum" ON public.knowledge_documents USING btree ("tenantId", checksum) WHERE (checksum IS NOT NULL);


--
-- Name: UQ_medical_report_current_category; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "UQ_medical_report_current_category" ON public.medical_reports USING btree ("tenantId", "patientRef", category) WHERE (("isCurrent" = true) AND (category IS NOT NULL));


--
-- Name: UQ_mobile_pilot_active_consent; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "UQ_mobile_pilot_active_consent" ON public.consent_artifacts USING btree ("tenantId", "subjectId", "consentVersion") WHERE (((status)::text = 'ACTIVE'::text) AND (("consentVersion")::text = 'mobile-pilot-v1'::text));


--
-- Name: UQ_prescriptions_active_verified_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX "UQ_prescriptions_active_verified_plan" ON public.prescriptions USING btree ("tenantId", "patientRef") WHERE (("activePlan" = true) AND (("verificationStatus")::text = 'VERIFIED'::text));


--
-- Name: idx_consent_events_artifact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_consent_events_artifact ON public.consent_events USING btree ("consentArtifactId");


--
-- Name: idx_consent_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_consent_tenant ON public.consent_artifacts USING btree ("tenantId");


--
-- Name: idx_embeddings_hnsw_cosine; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_embeddings_hnsw_cosine ON public.knowledge_embeddings USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: idx_sessions_consent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sessions_consent ON public.sessions USING btree ("consentArtifactId");


--
-- Name: idx_sessions_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sessions_tenant ON public.sessions USING btree ("tenantId");


--
-- Name: idx_turns_correlation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_turns_correlation ON public.conversation_turns USING btree ("correlationId");


--
-- Name: idx_turns_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_turns_session ON public.conversation_turns USING btree ("sessionId");


--
-- Name: idx_users_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_tenant ON public.users USING btree ("tenantId");


--
-- Name: knowledge_chunks FK_knowledge_chunks_document; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.knowledge_chunks
    ADD CONSTRAINT "FK_knowledge_chunks_document" FOREIGN KEY ("documentId") REFERENCES public.knowledge_documents(id) ON DELETE CASCADE;


--
-- Name: knowledge_embeddings FK_knowledge_embeddings_chunk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.knowledge_embeddings
    ADD CONSTRAINT "FK_knowledge_embeddings_chunk" FOREIGN KEY ("chunkId") REFERENCES public.knowledge_chunks(id) ON DELETE CASCADE;


--
-- Name: medical_reports FK_medical_reports_consent; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_reports
    ADD CONSTRAINT "FK_medical_reports_consent" FOREIGN KEY ("consentArtifactId") REFERENCES public.consent_artifacts(id) ON DELETE CASCADE;


--
-- Name: medical_reports FK_medical_reports_tenant; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.medical_reports
    ADD CONSTRAINT "FK_medical_reports_tenant" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: mobile_push_devices FK_mobile_push_tenant; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_push_devices
    ADD CONSTRAINT "FK_mobile_push_tenant" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: mobile_push_devices FK_mobile_push_user; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_push_devices
    ADD CONSTRAINT "FK_mobile_push_user" FOREIGN KEY ("userId") REFERENCES public.mobile_users(id) ON DELETE CASCADE;


--
-- Name: mobile_refresh_sessions FK_mobile_refresh_tenant; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_refresh_sessions
    ADD CONSTRAINT "FK_mobile_refresh_tenant" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: mobile_refresh_sessions FK_mobile_refresh_user; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_refresh_sessions
    ADD CONSTRAINT "FK_mobile_refresh_user" FOREIGN KEY ("userId") REFERENCES public.mobile_users(id) ON DELETE CASCADE;


--
-- Name: mobile_users FK_mobile_users_tenant; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mobile_users
    ADD CONSTRAINT "FK_mobile_users_tenant" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: prescription_push_deliveries FK_prescription_push_device; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "FK_prescription_push_device" FOREIGN KEY ("deviceId") REFERENCES public.mobile_push_devices(id) ON DELETE CASCADE;


--
-- Name: prescription_push_deliveries FK_prescription_push_record; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "FK_prescription_push_record" FOREIGN KEY ("prescriptionId") REFERENCES public.prescriptions(id) ON DELETE CASCADE;


--
-- Name: prescription_push_deliveries FK_prescription_push_tenant; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "FK_prescription_push_tenant" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: prescription_push_deliveries FK_prescription_push_user; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.prescription_push_deliveries
    ADD CONSTRAINT "FK_prescription_push_user" FOREIGN KEY ("userId") REFERENCES public.mobile_users(id) ON DELETE CASCADE;


--
-- Name: consent_artifacts consent_artifacts_tenantId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_artifacts
    ADD CONSTRAINT "consent_artifacts_tenantId_fkey" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: consent_events consent_events_consentArtifactId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_events
    ADD CONSTRAINT "consent_events_consentArtifactId_fkey" FOREIGN KEY ("consentArtifactId") REFERENCES public.consent_artifacts(id) ON DELETE CASCADE;


--
-- Name: conversation_turns conversation_turns_sessionId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conversation_turns
    ADD CONSTRAINT "conversation_turns_sessionId_fkey" FOREIGN KEY ("sessionId") REFERENCES public.sessions(id) ON DELETE CASCADE;


--
-- Name: facility_demo_capabilities facility_demo_capabilities_facilityRecordId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_demo_capabilities
    ADD CONSTRAINT "facility_demo_capabilities_facilityRecordId_fkey" FOREIGN KEY ("facilityRecordId") REFERENCES public.facilities(id) ON DELETE CASCADE;


--
-- Name: facility_iphs_overlays facility_iphs_overlays_facilityId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_iphs_overlays
    ADD CONSTRAINT "facility_iphs_overlays_facilityId_fkey" FOREIGN KEY ("facilityId") REFERENCES public.facilities(id) ON DELETE CASCADE;


--
-- Name: facility_schemes facility_schemes_facilityId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.facility_schemes
    ADD CONSTRAINT "facility_schemes_facilityId_fkey" FOREIGN KEY ("facilityId") REFERENCES public.facilities(id) ON DELETE CASCADE;


--
-- Name: sessions sessions_consentArtifactId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT "sessions_consentArtifactId_fkey" FOREIGN KEY ("consentArtifactId") REFERENCES public.consent_artifacts(id) ON DELETE RESTRICT;


--
-- Name: sessions sessions_tenantId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT "sessions_tenantId_fkey" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: users users_tenantId_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT "users_tenantId_fkey" FOREIGN KEY ("tenantId") REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--

\unrestrict XqV63RVqR6ogytTFyNhMSCtGHLAGfZuzVykS9cbItyZtCfY5UMrClRqDKYkXLad

