-- NestJS TypeORM migration AddPrescriptionVerificationFoundation1727000500000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verificationStatus" varchar(32) NOT NULL DEFAULT 'UNVERIFIED'
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verifiedBy" varchar(160)
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verifierRole" varchar(16)
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verifiedAt" TIMESTAMP WITH TIME ZONE
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "verificationNote" text
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "planRevision" integer NOT NULL DEFAULT 1
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "supersedesPrescriptionId" uuid
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "activePlan" boolean NOT NULL DEFAULT false
-- @@ statement @@
UPDATE "prescriptions" SET "verificationStatus" = 'PENDING_VERIFICATION' WHERE "extractionStatus" IN ('EXTRACTED', 'APPROVED')
