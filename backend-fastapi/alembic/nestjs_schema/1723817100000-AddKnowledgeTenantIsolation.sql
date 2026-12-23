-- NestJS TypeORM migration AddKnowledgeTenantIsolation1723817100000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "knowledge_documents" ADD COLUMN IF NOT EXISTS "tenantId" uuid;
-- @@ statement @@
ALTER TABLE "knowledge_chunks" ADD COLUMN IF NOT EXISTS "tenantId" uuid;
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_knowledge_documents_tenant" ON "knowledge_documents" ("tenantId");
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_knowledge_chunks_tenant" ON "knowledge_chunks" ("tenantId");
-- @@ statement @@
CREATE UNIQUE INDEX IF NOT EXISTS "UQ_knowledge_document_tenant_checksum" ON "knowledge_documents" ("tenantId", "checksum") WHERE "checksum" IS NOT NULL;
