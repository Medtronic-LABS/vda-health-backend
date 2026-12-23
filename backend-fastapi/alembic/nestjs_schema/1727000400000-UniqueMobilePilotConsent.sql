-- NestJS TypeORM migration UniqueMobilePilotConsent1727000400000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
      CREATE UNIQUE INDEX IF NOT EXISTS "UQ_mobile_pilot_active_consent"
      ON "consent_artifacts" ("tenantId", "subjectId", "consentVersion")
      WHERE "status" = 'ACTIVE' AND "consentVersion" = 'mobile-pilot-v1'
    
