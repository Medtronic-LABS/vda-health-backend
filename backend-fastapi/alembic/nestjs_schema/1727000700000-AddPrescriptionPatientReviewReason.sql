-- NestJS TypeORM migration AddPrescriptionPatientReviewReason1727000700000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN "patientReviewReason" text
