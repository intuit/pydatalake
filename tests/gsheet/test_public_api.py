"""Verify gsheet entry points are exposed on the package."""

import pydatalake


def test_read_gsheet_is_accessible_from_package():
    assert callable(pydatalake.read_gsheet)


def test_to_gsheet_is_accessible_from_package():
    assert callable(pydatalake.to_gsheet)


def test_subpackage_reexports():
    from pydatalake.gsheet import read_gsheet, to_gsheet

    assert callable(read_gsheet)
    assert callable(to_gsheet)
