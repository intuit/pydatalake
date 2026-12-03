"""Tests for pydatalake version and config --purge / default-show commands."""

from unittest.mock import patch

import pytest

from pydatalake.cli import main


def _run_main(argv):
    """Run CLI main() with the given argv list."""
    with patch("sys.argv", ["pydatalake"] + argv):
        try:
            main()
        except SystemExit as exc:
            if exc.code != 0:
                raise


# ---------------------------------------------------------------------------
# pydatalake version
# ---------------------------------------------------------------------------


def test_version_prints_version(capsys):
    with patch("pydatalake.cli.maintenance.version.pkg_version", return_value="1.2.3"):
        _run_main(["version"])
    assert "1.2.3" in capsys.readouterr().out  # value goes to stdout


def test_version_flag_prints_version(capsys):
    with patch("pydatalake.cli.maintenance.version.pkg_version", return_value="1.2.3"):
        _run_main(["--version"])
    assert "1.2.3" in capsys.readouterr().out


def test_version_short_flag_prints_version(capsys):
    with patch("pydatalake.cli.maintenance.version.pkg_version", return_value="1.2.3"):
        _run_main(["-V"])
    assert "1.2.3" in capsys.readouterr().out


def test_version_error_exits(capsys):
    with patch("pydatalake.cli.maintenance.version.pkg_version", side_effect=Exception("oops")):
        with pytest.raises(SystemExit) as exc:
            _run_main(["version"])
        assert exc.value.code == 1


# ---------------------------------------------------------------------------
# pydatalake config (default to show)
# ---------------------------------------------------------------------------


def test_config_no_args_shows_config(capsys):
    cfg = {"databricks": {"cluster_id": "abc-123", "host": "https://example.com"}}
    with patch("pydatalake.cli.auth.config.load_config", return_value=cfg):
        _run_main(["config"])
    output = capsys.readouterr().err
    assert "abc-123" in output
    assert "example.com" in output


def test_config_no_args_empty_config(capsys):
    with patch("pydatalake.cli.auth.config.load_config", return_value={}):
        _run_main(["config"])
    output = capsys.readouterr().err
    assert "No configuration set" in output


# ---------------------------------------------------------------------------
# pydatalake config --purge
# ---------------------------------------------------------------------------


def test_config_purge_confirmed(tmp_path, capsys):
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('[databricks]\ncluster_id = "abc"\n')
    with (
        patch("pydatalake.cli.auth.config.CONFIG_PATH", config_file),
        patch("pydatalake.cli.auth.config.typer.confirm"),
    ):
        _run_main(["config", "--purge"])
    assert not config_file.exists()
    assert "Deleted" in capsys.readouterr().err


def test_config_purge_with_yes(tmp_path, capsys):
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('[databricks]\ncluster_id = "abc"\n')
    with patch("pydatalake.cli.auth.config.CONFIG_PATH", config_file):
        _run_main(["config", "--purge", "--yes"])
    assert not config_file.exists()
    assert "Deleted" in capsys.readouterr().err


def test_config_purge_aborted(tmp_path, capsys):
    import typer

    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('[databricks]\ncluster_id = "abc"\n')
    with (
        patch("pydatalake.cli.auth.config.CONFIG_PATH", config_file),
        patch("pydatalake.cli.auth.config.typer.confirm", side_effect=typer.Abort),
    ):
        with pytest.raises((SystemExit, typer.Abort)):
            _run_main(["config", "--purge"])
    assert config_file.exists()


def test_config_purge_no_file(tmp_path, capsys):
    config_file = tmp_path / ".pydatalake.toml"
    with patch("pydatalake.cli.auth.config.CONFIG_PATH", config_file):
        _run_main(["config", "--purge"])
    output = capsys.readouterr().err
    assert "No config file to delete" in output
