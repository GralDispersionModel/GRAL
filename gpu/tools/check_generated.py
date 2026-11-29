"""Check that gpu/runtime/generated.cu is make_resumable.py applied to gpu/tools/generated.pristine.cu.

Run with Python 3.9+ from any folder:
    python gpu/tools/check_generated.py
Use --write to regenerate gpu/runtime/generated.cu instead of checking it.
Line endings are compared as LF (a Windows checkout may hold CRLF).
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent
PRISTINE = TOOLS / "generated.pristine.cu"
KERNEL = TOOLS.parent / "runtime" / "generated.cu"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / "generated.cu"
        subprocess.run([sys.executable, str(TOOLS / "make_resumable.py"), str(PRISTINE), str(output)], check=True)
        generated = output.read_bytes()
    if args.write:
        KERNEL.write_bytes(generated)
        print(f"Wrote {KERNEL}")
        return
    if generated.replace(b"\r\n", b"\n") != KERNEL.read_bytes().replace(b"\r\n", b"\n"):
        sys.exit(f"FAIL: {KERNEL} differs from make_resumable.py applied to {PRISTINE}; edit the pristine kernel and rerun with --write")
    print("PASS: generated.cu matches the regenerated kernel")


if __name__ == "__main__":
    main()
