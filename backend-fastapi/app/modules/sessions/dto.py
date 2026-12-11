"""src/sessions/dto/create-session.dto.ts"""

from app.core.validation import Dto, Field, IsNotEmpty, IsString, IsUUID

CreateSessionDto = Dto(
    "CreateSessionDto",
    [
        Field("external_id", [IsString()], optional=True),
        Field("subject_abha_ref", [IsString()], optional=True),
        Field("speaker", [IsString(), IsNotEmpty()]),
        Field("device_class", [IsString()], optional=True),
        Field("locale_hint", [IsString()], optional=True),
        Field("assist_context_id", [IsString()], optional=True),
        Field("consent_artefact_id", [IsUUID()], optional=True),
    ],
)
