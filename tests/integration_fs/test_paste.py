"""Tests that the openssl command decrypts what is encrypted for it."""

import shutil
import subprocess

import pytest

from nbkp.paste import encrypt_text


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
@pytest.mark.parametrize("text", ["", "echo é\n", "0123456789abcdef" * 500])
def test_openssl_decrypts_it(text: str) -> None:
    content, key = encrypt_text(text)
    result = subprocess.run(
        [
            "openssl",
            "enc",
            "-d",
            "-aes-256-cbc",
            "-pbkdf2",
            "-a",
            "-pass",
            f"pass:{key}",
        ],
        input=content.encode(),
        capture_output=True,
        check=False,
    )
    assert (result.returncode, result.stdout.decode()) == (0, text)
