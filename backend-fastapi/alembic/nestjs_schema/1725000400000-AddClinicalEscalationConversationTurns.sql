-- NestJS TypeORM migration AddClinicalEscalationConversationTurns1725000400000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "conversation_turns" ADD COLUMN IF NOT EXISTS "clinicalEscalationId" uuid
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_conversation_turns_clinical_escalation" ON "conversation_turns" ("clinicalEscalationId")
-- @@ statement @@
CREATE UNIQUE INDEX IF NOT EXISTS "UQ_clinical_escalation_turn_idempotency" ON "conversation_turns" ("clinicalEscalationId", "idempotencyKey") WHERE "clinicalEscalationId" IS NOT NULL AND "idempotencyKey" IS NOT NULL
