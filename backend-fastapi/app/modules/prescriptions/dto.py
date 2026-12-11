"""src/prescriptions/dto/verify-prescription.dto.ts and
src/prescription-context/dto/refresh-prescription-session-context.dto.ts"""

from app.core.validation import (
    ArrayMaxSize,
    Dto,
    Each,
    Field,
    IsArray,
    IsInt,
    IsString,
    IsUUID,
    Matches,
    MaxLength,
    Min,
)


def _opt(name: str, n: int) -> Field:
    return Field(name, [IsString(), MaxLength(n)], optional=True)


VerifiedMedicationDto = Dto(
    "VerifiedMedicationDto",
    [
        Field("medicationName", [IsString(), MaxLength(200)]),
        _opt("normalizedName", 120),
        _opt("strength", 80),
        _opt("dosage", 120),
        _opt("dosageForm", 80),
        _opt("route", 80),
        _opt("frequency", 120),
        _opt("timing", 120),
        _opt("duration", 120),
        _opt("instructions", 500),
    ],
)

VerifiedInvestigationDto = Dto(
    "VerifiedInvestigationDto",
    [
        Field("rawName", [IsString(), MaxLength(200)]),
        _opt("normalizedName", 200),
        _opt("reason", 500),
        _opt("instructions", 500),
    ],
)

VerifyPrescriptionDto = Dto(
    "VerifyPrescriptionDto",
    [
        Field("medications", [IsArray()], nested=VerifiedMedicationDto, nested_each=True),
        Field("investigations", [IsArray()], nested=VerifiedInvestigationDto, nested_each=True),
        _opt("note", 1000),
    ],
)

PrescriptionDecisionDto = Dto(
    "PrescriptionDecisionDto",
    [Field("reason", [IsString(), MaxLength(500)]), _opt("note", 1000)],
)

PrescriptionReminderContextDto = Dto(
    "PrescriptionReminderContextDto",
    [
        Field("medicine_name", [IsString()]),
        Field(
            "reminder_times",
            [IsArray(), ArrayMaxSize(4), Each(IsString()), Each(Matches(r"^(?:[01]\d|2[0-3]):[0-5]\d$"))],
        ),
    ],
)

RefreshPrescriptionSessionContextDto = Dto(
    "RefreshPrescriptionSessionContextDto",
    [
        Field("prescription_id", [IsUUID()]),
        Field("plan_revision", [IsInt(), Min(1)]),
        Field(
            "reminders",
            [IsArray(), ArrayMaxSize(20)],
            optional=True,
            nested=PrescriptionReminderContextDto,
            nested_each=True,
        ),
    ],
)
