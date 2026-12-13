import pytest

from scripts.prepare_runtime_env import write_environment


def source():
    return {
        "TELEGRAM_BOT_TOKEN": "123456:synthetic-token",
        "TELEGRAM_USER_ID": "42",
        "CLOUDFLARE_API_KEY": "synthetic-key",
        "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
        "GITHUB_SHA": "b" * 40,
        "IMAGE_REF": "ghcr.io/example/eattrack:" + "b" * 40 + "@sha256:" + "c" * 64,
    }


def test_pasted_outer_whitespace_is_trimmed_without_a_mongo_secret(tmp_path):
    values = {key: f" {value}\n" for key, value in source().items()}
    values.update({key: source()[key] for key in ("GITHUB_SHA", "IMAGE_REF")})
    output = tmp_path / "runtime.env"
    write_environment(output, values)
    content = output.read_text()
    assert "TELEGRAM_USER_ID=42\n" in content
    assert "MONGODB_URI=mongodb://mongodb:27017\n" in content


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("TELEGRAM_BOT_TOKEN", ""),
        ("TELEGRAM_USER_ID", "@my-username"),
        ("CLOUDFLARE_ACCOUNT_ID", "not-an-account-id"),
        ("CLOUDFLARE_API_KEY", "secret-first-line\nsecret-second-line"),
    ],
)
def test_error_identifies_field_without_exposing_value(tmp_path, key, bad_value):
    values = {**source(), key: bad_value}
    output = tmp_path / "runtime.env"
    with pytest.raises(ValueError) as error:
        write_environment(output, values)
    assert key in str(error.value)
    if bad_value:
        assert bad_value not in str(error.value)
    assert not output.exists()
