"""Tests for local ↔ Databricks notebook converter."""

from pathlib import Path

import pytest

from pydatalake.dbx._convert import dbx_to_local, local_to_dbx

EXAMPLES_DIR = Path(__file__).parent.parent / "examples"


class TestLocalToDbx:
    def test_basic(self):
        """Simple script with # %% cells converts correctly."""
        local = "# %% Setup\nimport os\n\n# %% Run\nprint('hello')\n"
        result = local_to_dbx(local)
        assert result.startswith("# Databricks notebook source\n")
        assert "# COMMAND ----------" in result
        assert "# Setup" in result
        assert "import os" in result
        assert "# Run" in result
        assert "print('hello')" in result

    def test_with_docstring(self):
        """Module docstring becomes a MAGIC %md cell."""
        local = '"""\nMy notebook title.\n\nSome description here.\n"""\n\n# %% Code\nx = 1\n'
        result = local_to_dbx(local)
        assert "# MAGIC %md" in result
        assert "# MAGIC My notebook title." in result
        assert "# MAGIC Some description here." in result
        assert "# COMMAND ----------" in result
        assert "# Code" in result
        assert "x = 1" in result

    def test_cell_titles(self):
        """# %% Title becomes # Title comment at top of cell."""
        local = "# %% My Section\ncode = True\n"
        result = local_to_dbx(local)
        assert "# My Section\ncode = True" in result

    def test_writes_file(self, tmp_path):
        """dest param writes to disk."""
        local = "# %% Test\nx = 1\n"
        out = tmp_path / "output.py"
        result = local_to_dbx(local, dest=out)
        assert out.exists()
        assert out.read_text() == result

    def test_reads_file(self, tmp_path):
        """Accepts a file path as source."""
        src = tmp_path / "input.py"
        src.write_text("# %% Cell\nprint(1)\n")
        result = local_to_dbx(src)
        assert "# Databricks notebook source" in result
        assert "# Cell" in result

    def test_no_cell_markers(self):
        """Script without # %% still converts."""
        local = "import os\nprint('hi')\n"
        result = local_to_dbx(local)
        assert result.startswith("# Databricks notebook source\n")
        assert "import os" in result


class TestDbxToLocal:
    def test_basic(self):
        """Basic DBX notebook converts to local format."""
        dbx = (
            "# Databricks notebook source\n"
            "\n"
            "# COMMAND ----------\n"
            "\n"
            "import os\n"
            "\n"
            "# COMMAND ----------\n"
            "\n"
            "print('hello')\n"
        )
        result = dbx_to_local(dbx)
        assert "# Databricks notebook source" not in result
        assert "# COMMAND ----------" not in result
        assert "import os" in result
        assert "print('hello')" in result

    def test_strips_preamble(self):
        """Removes %pip install and dbutils lines."""
        dbx = (
            "# Databricks notebook source\n"
            "%pip install somepackage\n"
            "dbutils.library().restartPython()\n"
            "\n"
            "# COMMAND ----------\n"
            "\n"
            "x = 1\n"
        )
        result = dbx_to_local(dbx)
        assert "%pip install" not in result
        assert "dbutils.library().restartPython()" not in result
        assert "x = 1" in result

    def test_magic_md_to_docstring(self):
        """First MAGIC %md cell becomes a module docstring."""
        dbx = (
            "# Databricks notebook source\n"
            "\n"
            "# MAGIC %md\n"
            "# MAGIC # Title\n"
            "# MAGIC\n"
            "# MAGIC Description\n"
            "\n"
            "# COMMAND ----------\n"
            "\n"
            "x = 1\n"
        )
        result = dbx_to_local(dbx)
        assert '"""' in result
        assert "# Title" in result
        assert "Description" in result

    def test_reads_file(self, tmp_path):
        """Accepts a file path as source."""
        src = tmp_path / "notebook.py"
        src.write_text("# Databricks notebook source\n\nx = 1\n")
        result = dbx_to_local(src)
        assert "x = 1" in result

    def test_writes_file(self, tmp_path):
        """dest param writes to disk."""
        dbx = "# Databricks notebook source\n\nx = 1\n"
        out = tmp_path / "output.py"
        result = dbx_to_local(dbx, dest=out)
        assert out.exists()
        assert out.read_text() == result


class TestRoundtrip:
    def test_roundtrip_simple(self):
        """dbx_to_local(local_to_dbx(script)) preserves content."""
        local = (
            '"""\n'
            "My notebook.\n"
            "\n"
            "Description here.\n"
            '"""\n'
            "\n"
            "# %% Setup\n"
            "import os\n"
            "\n"
            "# %% Run\n"
            "print('hello')\n"
        )
        converted = local_to_dbx(local)
        roundtripped = dbx_to_local(converted)

        # Core content should be preserved
        assert "My notebook." in roundtripped
        assert "import os" in roundtripped
        assert "print('hello')" in roundtripped
        assert '"""' in roundtripped
        assert "# %%" in roundtripped


class TestExampleFiles:
    @pytest.fixture
    def local_example(self):
        path = EXAMPLES_DIR / "env_demo_local.py"
        if not path.exists():
            pytest.skip("Example file not found")
        return path.read_text()

    @pytest.fixture
    def dbx_example(self):
        path = EXAMPLES_DIR / "env_demo_dbx.py"
        if not path.exists():
            pytest.skip("Example file not found")
        return path.read_text()

    def test_local_to_dbx_example(self, local_example):
        """Converting the local example produces valid DBX format."""
        result = local_to_dbx(local_example)
        assert result.startswith("# Databricks notebook source\n")
        assert "# COMMAND ----------" in result
        assert "# MAGIC %md" in result
        assert "DataFetcher" in result
        assert "matplotlib" in result

    def test_dbx_to_local_example(self, dbx_example):
        """Converting the DBX example produces valid local format."""
        result = dbx_to_local(dbx_example)
        assert "# Databricks notebook source" not in result
        assert "# COMMAND ----------" not in result
        assert "%pip install" not in result
        assert "dbutils.library().restartPython()" not in result
        assert "DataFetcher" in result
        assert "# %%" in result

    def test_local_to_dbx_file_path(self):
        """Can convert using file path directly."""
        path = EXAMPLES_DIR / "env_demo_local.py"
        if not path.exists():
            pytest.skip("Example file not found")
        result = local_to_dbx(path)
        assert result.startswith("# Databricks notebook source\n")
