"""A blank --ip or --domain is a usage error, never an empty match."""

from __future__ import annotations

import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

from scalvs_metatron.cli import main


class BlankSubjectArgumentTests(unittest.TestCase):
    def test_blank_ip_or_domain_is_rejected_before_any_lookup(self) -> None:
        for command in ("annotate", "policy"):
            for option in ("--ip", "--domain"):
                for value in ("", "  ", "\t\n"):
                    for flag in ("--geo-routing", "--no-geo-routing"):
                        argv = [command, flag, option, value]
                        with self.subTest(argv=argv):
                            self._usage_error(argv, option)

    def test_one_good_value_does_not_excuse_a_blank_one(self) -> None:
        self._usage_error(
            ["policy", "--ip", "192.0.2.1", "--domain", ""], "--domain"
        )

    def _usage_error(self, argv: list[str], option: str) -> None:
        out, err = StringIO(), StringIO()
        with mock.patch("scalvs_metatron.cli.load_configured_dataset") as load:
            with redirect_stdout(out), redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    main(argv)
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn(f"argument {option}: value must not be blank", err.getvalue())
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
