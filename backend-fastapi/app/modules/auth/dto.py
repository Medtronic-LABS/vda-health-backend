"""Request rules, ported decorator-for-decorator from src/auth/dto/*.dto.ts (see app/core/validation.py)."""

from app.core.validation import Dto, Field, IsIn, IsInt, IsString, Matches, Max, MaxLength, Min, MinLength

_LANGS = ["hi", "en", "ta", "kn"]
_GENDERS = ["male", "female", "other"]

# Patient mPIN. Today exactly 4 digits (team decision 2026-12-07: mPIN, no OTP; format still to be confirmed).
PIN_PATTERN = r"^\d{4}$"
REFRESH_PATTERN = r"^[A-Za-z0-9_-]{43}$"

MobileSignupDto = Dto(
    "MobileSignupDto",
    [
        Field("fullName", [IsString(), MinLength(2), MaxLength(120)]),
        Field("phone", [IsString(), MaxLength(20)]),
        Field("pin", [IsString(), Matches(PIN_PATTERN)]),
        Field("age", [IsInt(), Min(1), Max(120)], to_number=True),
        Field("gender", [IsIn(_GENDERS)]),
        Field("state", [IsString(), MinLength(2), MaxLength(100)]),
        Field("district", [IsString(), MinLength(1), MaxLength(100)]),
        Field("language", [IsIn(_LANGS)], optional=True),
        Field("preferredLanguage", [IsIn(_LANGS)], optional=True),
        Field("abhaNumber", [IsString(), MaxLength(50)], optional=True),
    ],
)

MobileLoginDto = Dto(
    "MobileLoginDto",
    [
        Field("phone", [IsString(), MaxLength(20)]),
        Field("pin", [IsString(), Matches(PIN_PATTERN)]),
    ],
)

UpdateMobileProfileDto = Dto(
    "UpdateMobileProfileDto",
    [
        Field("fullName", [IsString(), MinLength(2), MaxLength(120)], optional=True),
        Field("age", [IsInt(), Min(1), Max(120)], optional=True, to_number=True),
        Field("gender", [IsIn(_GENDERS)], optional=True),
        Field("state", [IsString(), MinLength(2), MaxLength(100)], optional=True),
        Field("district", [IsString(), MinLength(1), MaxLength(100)], optional=True),
        Field("language", [IsIn(_LANGS)], optional=True),
        Field("preferredLanguage", [IsIn(_LANGS)], optional=True),
        Field("abhaNumber", [IsString(), MaxLength(50)], optional=True),
    ],
)

MobileRefreshDto = Dto(
    "MobileRefreshDto",
    [
        Field("refreshToken", [IsString(), Matches(REFRESH_PATTERN)]),
    ],
)

MobileRotateDto = Dto(
    "MobileRotateDto",
    [
        Field("nextRefreshToken", [IsString(), Matches(REFRESH_PATTERN)]),
    ],
    parent=MobileRefreshDto,
)
