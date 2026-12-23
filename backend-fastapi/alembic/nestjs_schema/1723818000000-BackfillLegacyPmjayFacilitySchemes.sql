-- NestJS TypeORM migration BackfillLegacyPmjayFacilitySchemes1723818000000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
      INSERT INTO "facility_schemes" ("tenantId", "facilityId", "scheme", "status", "source", "active")
      SELECT f."tenantId", f.id, 'AYUSHMAN_BHARAT', 'SOURCE_LISTED', 'Legacy structured facility source', true
      FROM "facilities" f
      WHERE f.active = true AND f."pmjayStatus" = true
      ON CONFLICT ("tenantId", "facilityId", "scheme") DO NOTHING
    
