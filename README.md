# GRAL Dispersion Model

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](License.md)
[![Releases](https://img.shields.io/github/v/release/GralDispersionModel/GRAL?label=Release)](https://github.com/GralDispersionModel/GRAL/releases)

**GRAL** (Graz Lagrangian Model) is an open-source Lagrangian atmospheric dispersion model for complex terrain and low-wind conditions, where steady-state or simplified approaches often face limitations in flow representation. It is designed to retain key microscale processes while keeping computational demands within feasible bounds.

## Overview

Atmospheric dispersion modeling in complex terrain and low-wind conditions remains challenging, yet reliable air-quality assessments are essential.

- **Lagrangian principle:** Tracks large numbers of fictitious particles along trajectories in a 3D wind field.
- **Microscale flow modeling:** Includes a CFD model for flow calculations around buildings and microscale terrain structures.
- **Mesoscale coupling:** Can be linked with the prognostic wind-field model **GRAMM** to represent larger-scale topography.
- **Open-source GUI:** Paired with a free, open-source graphical user interface for parameter setup, visualization, and input/output checks: [GralDispersionModel/GUI](https://github.com/GralDispersionModel/GUI).

## Source types

GRAL supports the following emission source representations:

- **Vertical point sources** with plume rise
- **Horizontal point sources** with horizontal exit velocity and plume rise
- **Area sources** with vertical extension
- **Line sources** with vertical extension
- **Tunnel portals** with horizontal exit velocity and exhaust temperatures differing from ambient conditions

## Background & History

Development began in **1999** at **Graz University of Technology** (Institute for Internal Combustion Engines and Thermodynamics). Further development was carried out by **Dr. Dietmar Oettl** (Office of the Provincial Government of Styria, 2006–2020) and Markus Kuntner (since 2016), Austria. In **2019**, the decision was made to publish GRAL as open source. <br>In **2026**, **Young-il Park (Incheon National University)** contributed major extensions and bug fixes, including GPU support.

## CPU and GPU Support

Starting with version **27.01**, GRAL supports both CPU- and GPU-based computations on **Windows** and **Linux**. CPU computation remains the default.

- **Runtime:** .NET 10.
- **Particle dispersion (CPU default, optional GPU):** Can be run in parallel on CPUs under Windows and Linux, or offloaded to supported GPUs, to reduce the runtime for the dispersion calculation.
- **Flow field (CFD):** Always runs on the CPU using vectorization.
- **GPU requirements:** An NVIDIA GPU with compute capability 5.0 or higher, or an AMD GPU supported by the HIP runtime (version 7).

## Usage & Workflows

- **Input/Output files:** All input files can be created or edited manually, and output files can be post-processed directly. Both text and binary formats are supported (see the manual for exact format specifications).<br>
- **GUI workflow:** Use [GralDispersionModel/GUI](https://github.com/GralDispersionModel/GUI) to manage complex parameter sets, inspect results, and verify model consistency.<br>
**Reproducible results:** A configuration option enables deterministic/reproducible calculations for parameter sensitivity analyses
## Validation, Releases & Documentation

GRAL is evaluated against a growing set of validation datasets documented in the manual; individual validation setups are also published on GitHub.

- **Validated releases, manual & recommendations:** [GitHub Releases](https://github.com/GralDispersionModel/GRAL/releases)

## Quick Start / Development

- **Runtime & OS:** .NET 10 on Windows and Linux.
- **IDEs / Tooling:** Visual Studio, Visual Studio Code.
- **Precompiled binaries, manuals & recommendations:** For a quick start, download the precompiled binaries and the manuals from [GitHub Releases](https://github.com/GralDispersionModel/GRAL/releases) rather than building from source.
## Versioning

Versions follow a `YY.MM` scheme based on release year and month (e.g., `20.01`, `27.01`).

## Contributing

Contributions are welcome. See [Contributing.md](Contributing.md) for guidelines.

## Citation

If you use GRAL in research or assessments, please reference the official release/manual on [GitHub Releases](https://github.com/GralDispersionModel/GRAL/releases).

## License

Licensed under **GPL 3.0**. See [License.md](License.md) for details.