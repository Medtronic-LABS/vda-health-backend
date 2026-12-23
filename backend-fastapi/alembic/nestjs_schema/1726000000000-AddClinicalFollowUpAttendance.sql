-- NestJS TypeORM migration AddClinicalFollowUpAttendance1726000000000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
CREATE TABLE IF NOT EXISTS "clinical_follow_up_attendance" ("id" uuid NOT NULL DEFAULT uuid_generate_v4(), "tenantId" uuid NOT NULL, "patientRef" varchar NOT NULL, "eventId" varchar NOT NULL, "dueDate" date NOT NULL, "dateSource" varchar NOT NULL, "attendanceStatus" varchar NOT NULL, "respondedAt" TIMESTAMP WITH TIME ZONE NOT NULL, "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(), CONSTRAINT "PK_clinical_follow_up_attendance" PRIMARY KEY ("id"))
-- @@ statement @@
CREATE UNIQUE INDEX IF NOT EXISTS "IDX_clinical_follow_up_attendance_event" ON "clinical_follow_up_attendance" ("tenantId", "patientRef", "eventId", "dueDate")
