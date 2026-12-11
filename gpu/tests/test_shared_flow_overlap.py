"""Check stationary GPU overlap with buildings and an external GFF cache.

Run with Python 3.9+ and a published GRAL build:
    python gpu/tests/test_shared_flow_overlap.py /path/to/publish/GRAL.dll
"""
import argparse
import math
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from test_flow_overlap import fixture_environment, make_case


ALL_ROWS = (1, 2, 3)
BUILDINGS = ((23, 25), (25, 25))  # zero-based flow cells from the southwest
ROOF = BUILDINGS[1]


def make_stationary_case(root, backend, overlap, cache, mode, geometry=None):
    comp = make_case(root, False, backend, overlap=overlap)
    data = comp / "in.dat"
    lines = data.read_text("ascii").splitlines()
    lines[2] = "1"  # stationary
    lines[4] = "1"  # receptors
    lines[10] = "6"  # sample a receptor volume that partly overlaps a building
    lines[12:14] = ["1,15", "-2"]  # diagnostic wind and building-height output
    data.write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    (comp / "buildings.dat").write_bytes(b"2460,2510,0,8\n2510,2510,0,8\n")
    (comp / "Receptor.dat").write_bytes(b"1\n1,2510,2510,7,Roof\n")
    (comp / "GFF_FilePath.txt").write_text(f"{cache}\n", encoding="utf-8")
    if mode is None:
        (comp / "GRAL_FlowFields.txt").unlink()
    else:
        (comp / "GRAL_FlowFields.txt").write_text(f"{mode}\n", encoding="ascii")
    if geometry is not None:
        (comp / "GRAL_geometries.txt").write_bytes(geometry)
    return comp


def members(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise AssertionError(f"Duplicate ZIP entries in {path}")
        return {name: archive.read(name) for name in names}


def run_stationary(dll, comp, overlap, rows=ALL_ROWS, *, select_range=False, barrier=None, damaged_gff=False):
    command = ["dotnet", str(dll), str(comp)]
    if select_range:
        command.append(f"SITUATIONS:{rows[0]}:{rows[-1]}")
    if barrier is not None:
        barrier.wait(timeout=30)
    run = subprocess.run(command, cwd=comp, env=fixture_environment(), timeout=180,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         encoding="utf-8", errors="replace")
    log = run.stdout
    if (run.returncode or f"GPU run summary: {len(rows)} situation(s) computed on the GPU, 0 on the CPU" not in log
            or "Total number of blocked cells in 2D: 2" not in log
            or (not damaged_gff and "Error when reading file" in log)):
        raise AssertionError(log[-4000:])
    starts = [(int(row), int(field)) for row, field in
              re.findall(r"starts in parallel \(weather (\d+), field (\d+)\)", log)]
    expected = [(row, row) for row in rows[1:]] if overlap else []
    if starts != expected:
        raise AssertionError(f"{comp}: overlap started for {starts}, expected {expected}")

    raster = (comp / "building_heights.txt").read_text("ascii").splitlines()
    heights = {(i, j): float(value) for j, line in enumerate(reversed(raster[6:]))
               for i, value in enumerate(line.split()) if float(value) != 0}
    if set(heights) != set(BUILDINGS) or not all(math.isfinite(value) and value > 0 for value in heights.values()):
        raise AssertionError(f"{comp}: unexpected building heights {heights}")
    receptor = (comp / "ReceptorConcentrations.dat").read_text("utf-8-sig").splitlines()
    if receptor[0].split() != ["Roof"] * 3 or receptor[4].split() != ["7"] * 3:
        raise AssertionError(f"{comp}: wrong receptor name or height {receptor[:6]}")
    receptor_rows = {i: tuple(map(float, line.split())) for i, line in enumerate(receptor[6:], start=1)
                     if line.strip()}
    grz_files = {int(p.stem): p for p in comp.glob("*.grz")}
    if sorted(receptor_rows) != list(rows) or sorted(grz_files) != list(rows):
        raise AssertionError(f"{comp}: wrong receptor/result rows {sorted(receptor_rows)}, {sorted(grz_files)}")

    result = {}
    for row in rows:
        concentrations = members(grz_files[row])
        if len(concentrations) != 3:
            raise AssertionError(f"{comp}: expected three concentration grids in situation {row}")
        for name, data in concentrations.items():
            values = [v for _, _, v in struct.iter_unpack("<iif", memoryview(data)[4:])]
            if (not name.endswith(".con") or data[:4] != struct.pack("<i", -1)
                    or not any(v > 0 for v in values) or not all(math.isfinite(v) and v >= 0 for v in values)):
                raise AssertionError(f"{comp}: invalid sparse concentration grid {name}")
        values = receptor_rows[row]
        if len(values) != 3 or not all(math.isfinite(v) and v >= 0 for v in values):
            raise AssertionError(f"{comp}: invalid receptor concentrations {values}")
        result[row] = (concentrations, values)
    return result, heights


def gff_payloads(cache):
    return {int(path.stem): members(path) for path in cache.glob("*.gff")}


def first_field_computed(case):
    logs = (case / "Computation").glob("Logfile_GRALCore*.txt")
    log = "\n".join(path.read_text("utf-8-sig") for path in logs)
    if "Flow field grid cell nr. in x-direction:" not in log:
        raise AssertionError(f"{case}: missing first wind field diagnostics")
    return "Flow field grid cell nr. in z-direction:" in log


def write_truncated_gff(path, member, payload):
    nz, _, _ = struct.unpack_from("<3i", payload)
    truncated = bytearray(payload[:-2])
    # An incomplete last column must not install any velocity in its corner halo cell.
    struct.pack_into("<h", truncated, len(payload) - (nz + 1) * 6, 12345)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, truncated)
    # Keep both ZIP headers' original uncompressed length so the precheck passes.
    damaged = bytearray(path.read_bytes())
    central = struct.unpack_from("<I", damaged, len(damaged) - 6)[0]
    struct.pack_into("<I", damaged, 22, len(payload))
    struct.pack_into("<I", damaged, central + 24, len(payload))
    path.write_bytes(damaged)


def with_cached_roof_height(geometry, height):
    geometry = bytearray(geometry)
    _, ny, nx, _, _, _, stretch, _ = struct.unpack_from("<5i3f", geometry)
    cell = ROOF[0] * (ny + 1) + ROOF[1]
    if stretch < 0.1 or len(geometry) != 32 + (nx + 1) * (ny + 1) * 12:
        raise AssertionError("Unexpected fixture geometry format")
    # Each cell contains the surface elevation, surface index and building height.
    struct.pack_into("<f", geometry, 32 + cell * 12 + 8, height)
    return geometry


def check(root, dll, backend, mode):
    def cache(label, seeded=()):
        folder = root / label
        folder.mkdir()
        for row in seeded:
            name = f"{row:05}.gff"
            shutil.copyfile(private / name, folder / name)
        return folder

    def case(name, overlap, folder, write_mode, geometry=None, **kwargs):
        comp = make_stationary_case(root / name, backend, overlap, folder, write_mode, geometry)
        return run_stationary(dll, comp, overlap, **kwargs)

    private = cache("serial-cache")
    fresh, heights = case("serial-fresh", False, private, mode)
    if heights != dict.fromkeys(BUILDINGS, 10.8):
        raise AssertionError(f"Unexpected rasterized building heights {heights}")
    fields = gff_payloads(private)
    if sorted(fields) != list(ALL_ROWS) or any(len(field) != 1 for field in fields.values()):
        raise AssertionError(f"{private}: incomplete external GFF cache")
    geometry = (root / "serial-fresh" / "Computation" / "GRAL_geometries.txt").read_bytes()

    cold = cache("parallel-cache")
    if case("parallel-fresh", True, cold, mode) != (fresh, heights) or gff_payloads(cold) != fields:
        raise AssertionError("Overlapped computation changed concentrations, heights or GFF payloads")

    warmed, warm_heights = case("serial-cached", False, private, None, geometry)
    if warm_heights != heights:
        raise AssertionError("Reading the GFF geometry changed building heights")
    if not first_field_computed(root / "serial-fresh") or first_field_computed(root / "serial-cached"):
        raise AssertionError("First field diagnostics do not distinguish computation and a cache hit")
    stamps = {p: p.stat().st_mtime_ns for p in private.glob("*.gff")}
    if case("parallel-cached", True, private, None, geometry) != (warmed, heights):
        raise AssertionError("Overlapped GFF reads changed concentrations or heights")
    if gff_payloads(private) != fields or any(p.stat().st_mtime_ns != stamp for p, stamp in stamps.items()):
        raise AssertionError("Read-only GFF use changed the cache")

    raw_cache = cache("raw-cache")
    for row, entries in fields.items():
        payload, = entries.values()
        (raw_cache / f"{row:05}.gff").write_bytes(payload)
    if (case("raw-gff", True, raw_cache, None, geometry) != (warmed, heights)
            or first_field_computed(root / "raw-gff")):
        raise AssertionError("Legacy raw GFF read differs from a ZIP GFF read")

    if mode == 0:  # legacy format stores velocity by column, including the corner halo
        damaged = cache("damaged-cache")
        (member, payload), = fields[1].items()
        write_truncated_gff(damaged / "00001.gff", member, payload)
        result = case("damaged-gff", True, damaged, mode, geometry, damaged_gff=True)
        if result != (fresh, heights) or not first_field_computed(root / "damaged-gff"):
            raise AssertionError("A late-truncated GFF did not match the concentrations and heights from a clean miss")
        repaired = gff_payloads(damaged)
        different = sorted(row for row in fields.keys() | repaired.keys() if fields.get(row) != repaired.get(row))
        if different or list(damaged.glob("*.tmp")):
            raise AssertionError(f"GFF differs from clean recomputation in rows {different} or left a partial file")

    # Quantization can give different concentrations from a computed and a loaded field.
    for hits in ((2,), (1, 3)):
        label = "cached-" + "".join(map(str, hits))
        mixed = cache(label, hits)
        expected = {row: (warmed if row in hits else fresh)[row] for row in ALL_ROWS}
        if (case(label + "-overlap", True, mixed, mode, geometry) != (expected, heights)
                or gff_payloads(mixed) != fields):
            raise AssertionError(f"Unexpected concentrations, heights or GFF payloads for hits {hits}")

    for start, end in ((1, 2), (2, 3)):
        ranged = cache(f"range-cache-{start}-{end}", (start,))
        expected = {start: warmed[start], end: fresh[end]}
        result = case(f"selected-{start}-{end}", True, ranged, mode, geometry,
                      rows=(start, end), select_range=True)
        if result != (expected, heights) or gff_payloads(ranged) != {row: fields[row] for row in expected}:
            raise AssertionError(f"Wrong concentrations, heights or GFF cache for selected range {start}–{end}")

    altered = cache("altered-roof-cache", (1,))
    reduced_geometry = with_cached_roof_height(geometry, 5)
    result, reduced_heights = case("altered-roof-first-hit", True, altered, mode, reduced_geometry)
    if reduced_heights != {**heights, ROOF: 5} or gff_payloads(altered) != fields:
        raise AssertionError("The first GFF hit did not preserve its height or later computed wind fields")
    # The matching flow and concentration cells span 4–10 m at the roof receptor.
    # GRAL applies no correction when the building covers the entire cell. A 5 m
    # roof leaves 5 m of the 6 m cell free, so it multiplies concentration by 6/5.
    for row in ALL_ROWS:
        reference = (warmed if row == 1 else fresh)[row][1]
        if not any(reference) or not all(math.isclose(value, ref * 6 / 5, rel_tol=1e-6)
                                         for value, ref in zip(result[row][1], reference)):
            raise AssertionError(f"Situation {row} did not retain the first GFF's receptor volume correction: "
                                 f"{result[row][1]} vs {reference}")

    shared = cache("shared-cache")
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(case, f"shared-{i}", True, shared, mode, geometry,
                            select_range=True, barrier=barrier) for i in range(2)]
        workers = [job.result() for job in jobs]
    computed_first = [first_field_computed(root / f"shared-{i}") for i in range(2)]
    if sorted(computed_first) != [False, True]:
        raise AssertionError(f"Expected one writer and one reader for the first shared field, got {computed_first}")
    if any(result[1] != (fresh if computed else warmed)[1]
           for (result, _), computed in zip(workers, computed_first)):
        raise AssertionError("First shared field differs from the serial write or read")
    for row in ALL_ROWS[1:]:
        pair = tuple(result[row] for result, _ in workers)
        if pair not in ((fresh[row], warmed[row]), (warmed[row], fresh[row])):
            raise AssertionError(f"Unexpected concurrent writer/reader results for situation {row}")
    if any(h != heights for _, h in workers) or gff_payloads(shared) != fields or list(shared.glob("*.tmp")):
        raise AssertionError("Concurrent cache use left partial or different GFF files or building heights")

    print(f"PASS mode {mode}: stationary GPU overlap, buildings, receptors, external GFF hits and misses, "
          "selected range and concurrent cache publication", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--backend", choices=("hip", "cuda"), default="hip")
    parser.add_argument("--modes", nargs="+", type=int, choices=(0, 1, 2), default=[0, 1, 2])
    args = parser.parse_args()
    for mode in args.modes:
        with tempfile.TemporaryDirectory() as directory:
            check(Path(directory), args.candidate.resolve(strict=True), args.backend, mode)
