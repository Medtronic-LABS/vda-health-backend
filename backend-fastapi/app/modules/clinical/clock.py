"""`new Date()` for the clinical-context port: the current UTC time at millisecond precision (JS Dates carry no
microseconds). Tests freeze it by patching `app.modules.clinical.clock.now`."""

from datetime import UTC, datetime


def now() -> datetime:
    d = datetime.now(UTC)
    return d.replace(microsecond=d.microsecond // 1000 * 1000)
