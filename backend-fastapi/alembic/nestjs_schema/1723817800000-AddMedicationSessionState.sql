-- NestJS TypeORM migration AddMedicationSessionState1723817800000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "sessions" ADD COLUMN IF NOT EXISTS "medicationState" jsonb NOT NULL DEFAULT '{}'
-- @@ statement @@
ALTER TABLE "synthetic_patients" ADD COLUMN IF NOT EXISTS "timezone" varchar NOT NULL DEFAULT 'Asia/Kolkata'
