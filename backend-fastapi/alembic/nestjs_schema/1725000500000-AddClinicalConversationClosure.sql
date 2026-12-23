-- NestJS TypeORM migration AddClinicalConversationClosure1725000500000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "clinicalConversationClosedAt" timestamptz
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "clinicalConversationClosedBy" varchar(255)
