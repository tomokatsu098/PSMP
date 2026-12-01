# PSMP (Power-Saving Management for Parked Vehicles) - Agent Guidelines

This document defines the core architecture, safety constraints, hardware profiles, development environment, and multi-machine collaboration protocols for the **PSMP** project.
All Antigravity and AI coding agent instances (`okuya-x1pro`, `okuya-ms01`, `okuya-x1c`, etc.) automatically read and follow these guidelines.

---

## 1. Project Overview & Core Mission

PSMP is an edge-first power-saving management framework for parked connected vehicles (EV/PHEV/HEV/ICE).
- **Goal**: Predict driver return time $T_{\text{stay}}$ at out-of-home parking spots, dynamically control vehicle subsystem power modes (Sleep/Deep Sleep/Sentry/Ready), and balance energy conservation (zero-charge return home) against cabin comfort/readiness.
- **Data Source**: 1,000 real EV/HEV vehicles over 548 days (~1.5 years, ~1.5 million trips).
  - Train: `data/syn548_profile_v4_train.csv.gz` (998k rows)
  - Eval: `data/syn548_profile_v4_eval.csv.gz` (499k rows)

---

## 2. Directory Architecture (AAOS Standard 3-Layer)

```text
PSMP/
├── app/                           # 🚗 Runtime Application
│   ├── core/                      #   [Core Logic & Edge Engine]
│   │   ├── python/psmp/           #     - Python Core (Phases 1-3, Powertrain Guards, State Transition)
│   │   └── embedded/              #     - Qualcomm QC8255 (SA8255P) Cortex-R52 Edge Engine
│   │       ├── c/                 #       - C99 MISRA/ASIL-D compliant (Zero-alloc, ROM 772B, 12.8ns)
│   │       └── rust/              #       - Rust no_std binary search engine
│   └── ui/                        #   [HMI & Visualization]
│       └── app.py                 #     - Streamlit UI Dashboard (Tabs 1-5, Cortex-R52 Emulator)
│
├── tools/                         # 🔬 R&D and Evaluation Tools
│   ├── evaluations/               #   - Benchmarks (Learning steps, Cold-start, Long-parking, ROC analysis)
│   │   └── plot_vehicle_roc.py    #   - Per-vehicle ROC curve generation CLI
│   ├── data_loaders/              #   - Parking session extraction from trip logs
│   ├── reporting/                 #   - Automated PowerPoint presentation generator
│   └── post_trip/                 #   - Post-trip feedback & ROC sensitivity tuning (Phase 4)
│
├── footprints/                    # 📜 Evolution History & Pedagogical Archives (Gen 0 - Gen 7)
│   ├── README.md                  #   - Algorithm evolution history
│   ├── gen0_baseline/             #   - Baseline heuristic
│   ├── gen1_gaussian/             #   - Gaussian model (Lesson: Multimodality failure)
│   ├── gen2_ml_regression/        #   - LightGBM regression (Lesson: MCU resource constraints)
│   ├── gen3_ecdf_multimodal/      #   - ECDF Survival Function (Kaplan-Meier hazard)
│   ├── gen4_coldstart/            #   - Cold-start hybrid anchor strategy
│   ├── gen5_powertrain/           #   - Powertrain safety guards (BEV/PHEV/HEV/ICE)
│   ├── gen6_embedded_edge/        #   - QC8255 Cortex-R52 C99 / Rust no_std edge implementation
│   └── gen7_calibrated_strict/    #   - Gen 7: 43B calibrated bitmap, strict causal eval & 2-tier reporting
│
├── tests/                         # Pytest test suite (8 tests)
├── data/                          # Compressed dataset files (.csv.gz)
├── outputs/                       # Generated ROC curves, reports, and benchmark CSVs
└── docs/                          # Specifications, Gemini notebook docs, and whitepapers
```

---

## 3. Four-Phase Lifecycle

1. **Phase 1: Collector & Learner (`app/core/python/psmp/phase1_collector_learner.py`)**:
   - Collects IG-OFF to IG-ON parking intervals, coordinates, passenger flag.
   - Fits multimodal ECDF distribution and driver preference profiles.
2. **Phase 2: IG-OFF Planner (`app/core/python/psmp/phase2_ig_off_planner.py`)**:
   - Calculates return-home energy budget and initial 4-device power states (HVAC, IVI/Nav, Battery Thermal, Sentry).
3. **Phase 3: Parked Monitor (`app/core/python/psmp/phase3_parked_monitor.py`)**:
   - Dynamic monitoring, 1-pass hazard wake probability $P(\text{wake})$.
   - Powertrain safety valve (BEV 20% SoC cutoff, PHEV 15%, HEV/ICE battery preservation).
   - Re-sleep guard on driver delay, extreme weather pre-conditioning.
4. **Phase 4: Post-Trip Feedback & Tuning (`app/ui/` & `tools/post_trip/`)**:
   - Evaluates energy savings (Wh), ready rate, zero-charge return success.
   - Updates ROC sensitivity threshold $\theta$ and feeds back to Phase 1.

---

## 4. Multi-Machine Collaboration & Synchronization Protocol

- **Single Source of Truth**: GitHub `origin/main` (`git@github.com:tomokatsu098/PSMP.git`).
- **Machine Topology**:
  - `okuya-x1pro` (Hyper-V VM / WSL): 24/7 Server & Agent controller.
  - `okuya-ms01` (Windows / WSL): Primary Interactive Desktop.
  - `okuya-x1c` (Windows / WSL): Portable dev laptop.
- **Handoff Rules**:
  - Always `git fetch origin && git pull origin main` before starting new tasks.
  - Always run `.venv/bin/pytest tests/` before committing.
  - Commit logically and push to `origin/main` with descriptive messages.
  - Record major milestone architectural changes in `HANDOFF.md`.

---

## 5. Development & Testing Commands

```bash
# 1. Python environment activation
source .venv/bin/activate  # or use .venv/bin/python directly

# 2. Package install in editable mode
pip install -e .

# 3. Run unit tests
pytest -v  # All 8 tests must PASS

# 4. Run Streamlit UI
streamlit run app/ui/app.py

# 5. Vehicle ROC, ECDF & Long-Parking plotting tools
python tools/evaluations/plot_vehicle_roc.py --list-vehicles
python tools/evaluations/plot_vehicle_roc.py -v A00001 -o outputs/roc_curve_A00001.png
python tools/evaluations/plot_vehicle_ecdf.py -v A00001 -o outputs/ecdf_analysis_A00001.png
python tools/evaluations/plot_vehicle_long_parking.py -v A00001 -o outputs/long_parking_A00001.png
python tools/evaluations/export_vehicle_evaluation_sheet.py           # All 1,000 vehicles -> Excel
python tools/evaluations/export_vehicle_evaluation_sheet.py -v A00001 # Single/multi vehicles -> Excel
python tools/evaluations/plot_vehicle_strict_histograms.py           # All 1,000 vehicles -> Hist+ECDF PNGs
python tools/evaluations/plot_vehicle_strict_histograms.py -v B00633 # Single/multi vehicles -> Hist+ECDF PNGs
```
