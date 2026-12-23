-- NestJS TypeORM migration AddReportTurnProvenance1727001100000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
ALTER TABLE "conversation_turns" ADD COLUMN "reportId" uuid
-- @@ statement @@
CREATE INDEX "IDX_conversation_turns_reportId" ON "conversation_turns" ("reportId")
