-- NestJS TypeORM migration InitialSchema1723816800000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
CREATE EXTENSION IF NOT EXISTS vector;
-- @@ statement @@
      CREATE TABLE tenants (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        name VARCHAR(255) NOT NULL UNIQUE,
        domain VARCHAR(255) NOT NULL,
        status VARCHAR(50) NOT NULL DEFAULT 'ACTIVE',
        "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
        "updatedAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
      );
    
-- @@ statement @@
      CREATE TABLE users (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        "tenantId" UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        "externalId" VARCHAR(255) NOT NULL,
        email VARCHAR(255) NOT NULL,
        role VARCHAR(50) NOT NULL,
        status VARCHAR(50) NOT NULL DEFAULT 'ACTIVE',
        "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
        "updatedAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
      );
    
-- @@ statement @@
CREATE INDEX idx_users_tenant ON users("tenantId");
-- @@ statement @@
      CREATE TABLE consent_artifacts (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        "tenantId" UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        "subjectId" VARCHAR(255) NOT NULL,
        "consentVersion" VARCHAR(50) NOT NULL,
        scopes TEXT[] NOT NULL,
        language VARCHAR(10) NOT NULL,
        "deliveryMode" VARCHAR(50) NOT NULL,
        "retentionInfo" JSONB NOT NULL,
        status VARCHAR(50) NOT NULL,
        "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
        "withdrawnAt" TIMESTAMP WITH TIME ZONE
      );
    
-- @@ statement @@
CREATE INDEX idx_consent_tenant ON consent_artifacts("tenantId");
-- @@ statement @@
      CREATE TABLE consent_events (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        "consentArtifactId" UUID NOT NULL REFERENCES consent_artifacts(id) ON DELETE CASCADE,
        "eventType" VARCHAR(50) NOT NULL,
        timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
      );
    
-- @@ statement @@
CREATE INDEX idx_consent_events_artifact ON consent_events("consentArtifactId");
-- @@ statement @@
      CREATE TABLE sessions (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        "tenantId" UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        "externalId" VARCHAR(255) NOT NULL,
        "subjectAbhaRef" VARCHAR(255) NOT NULL,
        speaker VARCHAR(50) NOT NULL,
        "assistContextId" VARCHAR(255),
        "consentArtifactId" UUID NOT NULL REFERENCES consent_artifacts(id) ON DELETE RESTRICT,
        "localeHint" VARCHAR(10),
        "deviceClass" VARCHAR(50),
        status VARCHAR(50) NOT NULL DEFAULT 'ACTIVE',
        "idleExpiresAt" TIMESTAMP WITH TIME ZONE NOT NULL,
        "absoluteExpiresAt" TIMESTAMP WITH TIME ZONE NOT NULL,
        "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
        "closedAt" TIMESTAMP WITH TIME ZONE
      );
    
-- @@ statement @@
CREATE INDEX idx_sessions_tenant ON sessions("tenantId");
-- @@ statement @@
CREATE INDEX idx_sessions_consent ON sessions("consentArtifactId");
-- @@ statement @@
      CREATE TABLE conversation_turns (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        "sessionId" UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        "turnNumber" INT NOT NULL,
        "correlationId" VARCHAR(255) NOT NULL,
        speaker VARCHAR(50) NOT NULL,
        "subjectRef" VARCHAR(255) NOT NULL,
        "inputText" TEXT,
        "outputText" TEXT,
        "responseType" VARCHAR(50) NOT NULL,
        intent VARCHAR(100),
        "selectedAgent" VARCHAR(100),
        latency INT NOT NULL,
        "safetyStatus" VARCHAR(50) NOT NULL,
        "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
      );
    
-- @@ statement @@
CREATE INDEX idx_turns_session ON conversation_turns("sessionId");
-- @@ statement @@
CREATE INDEX idx_turns_correlation ON conversation_turns("correlationId");
