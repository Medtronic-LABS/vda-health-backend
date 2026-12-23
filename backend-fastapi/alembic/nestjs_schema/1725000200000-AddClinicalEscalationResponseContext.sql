-- NestJS TypeORM migration AddClinicalEscalationResponseContext1725000200000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "originalResponseContext" jsonb
