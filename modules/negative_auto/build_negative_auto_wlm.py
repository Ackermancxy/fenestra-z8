#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build the standalone Negative Auto WLM for Z8 C3.11."""
import argparse
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCES = (
    "source.c", "card.c", "manage.c", "negative.c", "sample.c",
    "meter.c", "preview.c", "crop.c", "jpeg_decoder.c",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="new build directory within the repository")
    args = parser.parse_args()
    command = [sys.executable, "-B", str(ROOT / "host/build_sdk_module.py"),
               str(HERE / "module.c")]
    for name in SOURCES:
        command += ["--source", str(HERE / name)]
    command += ["--target", "z8-c311", "--id", "negative_auto",
                "--output-dir", str(args.output_dir.resolve()), "--optimize", "s",
                "--native-stack-bytes", "65536", "--user-stack-bytes", "32768"]
    subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
