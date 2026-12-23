-- NestJS TypeORM migration AddClinicalEscalationTeleconsultationFallback1725000300000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "teleconsultationOfferedAt" TIMESTAMP WITH TIME ZONE
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "teleconsultationRequestedAt" TIMESTAMP WITH TIME ZONE
