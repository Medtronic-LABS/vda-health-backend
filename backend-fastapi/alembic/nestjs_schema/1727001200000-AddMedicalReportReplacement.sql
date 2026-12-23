-- NestJS TypeORM migration AddMedicalReportReplacement1727001200000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "medical_reports" ADD COLUMN "category" varchar(40)
-- @@ statement @@
ALTER TABLE "medical_reports" ADD COLUMN "isCurrent" boolean NOT NULL DEFAULT true
-- @@ statement @@
ALTER TABLE "medical_reports" ADD COLUMN "replacementOf" uuid
-- @@ statement @@
CREATE UNIQUE INDEX "UQ_medical_report_current_category" ON "medical_reports" ("tenantId", "patientRef", "category") WHERE "isCurrent" = true AND "category" IS NOT NULL
