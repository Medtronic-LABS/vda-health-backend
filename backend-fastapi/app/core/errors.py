"""Error handling, ported from src/common/global-exception.filter.ts.

Every error leaves the API in one envelope:
    {"error": {"code", "message", "retryable", "patient_safe_message": {"en", "hi"}, "correlation_id", "detail"}}

`HttpError` mirrors NestJS HttpException: it carries a status and a "response" (a string, or an object such as
{"message", "error", "statusCode"}). Raise the helpers (bad_request, unauthorized, ...) exactly where the old code
throws BadRequestException, UnauthorizedException, ... with the same message, so `code` and `detail` come out the same.
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from app.core.config import get_settings
from app.core.jsjson import JSONResponseJS

logger = logging.getLogger("GlobalExceptionFilter")

# Nest built-in exception classes: (status, "error" phrase used in the default response object, exception name)
_NEST_EXCEPTIONS: dict[int, tuple[str, str]] = {
    400: ("Bad Request", "Bad Request Exception"),
    401: ("Unauthorized", "Unauthorized Exception"),
    403: ("Forbidden", "Forbidden Exception"),
    404: ("Not Found", "Not Found Exception"),
    409: ("Conflict", "Conflict Exception"),
    413: ("Payload Too Large", "Payload Too Large Exception"),
    415: ("Unsupported Media Type", "Unsupported Media Type Exception"),
    422: ("Unprocessable Entity", "Unprocessable Entity Exception"),
    500: ("Internal Server Error", "Internal Server Error Exception"),
    503: ("Service Unavailable", "Service Unavailable Exception"),
    504: ("Gateway Timeout", "Gateway Timeout Exception"),
}


class HttpError(Exception):
    """NestJS HttpException equivalent. `response` is what getResponse() would return."""

    def __init__(
        self, response: str | dict[str, Any], status: int, *, nest_builtin: bool = False, code: str | None = None
    ) -> None:
        self.status = status
        self.response = response
        # Approved 2026-12-07: an explicit public code wins over message matching and the status fallback.
        self.code = code
        if isinstance(response, str):
            message = response
        elif isinstance(response.get("message"), str):
            message = response["message"]
        else:
            message = _NEST_EXCEPTIONS.get(status, ("", "Http Exception"))[1] if nest_builtin else "Http Exception"
        self.message = message
        super().__init__(message)


def _builtin(status: int, message: str | list[str] | None, error: str | None = None) -> HttpError:
    phrase = _NEST_EXCEPTIONS[status][0]
    if message is None:
        return HttpError({"message": phrase, "statusCode": status}, status, nest_builtin=True)
    return HttpError({"message": message, "error": error or phrase, "statusCode": status}, status, nest_builtin=True)


def _with_code(err: HttpError, code: str | None) -> HttpError:
    err.code = code
    return err


def bad_request(message: str | list[str] | None = None, *, code: str | None = None) -> HttpError:
    return _with_code(_builtin(400, message), code)


def unauthorized(message: str | None = None, *, code: str | None = None) -> HttpError:
    return _with_code(_builtin(401, message), code)


def forbidden(message: str | None = None, *, code: str | None = None) -> HttpError:
    return _with_code(_builtin(403, message), code)


def not_found(message: str | None = None, *, code: str | None = None) -> HttpError:
    return _with_code(_builtin(404, message), code)


def conflict(message: str | None = None, *, code: str | None = None) -> HttpError:
    return _with_code(_builtin(409, message), code)


def payload_too_large(message: str = "File too large") -> HttpError:
    return _with_code(_builtin(413, message), "FILE_TOO_LARGE")


def service_unavailable(message: str | None = None) -> HttpError:
    return _builtin(503, message)


PUBLIC_CODES = (
    "CONSENT_MISSING",
    "SESSION_NOT_FOUND",
    "SESSION_EXPIRED",
    "SESSION_CLOSED",
    "INVALID_SPEAKER",
    "INVALID_ASSIST_CONTEXT",
    "TENANT_ACCESS_DENIED",
    "IDEMPOTENCY_CONFLICT",
    "INVALID_REQUEST",
    "UPSTREAM_TIMEOUT",
    "TOO_MANY_REQUESTS",
    "RATE_LIMITER_UNAVAILABLE",
    "PRESCRIPTION_EXTRACTION_FAILED",
    "GEMINI_UNAVAILABLE",
    "UNSUPPORTED_FILE",
    "INVALID_FILE",
    "ORCHESTRATION_FAILED",
    "KNOWLEDGE_SERVICE_UNAVAILABLE",
    "PRESCRIPTION_SERVICE_UNAVAILABLE",
    "NO_PATIENT_DATA",
)

_STATUS_CODES = {
    401: "TENANT_ACCESS_DENIED",
    403: "TENANT_ACCESS_DENIED",
    404: "SESSION_NOT_FOUND",
    409: "IDEMPOTENCY_CONFLICT",
    400: "INVALID_REQUEST",
    504: "UPSTREAM_TIMEOUT",
    429: "TOO_MANY_REQUESTS",
    503: "RATE_LIMITER_UNAVAILABLE",
}

PATIENT_SAFE_MESSAGES: dict[str, dict[str, str]] = {
    "CONSENT_MISSING": {"en": "Patient consent is required to proceed.", "hi": "आगे बढ़ने के लिए मरीज की सहमति आवश्यक है।"},
    "SESSION_NOT_FOUND": {"en": "The requested session was not found.", "hi": "अनुरोधित सत्र नहीं मिला।"},
    "SESSION_EXPIRED": {
        "en": "Your active session has expired. Please start a new session.",
        "hi": "आपका सक्रिय सत्र समाप्त हो गया है। कृपया एक नया सत्र शुरू करें।",
    },
    "SESSION_CLOSED": {"en": "This session has already been closed.", "hi": "यह सत्र पहले ही बंद कर दिया गया है।"},
    "INVALID_SPEAKER": {"en": "The specified speaker profile is invalid.", "hi": "निर्दिष्ट वक्ता प्रोफ़ाइल अमान्य है।"},
    "INVALID_ASSIST_CONTEXT": {
        "en": "Assisted conversation requires operational context parameter.",
        "hi": "सहायता प्राप्त बातचीत के लिए परिचालन संदर्भ पैरामीटर की आवश्यकता होती है।",
    },
    "TENANT_ACCESS_DENIED": {
        "en": "Access denied for the requested tenant or subject.",
        "hi": "अनुरोधित किरायेदार या विषय के लिए पहुंच अस्वीकृत।",
    },
    "IDEMPOTENCY_CONFLICT": {
        "en": "An operations conflict occurred due to duplicate request parameters.",
        "hi": "समान अनुरोध मापदंडों के कारण परिचालन संघर्ष हुआ।",
    },
    "INVALID_REQUEST": {"en": "The request parameters are invalid or missing.", "hi": "अनुरोध मापदंड अमान्य या गायब हैं।"},
    "UPSTREAM_TIMEOUT": {
        "en": "Request processing timed out. Please retry.",
        "hi": "अनुरोध प्रसंस्करण का समय समाप्त हो गया। कृपया पुनः प्रयास करें।",
    },
    "TOO_MANY_REQUESTS": {
        "en": "Too many requests. Please slow down and try again later.",
        "hi": "बहुत अधिक अनुरोध। कृपया गति धीमी करें और बाद में पुनः प्रयास करें।",
    },
    "RATE_LIMITER_UNAVAILABLE": {
        "en": "Rate limiter service is currently unavailable. Please try again later.",
        "hi": "दर सीमक सेवा वर्तमान में उपलब्ध नहीं है। कृपया बाद में पुनः प्रयास करें।",
    },
    "PRESCRIPTION_EXTRACTION_FAILED": {
        "en": "We could not read this prescription confidently. Please upload a clearer image or PDF.",
        "hi": "हम इस पर्चे को भरोसे के साथ नहीं पढ़ सके। कृपया अधिक स्पष्ट फोटो या PDF अपलोड करें।",
    },
    "GEMINI_UNAVAILABLE": {
        "en": "Prescription reading service is temporarily unavailable. Please try again.",
        "hi": "पर्चा पढ़ने की सेवा अस्थायी रूप से उपलब्ध नहीं है। कृपया दोबारा प्रयास करें।",
    },
    "UNSUPPORTED_FILE": {
        "en": "Please upload a supported PDF, image, TXT, or Markdown file.",
        "hi": "कृपया समर्थित PDF, फोटो, TXT या Markdown फ़ाइल अपलोड करें।",
    },
    "INVALID_FILE": {
        "en": "The selected file is empty or invalid. Please choose another file.",
        "hi": "चुनी गई फ़ाइल खाली या अमान्य है। कृपया दूसरी फ़ाइल चुनें।",
    },
    "INTERNAL_SERVER_ERROR": {
        "en": "A temporary system issue occurred. Please try again later.",
        "hi": "एक अस्थायी सिस्टम समस्या उत्पन्न हुई। कृपया बाद में पुनः प्रयास करें।",
    },
    "ORCHESTRATION_FAILED": {"en": "Unable to process your request.", "hi": "आपके अनुरोध पर कार्रवाई करने में असमर्थ।"},
    "KNOWLEDGE_SERVICE_UNAVAILABLE": {
        "en": "Knowledge service is temporarily unavailable.",
        "hi": "ज्ञान सेवा अस्थायी रूप से उपलब्ध नहीं है।",
    },
    "PRESCRIPTION_SERVICE_UNAVAILABLE": {
        "en": "Prescription service is temporarily unavailable.",
        "hi": "पर्चा सेवा अस्थायी रूप से उपलब्ध नहीं है।",
    },
    # ---- Codes approved 2026-12-07 (contract v1 review). DRAFT wording: needs Dr. Garima's review. ----
    "INVALID_CREDENTIALS": {"en": "The mobile number or mPIN is incorrect.", "hi": "मोबाइल नंबर या mPIN गलत है।"},
    "ACCOUNT_LOCKED": {
        "en": "Too many wrong attempts. Please try again after 15 minutes.",
        "hi": "बहुत अधिक गलत प्रयास हुए। कृपया 15 मिनट बाद फिर से प्रयास करें।",
    },
    "PHONE_ALREADY_REGISTERED": {
        "en": "An account already exists for this mobile number.",
        "hi": "इस मोबाइल नंबर से पहले से एक खाता बना हुआ है।",
    },
    "TURN_IN_PROGRESS": {
        "en": "Your previous message is still being answered. Please wait a moment.",
        "hi": "आपके पिछले संदेश का उत्तर अभी तैयार हो रहा है। कृपया थोड़ा इंतज़ार करें।",
    },
    "FILE_TOO_LARGE": {
        "en": "The file is too large. Please choose a file smaller than 10 MB.",
        "hi": "फ़ाइल बहुत बड़ी है। कृपया 10 MB से छोटी फ़ाइल चुनें।",
    },
    "REPORT_NOT_FOUND": {"en": "This report was not found.", "hi": "यह रिपोर्ट नहीं मिली।"},
    "PRESCRIPTION_NOT_FOUND": {"en": "This prescription was not found.", "hi": "यह पर्चा नहीं मिला।"},
    "TURN_NOT_FOUND": {"en": "This message was not found.", "hi": "यह संदेश नहीं मिला।"},
    "MEDICATION_NOT_FOUND": {
        "en": "This medicine was not found in your records.",
        "hi": "यह दवा आपके रिकॉर्ड में नहीं मिली।",
    },
    "SCHEME_NOT_FOUND": {"en": "This scheme was not found.", "hi": "यह योजना नहीं मिली।"},
    "SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE": {
        "en": "This scheme is not available in your state.",
        "hi": "यह योजना आपके राज्य में उपलब्ध नहीं है।",
    },
    "PATIENT_CONTEXT_NOT_FOUND": {"en": "Patient details were not found.", "hi": "मरीज़ की जानकारी नहीं मिली।"},
    "NO_PATIENT_DATA": {
        "en": "This information is not available in your records.",
        "hi": "यह जानकारी आपके रिकॉर्ड में उपलब्ध नहीं है।",
    },
}


def build_error_payload(exc: BaseException, correlation_id: str) -> tuple[int, dict[str, Any], str]:
    """Returns (status, payload, internal message). Same branching as GlobalExceptionFilter.catch()."""
    status = 500
    code = "INTERNAL_SERVER_ERROR"
    message = "An unexpected error occurred."
    detail: Any = {}

    if isinstance(exc, HttpError):
        status = exc.status
        resp = exc.response
        if isinstance(resp, str):
            message = resp
        else:
            message = resp.get("message") or exc.message
            detail = resp.get("detail") or resp
        matched = next(
            (
                c
                for c in PUBLIC_CODES
                if message == c
                or (exc.message and c in exc.message)
                or (isinstance(resp, dict) and resp.get("error") == c)
            ),
            None,
        )
        if exc.code:
            code = exc.code
        elif matched:
            code = matched
        elif status in _STATUS_CODES:
            code = _STATUS_CODES[status]
    else:
        message = str(exc)

    if code == "SESSION_EXPIRED":
        status = get_settings().session_expired_http_status or 410

    safe = PATIENT_SAFE_MESSAGES.get(code) or PATIENT_SAFE_MESSAGES["INTERNAL_SERVER_ERROR"]
    retryable = code in ("UPSTREAM_TIMEOUT", "PRESCRIPTION_EXTRACTION_FAILED", "GEMINI_UNAVAILABLE") or status >= 500
    payload = {
        "error": {
            "code": code,
            "message": safe["en"],
            "retryable": retryable,
            "patient_safe_message": safe,
            "correlation_id": correlation_id,
            "detail": detail or {},
        }
    }
    internal = message if isinstance(message, str) else str(message)
    return status, payload, internal


async def http_error_handler(request: Request, exc: Exception) -> Response:
    correlation_id = getattr(request.state, "correlation_id", None) or "unknown"
    status, payload, internal = build_error_payload(exc, correlation_id)
    log = (
        f"VDA Error: code={payload['error']['code']} status={status} correlationId={correlation_id} message={internal}"
    )
    if isinstance(exc, HttpError):
        logger.error(log)
    else:
        logger.exception(log, exc_info=exc)
    response = JSONResponseJS(payload, status_code=status)
    # Headers a guard set before throwing (e.g. X-RateLimit-*) survive, as they do on the Express response.
    for key, value in getattr(request.state, "pending_headers", {}).items():
        response.headers[key] = value
    return response


def status_phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""
