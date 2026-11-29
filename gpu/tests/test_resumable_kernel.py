"""Check that particles paused by the resumable kernel give the same results as an unpaused run.

Run with Python 3.9+ and a published GRAL build:
    python gpu/tests/test_resumable_kernel.py /path/to/publish/GRAL.dll
Use --backend cuda for NVIDIA. It needs a working GPU runtime; the GPU does not need the display watchdog,
because INU_GPU_RESUME_STEP_BUDGET and INU_GPU_FORCE_ADAPTIVE force the pauses.
The project is the transient flat-terrain case of test_flow_overlap.py (three situations with residual particles),
with fixed seeds and reproducible sums. Rerun it after every change of gpu/tools/generated.pristine.cu.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from test_flow_overlap import make_case

# label, extra GPU.txt lines, extra variables, whether particles must pause
RUNS = [
    ("unpaused", "", {}, False),
    ("budget_1", "resumable_kernel = 1\n", {"INU_GPU_RESUME_STEP_BUDGET": "1"}, True),
    ("budget_7", "resumable_kernel = 1\n", {"INU_GPU_RESUME_STEP_BUDGET": "7"}, True),
    ("adaptive", "resumable_kernel = 1\n", {"INU_GPU_FORCE_ADAPTIVE": "1"}, None),
]


def environment(extra):
    # Host runtime, compiler, device and cache paths are kept; every other GPU variable comes from the run.
    keep = {"INU_GPU_DEVICE", "INU_GPU_HIP_RUNTIME", "INU_GPU_HIPRTC_DIR", "INU_GPU_NVRTC_DIR", "INU_GPU_CACHE_DIR"}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("INU_GPU_", "INU_GRAL_GPU_")) or key.upper() in keep}
    env.update(extra)
    return env


def run(dll, root, backend, settings, extra):
    comp = make_case(root, False, backend, overlap=False)
    with (comp / "GPU.txt").open("a", encoding="ascii") as stream:
        stream.write(settings)
    result = subprocess.run(["dotnet", str(dll), str(comp)], cwd=comp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=environment(extra), timeout=600, encoding="utf-8", errors="replace")
    if result.returncode or "GPU run summary: 3 situation(s) computed on the GPU, 0 on the CPU" not in result.stdout:
        raise RuntimeError(result.stdout)
    metrics = [json.loads(line) for line in (comp / "GRAL_GPU_metrics.jsonl").read_text("utf-8-sig").splitlines()]
    payloads = {}
    for path in sorted(comp.glob("*.grz")):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                payloads[path.name, name] = hashlib.sha256(archive.read(name)).digest()
    if len(payloads) != 9:
        raise AssertionError(f"Expected nine concentration grids, found {sorted(payloads)}")
    counts = [(row["fresh_particles"], row["residual_particles"]) for row in metrics]
    return payloads, counts, metrics[-1]["result_server_metrics"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--backend", choices=("hip", "cuda"), default="hip")
    args = parser.parse_args()
    dll = args.candidate.resolve(strict=True)
    with tempfile.TemporaryDirectory() as temporary:
        reference = None
        for label, settings, extra, must_pause in RUNS:
            payloads, counts, server = run(dll, Path(temporary) / label, args.backend, settings, extra)
            paused = server.get("resume_launches") or 0
            if must_pause is False and (server.get("resume_active") or paused):
                raise AssertionError(f"{label}: the kernel paused without resumable_kernel = 1")
            if must_pause and not (server.get("resume_active") and paused > 0):
                raise AssertionError(f"{label}: no particle paused (resume_launches {paused})")
            if reference is None:
                reference = payloads, counts
                continue
            if counts != reference[1]:
                raise AssertionError(f"{label}: particle counts {counts} differ from the unpaused run {reference[1]}")
            different = sorted(k for k in payloads.keys() | reference[0].keys() if payloads.get(k) != reference[0].get(k))
            if different:
                raise AssertionError(f"{label} differs from the unpaused run in {different}")
            print(f"{label}: identical to the unpaused run, {paused} resumed launches")
    print(f"PASS: paused {args.backend.upper()} runs gave the same nine concentration grids as the unpaused run")


if __name__ == "__main__":
    main()
