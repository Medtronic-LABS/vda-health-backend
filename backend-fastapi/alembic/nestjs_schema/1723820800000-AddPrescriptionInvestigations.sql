-- NestJS TypeORM migration AddPrescriptionInvestigations1723820800000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "prescriptions" ADD COLUMN IF NOT EXISTS "investigations" jsonb NOT NULL DEFAULT '[]'
