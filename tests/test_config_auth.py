from __future__ import annotations

import time

import jwt
import pytest

from server.auth import AuthError, User, dev_user_id, mint_token, validate_username, verify_token
from server.config import ConfigError, load_config, read_dotenv
from server.sessions import Sessions
from tests.conftest import SECRET


# ---- config -------------------------------------------------------------------------------


def test_missing_secret_is_an_error():
    with pytest.raises(ConfigError, match="JWT_SECRET"):
        load_config(env={})


def test_port_env_wins_over_cli_and_binds_all_interfaces():
    cfg = load_config(env={"JWT_SECRET": SECRET, "PORT": "8080"}, cli_port=5001)
    assert cfg.port == 8080
    assert cfg.host == "0.0.0.0"


def test_cli_port_and_default_host_without_env_port():
    cfg = load_config(env={"JWT_SECRET": SECRET}, cli_port=5001)
    assert (cfg.host, cfg.port) == ("127.0.0.1", 5001)
    assert load_config(env={"JWT_SECRET": SECRET}).port == 5000


def test_flags_and_ttl():
    cfg = load_config(env={"JWT_SECRET": SECRET, "ALLOW_DEV_LOGIN": "1", "ROOM_EMPTY_TTL_S": "2.5"})
    assert cfg.allow_dev_login is True
    assert cfg.room_empty_ttl_s == 2.5
    assert load_config(env={"JWT_SECRET": SECRET}).allow_dev_login is False
    assert load_config(env={"JWT_SECRET": SECRET}).room_empty_ttl_s == 300


def test_dev_login_on_a_deployed_server_warns(capsys):
    load_config(env={"JWT_SECRET": SECRET, "ALLOW_DEV_LOGIN": "1", "PORT": "8080"})
    assert "ALLOW_DEV_LOGIN" in capsys.readouterr().err
    load_config(env={"JWT_SECRET": SECRET, "ALLOW_DEV_LOGIN": "1"})  # local: no warning
    assert "ALLOW_DEV_LOGIN" not in capsys.readouterr().err


def test_env_example_keeps_dev_login_off():
    from server.config import ROOT

    assert read_dotenv(ROOT / ".env.example").get("ALLOW_DEV_LOGIN") == "0"


def test_bad_port_is_an_error():
    with pytest.raises(ConfigError):
        load_config(env={"JWT_SECRET": SECRET, "PORT": "abc"})


def test_read_dotenv(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# comment\nJWT_SECRET="abc def"\n\nALLOW_DEV_LOGIN=1\nnot a line\n', encoding="utf-8")
    assert read_dotenv(f) == {"JWT_SECRET": "abc def", "ALLOW_DEV_LOGIN": "1"}
    assert read_dotenv(tmp_path / "missing") == {}


# ---- JWT ----------------------------------------------------------------------------------

USER = User("u_test1", "test1")


def test_valid_token_round_trip():
    assert verify_token(mint_token(USER, SECRET), SECRET) == USER


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "not-a-jwt",
        "mock-1700000000000",  # what the old frontend mock produced
        mint_token(USER, "another-secret-" + "y" * 40),
        mint_token(USER, SECRET, now=time.time() - 8 * 24 * 3600),  # expired
        jwt.encode({"sub": "u_x", "username": "x"}, SECRET, algorithm="HS256"),  # no exp
        jwt.encode({"sub": "u_x", "exp": int(time.time()) + 60}, SECRET, algorithm="HS256"),  # no username
    ],
)
def test_bad_tokens_are_refused(token):
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_alg_none_is_refused():
    token = jwt.encode({"sub": "u_x", "username": "x", "exp": int(time.time()) + 60}, None, algorithm="none")
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_username_rules_match_the_client():
    assert validate_username("test_1") is None
    assert validate_username("ab")  # too short
    assert validate_username("a" * 17)  # too long
    assert validate_username("bad name")
    assert validate_username(None)
    assert dev_user_id("Test1") == "u_test1"


# ---- sessions -----------------------------------------------------------------------------


def test_new_socket_replaces_old_one():
    s = Sessions()
    assert s.attach("sid1", USER) is None
    assert s.attach("sid2", USER) == "sid1"
    assert s.sid_for(USER.user_id) == "sid2"
    # The replaced socket's late disconnect must not log the user out.
    assert s.detach("sid1") == (USER, False)
    assert s.is_online(USER.user_id)
    assert s.detach("sid2") == (USER, True)
    assert not s.is_online(USER.user_id)
    assert s.detach("unknown") == (None, False)


def test_read_dotenv_windows_encodings(tmp_path):
    body = "JWT_SECRET=" + "k" * 40 + "\r\nALLOW_DEV_LOGIN=1\r\n"
    expected = {"JWT_SECRET": "k" * 40, "ALLOW_DEV_LOGIN": "1"}
    for name, data in {
        "utf8-bom": body.encode("utf-8-sig"),
        "utf16": body.encode("utf-16"),  # PowerShell 5 `>` redirection
        "plain": body.encode("utf-8"),
    }.items():
        f = tmp_path / name
        f.write_bytes(data)
        assert read_dotenv(f) == expected, name


def test_read_dotenv_export_prefix(tmp_path):
    f = tmp_path / ".env"
    f.write_text("export JWT_SECRET=abc\n")
    assert read_dotenv(f) == {"JWT_SECRET": "abc"}


def test_empty_env_var_does_not_hide_dotenv(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("JWT_SECRET=" + "z" * 40 + "\n")
    monkeypatch.setenv("JWT_SECRET", "")
    monkeypatch.delenv("PORT", raising=False)
    assert load_config(dotenv_path=f).jwt_secret == "z" * 40


def test_missing_secret_error_names_the_file(tmp_path, monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ConfigError, match="no .env file at"):
        load_config(dotenv_path=tmp_path / ".env")
    (tmp_path / ".env").write_text("JWT_SECRET=\n")
    with pytest.raises(ConfigError, match="exists but has no JWT_SECRET"):
        load_config(dotenv_path=tmp_path / ".env")


def test_shell_override_of_dotenv_is_reported(tmp_path, monkeypatch, capsys):
    f = tmp_path / ".env"
    f.write_text("JWT_SECRET=" + "z" * 40 + "\nAWS_REGION=us-west-2\nAWS_SECRET_ACCESS_KEY=fromfile\n")
    monkeypatch.setenv("AWS_REGION", "us-west-1")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fromshell")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    config = load_config(dotenv_path=f)
    assert config.aws_region == "us-west-1"  # the shell still wins (Render relies on that)
    err = capsys.readouterr().err
    assert "AWS_REGION (shell: us-west-1, .env: us-west-2)" in err and "AWS_SECRET_ACCESS_KEY" in err
    assert "fromshell" not in err and "fromfile" not in err
