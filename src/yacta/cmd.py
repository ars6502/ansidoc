import typer
from typing import Optional
from .common import *


def main():
    app = typer.Typer()

    @app.command()
    def run(
        stylesheet: str = typer.Argument(help="Path to CSS-like stylesheet"),
        textfile: str = typer.Argument(help="Path to marked-up text file"),
        language: str = typer.Option(
            "en_US",
            "--language",
            help="Hyphenation language for all non-header selectors (default: en_US)"
        )
    ) -> int:
        """Parse command-line arguments, render the requested files, and return a process exit code.
        Exit code ``0`` indicates success. ``1`` reports a missing file, and ``2``
        reports invalid input such as malformed stylesheet values.
        """
        try:
            render_file(stylesheet, textfile, language)
            return 0
        except FileNotFoundError as e:
            print(f"File not found: {e.filename}", file=sys.stderr)
            return 1
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 2

    app()
