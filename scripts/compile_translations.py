#!/usr/bin/env python3
"""Refresh the message catalogs from the source code.

Extracts every translatable string from ``app/`` (Python and Jinja templates,
see ``babel.cfg`` in the repository root) into ``app/i18n/messages.pot`` and
merges it into each ``app/i18n/locales/<lang>/LC_MESSAGES/messages.po``.

The app reads the ``.po`` files directly (``app/i18n/__init__.py``), so there is
no ``.mo`` compile step. Run from anywhere: ``python scripts/compile_translations.py``.
"""
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BABEL_CFG = BASE_DIR / "babel.cfg"
POT_FILE = BASE_DIR / "app" / "i18n" / "messages.pot"
LOCALES_DIR = BASE_DIR / "app" / "i18n" / "locales"
PYBABEL = [sys.executable, "-m", "babel.messages.frontend"]


def update_pot_file() -> None:
    """Extract translatable strings from the code and templates into the POT file."""
    print("Extracting strings...")
    subprocess.run(
        [*PYBABEL, "extract", "-F", str(BABEL_CFG), "-o", str(POT_FILE), "."],
        cwd=BASE_DIR, check=True,
    )


def update_po_files() -> None:
    """Merge the POT file into every language's .po file (created if missing)."""
    for lang_dir in sorted(LOCALES_DIR.iterdir()):
        if not lang_dir.is_dir():
            continue
        po_file = lang_dir / "LC_MESSAGES" / "messages.po"
        command = "update" if po_file.exists() else "init"
        po_file.parent.mkdir(parents=True, exist_ok=True)
        print(f"{command}: {lang_dir.name}")
        subprocess.run(
            [*PYBABEL, command, "-i", str(POT_FILE), "-o", str(po_file), "-l", lang_dir.name],
            cwd=BASE_DIR, check=True,
        )


def main() -> int:
    if not BABEL_CFG.is_file():
        print(f"Missing {BABEL_CFG}", file=sys.stderr)
        return 1
    try:
        update_pot_file()
        update_po_files()
    except subprocess.CalledProcessError as error:
        print(f"pybabel failed: {error}", file=sys.stderr)
        return error.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
