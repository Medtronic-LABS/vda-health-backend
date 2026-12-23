"""DATABASE_SSL, as the NestJS database config read it: exactly "true" turns on SSL without certificate checks."""

import ssl

import pytest

from app.core.db import ssl_option
from tests.conftest import make_settings


@pytest.mark.parametrize("value", ["false", "TRUE", "True", "1", ""])
def test_anything_but_lowercase_true_means_no_ssl(value: str) -> None:
    assert ssl_option(make_settings(DATABASE_SSL=value)) is False


def test_unset_means_no_ssl() -> None:
    assert ssl_option(make_settings()) is False


def test_true_encrypts_without_verifying_the_certificate() -> None:
    context = ssl_option(make_settings(DATABASE_SSL="true"))
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_NONE
    assert context.check_hostname is False
