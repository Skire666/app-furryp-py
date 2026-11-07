"""FUR402: modules found on the disk, and the warning of a pattern that names none.

A wrong ``source-roots`` names the files otherwise than the imports do: every
contract then stays silent. The warning makes it visible (SPEC FUR402).
"""

import json
import unittest
from typing import Any

from furryp.core.project import ProjectContext
from furryp.rules.contracts import missing_modules
from tests.support import (
    CONFIG,
    PYPROJECT,
    TempDirTestCase,
    make_settings,
    run_main,
    unreadable_directory,
    write_files,
)

TREE = {
    "app/__init__.py": "",
    "app/views/main.py": "",
    "app/models.py": "",
    "src/lib/core.py": "",
    "__src__/views/main.py": "",
}
VIEWS = {
    "type": "forbidden",
    "name": "view-imports",
    "source": ["views"],
    "forbidden": ["models"],
}
ALL_PASSED = "All checks passed!\n"


def missing(contract: str, pattern: str, roots: str) -> str:
    """Return the warning of a pattern that names no module."""
    return (
        f"Contract `{contract}` (layer-violation): `{pattern}` "
        f"matches no module under source-roots {roots}"
    )


class HasModuleTest(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        write_files(self.root, TREE)

    def project(self, *roots: str) -> ProjectContext:
        """Return the project of ``self.root`` with these source roots."""
        return ProjectContext(self.root, tuple(self.root / item for item in roots))

    def test_a_package_or_a_module(self) -> None:
        project = self.project(".")
        for pattern in ("app", "app.views", "app.views.main", "app.models"):
            with self.subTest(pattern=pattern):
                self.assertTrue(project.has_module(pattern))

    def test_a_member_or_a_typo_is_not_a_module(self) -> None:
        project = self.project(".")
        for pattern in ("app.models.User", "app.modles", "app.views.main.run"):
            with self.subTest(pattern=pattern):
                self.assertFalse(project.has_module(pattern))

    def test_a_joker_stands_for_one_segment(self) -> None:
        project = self.project(".")
        for pattern, expected in (
            ("app.*", True),
            ("*.views", True),
            ("*.*.main", True),
            ("app.*.*.x", False),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(project.has_module(pattern), expected)

    def test_names_are_compared_exactly(self) -> None:
        """Even where the file system ignores case, as Python imports names."""
        project = self.project(".")
        for pattern in ("App", "app.Views", "", "app..views", "app.__init__"):
            with self.subTest(pattern=pattern):
                self.assertFalse(project.has_module(pattern))

    def test_a_deeper_root_renames_what_it_holds(self) -> None:
        for roots in ((".", "src"), ("src", ".")):
            with self.subTest(roots=roots):
                project = self.project(*roots)
                self.assertTrue(project.has_module("lib.core"))
                self.assertFalse(project.has_module("src.lib"))
                self.assertFalse(project.has_module("src"))
        self.assertTrue(self.project(".").has_module("src.lib"))

    def test_the_root_holds_the_first_segment(self) -> None:
        self.assertFalse(self.project(".").has_module("views"))
        self.assertTrue(self.project("__src__").has_module("views"))

    def test_a_missing_root_or_an_unreadable_directory(self) -> None:
        self.assertFalse(self.project("missing").has_module("app"))
        with unreadable_directory(self.root / "app"):
            self.assertTrue(self.project(".").has_module("app"))
            self.assertFalse(self.project(".").has_module("app.views"))


class ContractWarningsTest(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        write_files(self.root, TREE)

    def warnings(self, *contracts: dict[str, Any], **options: object) -> list[str]:
        """Return the warnings of ``contracts`` with these FUR402 options."""
        data = {key.replace("_", "-"): value for key, value in options.items()}
        rule = {"contracts": list(contracts), **data}
        settings = make_settings({"rules": {"layer-violation": rule}})
        return [item.message for item in missing_modules(self.root, settings.rules)]

    def test_a_root_that_does_not_give_the_names_of_the_imports(self) -> None:
        self.assertEqual(
            self.warnings(VIEWS, source_roots=["."]),
            [missing("view-imports", "views", '["."]')],
        )
        self.assertEqual(self.warnings(VIEWS, source_roots=["__src__"]), [])

    def test_the_roots_are_cited_as_configured(self) -> None:
        self.assertEqual(
            self.warnings(VIEWS), [missing("view-imports", "views", '[".", "src"]')]
        )

    def test_forbidden_may_name_a_library_or_a_member(self) -> None:
        contract = {
            "type": "forbidden",
            "name": "pure",
            "source": ["app"],
            "forbidden": ["tkinter", "app.models.User", "app.modles"],
        }
        self.assertEqual(self.warnings(contract), [])

    def test_every_layer_and_every_module_in_the_order_written(self) -> None:
        layers = {
            "type": "layers",
            "name": "stack",
            "layers": ["app.api", ["app.views", "app.jobs"], "app"],
        }
        independence = {
            "type": "independence",
            "name": "apart",
            "modules": ["app.views", "app.billing"],
        }
        self.assertEqual(
            self.warnings(layers, independence),
            [
                missing("stack", "app.api", '[".", "src"]'),
                missing("stack", "app.jobs", '[".", "src"]'),
                missing("apart", "app.billing", '[".", "src"]'),
            ],
        )

    def test_a_pattern_is_cited_once_per_contract(self) -> None:
        twice = {**VIEWS, "source": ["views", "views"]}
        other = {**VIEWS, "name": "other"}
        self.assertEqual(
            self.warnings(twice, other, source_roots=["."]),
            [
                missing("view-imports", "views", '["."]'),
                missing("other", "views", '["."]'),
            ],
        )

    def test_without_contract_nothing_is_read(self) -> None:
        self.assertEqual(self.warnings(), [])


class CheckWarningTest(TempDirTestCase):
    """The warning goes to stderr and leaves the exit code alone."""

    WARNING = "warning: " + missing("view-imports", "views", '["."]') + "\n"

    def setUp(self) -> None:
        super().setUp()
        write_files(
            self.root,
            {
                PYPROJECT: "",
                "__src__/views/main.py": "from models.user import User\n",
                "__src__/models/user.py": "X = 1\n",
            },
        )

    def configure(self, roots: list[str]) -> None:
        """Write a ``furryp.json`` with the contract ``VIEWS`` and these roots."""
        rule = {"source-roots": roots, "contracts": [VIEWS]}
        write_files(self.root, {CONFIG: json.dumps({"rules": {"layer-violation": rule}})})

    def test_a_wrong_root_is_a_warning_not_a_violation(self) -> None:
        self.configure(["."])
        self.assertEqual(run_main(["check"], self.root), (0, ALL_PASSED, self.WARNING))

    def test_the_right_root_finds_the_violation(self) -> None:
        self.configure(["__src__"])
        code, out, err = run_main(["check"], self.root)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("layer-violation [FUR402]", out)

    def test_once_per_run_whatever_the_mode(self) -> None:
        self.configure(["."])
        for args in (["--statistics"], ["--diff"], ["--fix"]):
            with self.subTest(args=args):
                _, _, err = run_main(["check", *args], self.root)
                self.assertEqual(err, self.WARNING)

    def test_the_report_shows_it_too(self) -> None:
        self.configure(["."])
        code, out, err = run_main(["check", "--report-html", "out.html"], self.root)
        self.assertEqual((code, out, err), (0, "", self.WARNING))
        text = (self.root / "out.html").read_text(encoding="utf-8")
        self.assertIn("contract patterns that match no module: 1.", text)
        self.assertIn("<code>view-imports</code>: <code>views</code>", text)

    def test_the_report_has_no_banner_with_the_right_root(self) -> None:
        self.configure(["__src__"])
        run_main(["check", "--report-html", "out.html"], self.root)
        text = (self.root / "out.html").read_text(encoding="utf-8")
        self.assertNotIn("contract patterns", text)

    def test_not_when_the_rule_is_not_selected(self) -> None:
        self.configure(["."])
        for args in (["--select", "FUR101"], ["--ignore", "layer-violation"]):
            with self.subTest(args=args):
                self.assertEqual(
                    run_main(["check", *args], self.root), (0, ALL_PASSED, "")
                )

    def test_not_with_show_settings(self) -> None:
        self.configure(["."])
        _, _, err = run_main(["check", "--show-settings"], self.root)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
