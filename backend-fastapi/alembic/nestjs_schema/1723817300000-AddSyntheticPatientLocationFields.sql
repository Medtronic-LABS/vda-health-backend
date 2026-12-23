-- NestJS TypeORM migration AddSyntheticPatientLocationFields1723817300000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "synthetic_patients" ADD COLUMN IF NOT EXISTS "dateOfBirth" date
-- @@ statement @@
ALTER TABLE "synthetic_patients" ADD COLUMN IF NOT EXISTS "city" varchar
-- @@ statement @@
ALTER TABLE "synthetic_patients" ADD COLUMN IF NOT EXISTS "locality" varchar
