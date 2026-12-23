-- NestJS TypeORM migration AddPrescriptionWorkerReview1727000600000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "sourceMimeType" varchar(120)
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "sourceFile" bytea
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verifiedMedications" jsonb
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verifiedInvestigations" jsonb
-- @@ statement @@
CREATE INDEX "IDX_prescriptions_verification_worklist" ON "prescriptions" ("tenantId", "verificationStatus", "createdAt")
-- @@ statement @@
CREATE UNIQUE INDEX "UQ_prescriptions_active_verified_plan" ON "prescriptions" ("tenantId", "patientRef") WHERE "activePlan" = true AND "verificationStatus" = 'VERIFIED'
