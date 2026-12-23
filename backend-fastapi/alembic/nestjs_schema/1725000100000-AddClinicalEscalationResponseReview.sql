-- NestJS TypeORM migration AddClinicalEscalationResponseReview1725000100000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "sessionId" uuid
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "originalPatientResponse" text
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "responseReviewDecision" varchar(30)
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "correctedPatientResponse" text
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "responseReviewerId" varchar(255)
-- @@ statement @@
ALTER TABLE "clinical_escalations" ADD COLUMN IF NOT EXISTS "responseReviewedAt" TIMESTAMP WITH TIME ZONE
-- @@ statement @@
UPDATE "clinical_escalations" SET "originalPatientResponse" = "patientSafeResponse" WHERE "originalPatientResponse" IS NULL
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_clinical_escalations_session" ON "clinical_escalations" ("sessionId")
