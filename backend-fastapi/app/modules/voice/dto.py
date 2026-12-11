"""src/voice/dto/voice-tts.dto.ts"""

from app.core.validation import Dto, Field, IsIn, IsNumber, IsString, Max, MaxLength, Min

VoiceTtsDto = Dto(
    "VoiceTtsDto",
    [
        Field("text", [IsString(), MaxLength(2500)]),
        Field("language_code", [IsIn(["hi-IN", "en-IN", "ta-IN", "kn-IN"])]),
        Field("voice_id", [IsIn(["priya", "ishita", "neha"])], optional=True),
        Field("pace", [IsNumber(), Min(0.8), Max(1)], optional=True),
    ],
)
