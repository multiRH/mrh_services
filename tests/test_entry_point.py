"""Tests of the package entry point."""

import mrh_services


def test_main_prints_greeting(capsys):
    mrh_services.main()
    assert capsys.readouterr().out.strip() == "Hello from mrh-services!"
