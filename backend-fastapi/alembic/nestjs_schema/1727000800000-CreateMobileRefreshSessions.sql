-- NestJS TypeORM migration CreateMobileRefreshSessions1727000800000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
CREATE TABLE "mobile_refresh_sessions" ("id" uuid NOT NULL DEFAULT uuid_generate_v4(), "tenantId" uuid NOT NULL, "userId" uuid NOT NULL, "familyId" uuid NOT NULL, "tokenHash" varchar(64) NOT NULL, "createdAt" timestamptz NOT NULL DEFAULT now(), "expiresAt" timestamptz NOT NULL, "revokedAt" timestamptz, "replacedById" uuid, CONSTRAINT "PK_mobile_refresh_sessions" PRIMARY KEY ("id"), CONSTRAINT "UQ_mobile_refresh_token_hash" UNIQUE ("tokenHash"), CONSTRAINT "FK_mobile_refresh_tenant" FOREIGN KEY ("tenantId") REFERENCES "tenants"("id") ON DELETE CASCADE, CONSTRAINT "FK_mobile_refresh_user" FOREIGN KEY ("userId") REFERENCES "mobile_users"("id") ON DELETE CASCADE)
-- @@ statement @@
CREATE INDEX "IDX_mobile_refresh_user" ON "mobile_refresh_sessions" ("userId")
-- @@ statement @@
CREATE INDEX "IDX_mobile_refresh_family" ON "mobile_refresh_sessions" ("familyId")
-- @@ statement @@
CREATE INDEX "IDX_mobile_refresh_expiry" ON "mobile_refresh_sessions" ("expiresAt")
