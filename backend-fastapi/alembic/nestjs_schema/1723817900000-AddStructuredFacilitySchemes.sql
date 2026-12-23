-- NestJS TypeORM migration AddStructuredFacilitySchemes1723817900000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "facilities" ALTER COLUMN "sourceDocumentId" DROP NOT NULL
-- @@ statement @@
ALTER TABLE "facilities" ADD COLUMN IF NOT EXISTS "specialityCodes" jsonb
-- @@ statement @@
ALTER TABLE "facilities" ADD COLUMN IF NOT EXISTS "sourceUpdatedAt" TIMESTAMP WITH TIME ZONE
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_facilities_tenant_facility_code" ON "facilities" ("tenantId", "facilityId")
-- @@ statement @@
CREATE TABLE IF NOT EXISTS "facility_schemes" ("id" uuid NOT NULL DEFAULT uuid_generate_v4(), "tenantId" uuid NOT NULL, "facilityId" uuid NOT NULL REFERENCES "facilities"("id") ON DELETE CASCADE, "scheme" varchar NOT NULL, "status" varchar, "source" varchar, "sourceUrl" varchar, "active" boolean NOT NULL DEFAULT true, "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), "updatedAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), CONSTRAINT "PK_facility_schemes_id" PRIMARY KEY ("id"), CONSTRAINT "UQ_facility_schemes_tenant_facility_scheme" UNIQUE ("tenantId", "facilityId", "scheme"))
-- @@ statement @@
CREATE INDEX IF NOT EXISTS "IDX_facility_schemes_tenant_scheme" ON "facility_schemes" ("tenantId", "scheme")
