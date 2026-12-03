"""Check that the resume code in gpu/runtime/generated.cu is what make_resumable.py generates.

Run with Python 3.9+ from any folder:
    python gpu/tools/check_generated.py
make_resumable.py removes the /*resume{*/ ... /*}resume*/ spans and inserts the code again; the result must equal the file.
Use --write to rewrite gpu/runtime/generated.cu with the regenerated code (after a change of the kernel).
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent
KERNEL = TOOLS.parent / "runtime" / "generated.cu"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.write:
        subprocess.run([sys.executable, str(TOOLS / "make_resumable.py"), str(KERNEL)], check=True)
        print(f"Wrote {KERNEL}")
        return
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / "generated.cu"
        subprocess.run([sys.executable, str(TOOLS / "make_resumable.py"), str(KERNEL), str(output)], check=True)
        if output.read_bytes() != KERNEL.read_bytes():
            sys.exit(f"FAIL: the resume code in {KERNEL} differs from make_resumable.py; run with --write after a kernel change")
    print("PASS: generated.cu matches the regenerated kernel")


if __name__ == "__main__":
    main()
