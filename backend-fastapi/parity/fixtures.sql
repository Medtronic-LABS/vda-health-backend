-- Extra rows loaded on top of golden/seed.dump by parity/reset_env.sh.
-- Fixed UUIDs so scenarios can address them. Used only for parity runs, never for the dev database.
INSERT INTO synthetic_patients (id, "tenantId", "syntheticPatientId", name, age, gender, state, district, language, "clinicalProfile")
VALUES ('11111111-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', 'parity-patient-001',
        'Parity Medication Patient', 58, 'female', 'Haryana', 'Faridabad', 'hi', '{"conditions":["Type 2 diabetes"]}');

INSERT INTO medications (id, "tenantId", "patientRef", "sourcePrescriptionId", name, "normalizedName", strength, dosage,
                         "dosageForm", frequency, route, timing, duration, instructions, status, "verificationStatus",
                         "sourceType", "sourceReference")
VALUES
 ('22222222-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', 'synthetic:parity-patient-001',
  'parity-rx-1', 'Metformin', 'metformin', '500 mg', '1 tablet', 'TABLET', 'BD', 'ORAL', 'after food', '30 days',
  'Take after breakfast and dinner', 'INACTIVE', 'VALIDATION_REQUIRED', 'PRESCRIPTION', 'parity-rx-1'),
 ('22222222-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000000', 'synthetic:parity-patient-001',
  'parity-rx-1', 'Amlodipine', 'amlodipine', '5 mg', '1 tablet', 'TABLET', 'OD', 'ORAL', 'morning', '30 days',
  NULL, 'ACTIVE', 'CONFIRMED', 'PRESCRIPTION', 'parity-rx-1');

-- An open clinical escalation so the clinician actions (message, review, response review, end chat) can be
-- exercised. On the live branch nothing creates escalations automatically (known-quirks Q5).
INSERT INTO clinical_escalations (id, "tenantId", "turnId", "subjectRefHash", "correlationId", tier, "clinicalCategory",
                                  "ruleId", "ruleVersion", language, "sanitizedInputText", "patientSafeResponse", status,
                                  "originalPatientResponse")
VALUES ('33333333-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', '33333333-0000-0000-0000-0000000000a1',
        'parity-subject-hash', 'parity-correlation-1', 'T1', 'CARDIAC', 'chest-pain-breathlessness', 'v1', 'hi',
        'chest pain and breathlessness', 'Call 108 immediately.', 'OPEN', 'Call 108 immediately.');

-- An ACTIVE knowledge document holding an NHA hospital table, for the facility import-from-document paths.
-- Its checksum is the sha256 of parity/fixtures/nha-table.txt so the file import can bind to it.
INSERT INTO knowledge_documents (id, "tenantId", title, source, version, language, domain, category, status, checksum)
VALUES ('44444444-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', 'Parity NHA table',
        'Parity', '1', 'en', 'facility', 'facility_directory', 'ACTIVE', 'f5c39975dd57ad5bee4ef0b05bbe4f56e9fe2e487401c4f8dcc57dcdac96cdc5');
INSERT INTO knowledge_chunks (id, "documentId", "documentVersion", content, "chunkIndex", language, domain, category,
                              source, "tenantId")
VALUES ('44444444-0000-0000-0000-0000000000c1', '44444444-0000-0000-0000-000000000001', '1', 'NHA empanelled hospitals
Hospital ID  Hospital Name  District  Contact  Type
HOSP9PAR001  Parity Civil Hospital  Faridabad  9876500001  Public PM-JAY
HOSP9PAR002  Parity Care Clinic  Faridabad  9876500002  Private (Single) PM-JAY
HOSP9PAR003  Parity Rural Centre Faridabad 9876500003  GOI
HOSP9PAR004  only-one-column 9876500004  Public', 0, 'en',
        'facility', 'facility_directory', 'Parity', '00000000-0000-0000-0000-000000000000');
INSERT INTO knowledge_documents (id, "tenantId", title, source, version, language, domain, category, status)
VALUES ('44444444-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000000', 'Parity draft doc',
        'Parity', '1', 'en', 'facility', 'facility_directory', 'UPLOADED');

-- Facilities with coordinates, emergency flags and specialities (distance, emergency ranking, speciality filter).
INSERT INTO facilities (id, "tenantId", "facilityId", name, state, district, city, "hospitalType", latitude, longitude,
                        "emergencyAvailable", "specialityCodes", "supportedServices", "pmjayStatus")
VALUES
 ('55555555-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', 'PARITY-GEO-1', 'Parity District Hospital',
  'Haryana', 'Faridabad', 'Faridabad', 'District Hospital', 28.4089000, 77.3178000, true, '["CARDIO","GM"]', '["ICU"]', true),
 ('55555555-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000000', 'PARITY-GEO-2', 'Parity Private Nursing Home',
  'Haryana', 'Faridabad', 'Ballabgarh', 'Private', 28.3400000, 77.3200000, false, '["GM"]', NULL, false),
 ('55555555-0000-0000-0000-000000000003', '00000000-0000-0000-0000-000000000000', 'PARITY-GEO-3', 'Parity Primary Health Centre',
  'Haryana', 'Faridabad', 'Tigaon', 'PHC', 28.3600000, 77.3800000, NULL, NULL, '["CARDIO"]', NULL);
