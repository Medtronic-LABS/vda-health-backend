"""DTOs declared in src/escalation/escalation.controller.ts."""

from app.core.validation import Dto, Field, IsIn, IsNotEmpty, IsString, MaxLength

ReviewClinicalEscalationDto = Dto(
    "ReviewClinicalEscalationDto",
    [
        Field("outcome", [IsIn(["TRUE_POSITIVE", "FALSE_POSITIVE", "ANNOTATED"])]),
        Field("note", [IsString()], optional=True),
    ],
)

ReviewClinicalResponseDto = Dto(
    "ReviewClinicalResponseDto",
    [
        Field("decision", [IsIn(["APPROVED", "CORRECTED", "ANNOTATED"])]),
        Field("note", [IsString()], optional=True),
        Field("correctedResponse", [IsString()], optional=True),
    ],
)

SendClinicianMessageDto = Dto(
    "SendClinicianMessageDto",
    [Field("message", [IsString(), IsNotEmpty(), MaxLength(4000)])],
)
