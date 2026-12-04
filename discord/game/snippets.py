"""Python snippets for the "Python Code" guesser.

Each file in code/ starts with a comment header with the three options,
the correct one marked with two hashes, followed by the code to show:

    # a: 3
    ## b: 52
    # c: 100
    print(50+2)

The last line can be a comment with the origin of the snippet:

    # source: https://example.com/where-it-comes-from

It is not shown with the code; if it is a URL it is shown after a correct answer.

An option can span several lines: comment lines that follow it without a
label are appended to it. The header ends at the first line that does not
start with '#'.

Run `python snippets.py` to validate every snippet: each one must have
exactly one correct option, and running it must print that option.
"""

import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(f"bot.{__name__}")

CODE_DIR = Path("code")
LABELS = ("a", "b", "c")
_SOURCE = re.compile(r"^#\s*source:\s*(.*)$", re.IGNORECASE)
_OPTION = re.compile(r"^(#{1,2})\s*([abc])\s*:\s?(.*)$")


@dataclass
class Snippet:
    name: str
    options: dict[str, str]  # label -> expected output
    correct: str  # label of the correct option
    code: str  # code to show, without the header and the source line
    source: str = ""  # where the snippet comes from


def parse(path: Path) -> Snippet:
    lines = path.read_text(encoding="utf-8").splitlines()
    options: dict[str, str] = {}
    correct = None
    last = None
    i = 0
    while i < len(lines) and lines[i].startswith("#"):
        m = _OPTION.match(lines[i])
        if m:
            marks, label, value = m.groups()
            if label in options:
                raise ValueError(f"option '{label}' is repeated")
            options[label] = value.rstrip()
            last = label
            if marks == "##":
                if correct is not None:
                    raise ValueError("more than one correct option (##)")
                correct = label
        elif last is not None:  # continuation of the previous option
            options[last] += "\n" + lines[i].lstrip("#").removeprefix(" ").rstrip()
        i += 1

    if set(options) != set(LABELS):
        raise ValueError(f"expected the options {LABELS}, found {tuple(options)}")
    if correct is None:
        raise ValueError("no correct option (##) found")
    if len(set(options.values())) != len(options):
        raise ValueError("options must be different from each other")
    body = lines[i:]
    while body and not body[-1].strip():
        body.pop()
    source = ""
    if body and (m := _SOURCE.match(body[-1])):
        source = m.group(1).strip()
        body.pop()
    code = "\n".join(body).strip("\n")
    if not code.strip():
        raise ValueError("no code found")
    return Snippet(path.stem, options, correct, code, source)


def load_snippets(directory: Path = CODE_DIR) -> list[Snippet]:
    snippets = []
    for path in sorted(directory.glob("*.py")):
        try:
            snippets.append(parse(path))
        except ValueError as e:
            logger.error("Ignoring snippet %s: %s", path, e)
    return snippets


def validate(directory: Path = CODE_DIR) -> bool:
    """Parse and run every snippet, checking its output matches the correct option."""
    ok = True
    for path in sorted(directory.glob("*.py")):
        try:
            snippet = parse(path)
            result = subprocess.run(
                [sys.executable, "-I", "-c", snippet.code],
                capture_output=True, text=True, timeout=10,
            )
            output = result.stdout.rstrip("\n")
            expected = snippet.options[snippet.correct]
            if result.returncode != 0:
                raise ValueError(f"the code failed: {result.stderr.strip().splitlines()[-1]}")
            if output != expected:
                raise ValueError(f"printed {output!r} but the correct option is {expected!r}")
            print(f"ok    {path.name}")
        except (ValueError, subprocess.TimeoutExpired) as e:
            ok = False
            print(f"FAIL  {path.name}: {e}")
    return ok


if __name__ == "__main__":
    sys.exit(0 if validate() else 1)
