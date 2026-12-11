"""src/conversations/dto/create-turn.dto.ts"""

from app.core.validation import Dto, Field, IsBoolean, IsNotEmpty, IsString, IsUUID

CreateTurnDto = Dto(
    "CreateTurnDto",
    [
        Field("input_text", [IsString(), IsNotEmpty()]),
        Field("speaker", [IsString()], optional=True),
        Field("subject_ref", [IsString()], optional=True),
        Field("modality", [IsString()], optional=True),
        Field("language", [IsString()], optional=True),
        Field("prescription_id", [IsUUID()], optional=True),
        Field("prescription_context_required", [IsBoolean()], optional=True),
        Field("report_id", [IsUUID()], optional=True),
    ],
)
