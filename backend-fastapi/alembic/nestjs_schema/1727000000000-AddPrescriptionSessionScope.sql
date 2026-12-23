-- NestJS TypeORM migration AddPrescriptionSessionScope1727000000000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN IF NOT EXISTS "sessionId" uuid
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_prescriptions_tenant_patient_session" ON "prescriptions" ("tenantId", "patientRef", "sessionId")
