"""Tests for the Instagram token expiry and renewal scripts."""

import importlib.util
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SCRIPTS = Path(__file__).parent.parent / "scripts"
DAY = 86400


def load(name, monkeypatch, tmp_path):
    # The renewal script opens a log file in the cwd and imports pynacl, which
    # is only installed in the renewal workflow.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "nacl", MagicMock())
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checker(monkeypatch, tmp_path):
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token")
    return load("check_token_expiry", monkeypatch, tmp_path)


@pytest.fixture
def renewer(monkeypatch, tmp_path):
    monkeypatch.setenv("INSTAGRAM_ACCESS_TOKEN", "token")
    monkeypatch.setenv("FACEBOOK_APP_SECRET", "secret")
    return load("renew_instagram_token", monkeypatch, tmp_path)


def debug_token(expires_days=None, data_access_days=None, is_valid=True):
    """Mock a debug_token response; None means the deadline is 0 (never)."""

    def stamp(days):
        return 0 if days is None else int(time.time() + days * DAY + 60)

    response = MagicMock(status_code=200)
    response.json.return_value = {
        "data": {
            "is_valid": is_valid,
            "expires_at": stamp(expires_days),
            "data_access_expires_at": stamp(data_access_days),
        }
    }
    return patch("requests.get", return_value=response)


@pytest.mark.parametrize("days", [0, 5, 60])
def test_daily_check_passes_while_token_is_valid(checker, days):
    with debug_token(data_access_days=days):
        checker.main()


def test_daily_check_warns_when_deadline_is_close(checker, capsys):
    with debug_token(data_access_days=5):
        checker.main()
    assert "::warning::" in capsys.readouterr().out


def test_daily_check_fails_once_deadline_has_passed(checker):
    with debug_token(data_access_days=-1), pytest.raises(SystemExit) as exc:
        checker.main()
    assert exc.value.code == 1


def test_daily_check_fails_when_token_is_invalid(checker):
    with debug_token(is_valid=False), pytest.raises(SystemExit) as exc:
        checker.main()
    assert exc.value.code == 1


@pytest.mark.parametrize("days", [-1, 5])
def test_renewal_fails_when_page_token_data_access_is_ending(renewer, capsys, days):
    with debug_token(data_access_days=days), pytest.raises(SystemExit) as exc:
        renewer.main()
    assert exc.value.code == 1
    assert "re-bootstrap needed" in capsys.readouterr().out


@pytest.mark.parametrize("days", [None, 60])
def test_renewal_passes_when_page_token_data_access_is_not_close(renewer, days):
    with debug_token(data_access_days=days):
        renewer.main()


def test_renewal_still_renews_user_token_before_failing(renewer):
    with debug_token(expires_days=20, data_access_days=5), patch.object(
        renewer, "renew_access_token", return_value="new"
    ), patch.object(
        renewer, "update_github_secret", return_value=True
    ) as update, pytest.raises(
        SystemExit
    ):
        renewer.main()
    update.assert_called_once_with("new")
