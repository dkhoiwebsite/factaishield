from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "client_src" / "app.bundle.js"
OUTPUT = ROOT / "static" / "js" / "app.bundle.min.js"
OBFUSCATOR = ROOT / "node_modules" / "javascript-obfuscator" / "bin" / "javascript-obfuscator"

PRODUCTION_CONSOLE_GUARD = r"""
(function () {
    if (typeof console === "undefined") return;
    var silent = function () {};
    console.log = silent;
    console.info = silent;
    console.debug = silent;
    console.warn(
        "%c  FACTAI SHIELD | SECURITY NOTICE\n" +
        "  Unauthorized access or misuse may be monitored and restricted.\n" +
        "  Never paste code here that you do not understand.",
        "color:#0284c7;font-weight:bold"
    );
})();
"""

OBFUSCATOR_OPTIONS = (
    "--compact", "true",
    "--control-flow-flattening", "true",
    "--control-flow-flattening-threshold", "0.2",
    "--identifier-names-generator", "hexadecimal",
    "--rename-globals", "false",
    "--string-array", "true",
    "--string-array-encoding", "base64",
    "--string-array-threshold", "1",
    "--string-array-rotate", "true",
    "--string-array-shuffle", "true",
    "--unicode-escape-sequence", "true",
    "--dead-code-injection", "false",
    "--self-defending", "true",
    "--source-map", "false",
)


def escape_non_ascii(code: str) -> str:
    escaped = []
    for character in code:
        codepoint = ord(character)
        if codepoint <= 0x7F:
            escaped.append(character)
        elif codepoint <= 0xFFFF:
            escaped.append(f"\\u{codepoint:04x}")
        else:
            adjusted = codepoint - 0x10000
            high = 0xD800 + (adjusted >> 10)
            low = 0xDC00 + (adjusted & 0x3FF)
            escaped.append(f"\\u{high:04x}\\u{low:04x}")
    return "".join(escaped)


def main() -> int:
    if not SOURCE.is_file():
        raise FileNotFoundError(f"Client source file not found: {SOURCE}")
    if not OBFUSCATOR.is_file():
        raise FileNotFoundError(
            "javascript-obfuscator is not installed; run `npm install` before building."
        )
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js is required to build protected browser assets.")

    source_code = SOURCE.read_text(encoding="utf-8")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="factai-protected-assets-") as temp_dir:
        temp_root = Path(temp_dir)
        bundle_input = temp_root / "app.bundle.js"
        bundle_output = temp_root / "app.bundle.min.js"
        bundle_input.write_text(
            PRODUCTION_CONSOLE_GUARD + "\n" + source_code,
            encoding="utf-8",
            newline="\n",
        )
        subprocess.run(
            [
                node,
                str(OBFUSCATOR),
                str(bundle_input),
                "--output",
                str(bundle_output),
                *OBFUSCATOR_OPTIONS,
            ],
            cwd=ROOT,
            check=True,
        )
        if not bundle_output.is_file() or bundle_output.stat().st_size == 0:
            raise RuntimeError("The obfuscator did not produce a non-empty bundle.")
        bundle_output.write_text(
            escape_non_ascii(bundle_output.read_text(encoding="utf-8")),
            encoding="ascii",
        )

        temporary_output = OUTPUT.with_name(f".{OUTPUT.name}.tmp")
        try:
            shutil.copyfile(bundle_output, temporary_output)
            os.replace(temporary_output, OUTPUT)
        finally:
            temporary_output.unlink(missing_ok=True)

    print(f"Protected browser bundle written to {OUTPUT}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Protected asset build failed: {error}", file=sys.stderr)
        raise SystemExit(1)
