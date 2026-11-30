<div align="center">

# AetherGrid-AI

### Autonomous Multi-Agent Logistics & Emergency Dispatch Engine

**Byte-deterministic urban simulation · Pure Python 3.11+ Stdlib & `numpy` · Zero SciPy, PyTorch, or Web Frameworks**

[![Python](https://img.shields.io/badge/Python-3.11%2B-0F172A?style=flat-square&logo=python&logoColor=white)](#2-environment-setup)
[![Dependencies](https://img.shields.io/badge/Dependencies-NumPy%20Only-0052FF?style=flat-square)](#2-environment-setup)
[![Tests](https://img.shields.io/badge/Test%20Suite-58%2F58%20Passing-059669?style=flat-square)](#4-testing-commands-58--58-suite)
[![Determinism](https://img.shields.io/badge/CRN%20SHA--256-054a929eff94272c-D97706?style=flat-square)](#5-master-cost-model--hard-invariants)
[![NYC Data](https://img.shields.io/badge/Manhattan%20OSM-18%2C715%20Nodes-1E293B?style=flat-square)](#1-architecture--directory-overview)

[Interactive Presentation](presentation/index.html) · [Final Report (PDF)](project_report_final/AetherGrid_Final_Report.pdf) · [Test Cases Report (58/58)](docs/AetherGrid_Test_Cases_Report.pdf) · [Quick Start](#2-environment-setup) · [Empirical Verdicts](#6-empirical-verification-summary-k--20-paired-crn)

</div>

---

> [!NOTE]
> **Formal Deliverables:** Complete mathematical derivations, UML/DFD/ER diagrams, Mission Control captures, and $k=20$ empirical verification tables are published in [`project_report_final/AetherGrid_Final_Report.pdf`](project_report_final/AetherGrid_Final_Report.pdf) (**AEG-RPT-001 Rev 1.0.0**), accompanied by an interactive local slide keynote in [`presentation/index.html`](presentation/index.html).

<p align="center">
  <img src="docs/assets/ImgStorage/MapPath.png" alt="AetherGrid Mission Control Manhattan OSM Routing View" width="88%" />
</p>

## System Highlights

| Metric / Component | Verified Result | Source / Audit |
|---|---|---|
| **Test Suite** | **`58 / 58` passing** (`0` failures across 7 modules) | [`Aether/tests/`](Aether/tests/) |
| **Urban Topologies** | **`18,715` / `1,529` Manhattan nodes** (`23,849` / `1,974` edges) | `osm_loader.py` |
| **A\* Admissibility** | **`0 / 2,462` heuristic violations** ($h / c^\star \le 0.8168$) | [`cost_model_experiments.py`](Aether/experiments/cost_model_experiments.py) |
| **EWMA Traffic Damping** | **`85.89%` pulse variance reduction** (`0.2400` $\to$ `0.0339`) | `congestion.py` |
| **Real NYC Calibration** | **`13,801` DOT speed observations + `880` NYPD crashes** | [`manhattan_traffic_profile.json`](Aether/data/manhattan_traffic_profile.json) |
| **Hungarian vs. Greedy (`H1`)** | **`-129.85 s` (`burst_eval`) · `-14.76 s` (Real NYC)** | [`Aether/experiments/results/`](Aether/experiments/results/) |
| **Deterministic CRN (`H3`)** | **`5 / 5` disruption replays · SHA-256 `054a929eff94272c`** | `benchmark_runner.py` |

---

## 1. Architecture & Directory Overview

```mermaid
flowchart LR
    D["Aether/data<br/>13,801 DOT Speeds + 880 NYPD Crashes"] --> C["Aether/core<br/>OSM Graph, Temporal Cost, A*, 6-FSM, PCG64"]
    C --> A["Aether/ai<br/>Dirty-Edge ETACache, HPA*, Hungarian, Double-Q v2"]
    A --> V["Aether/verification<br/>Lentz-t, Exact Wilcoxon, Holm-Bonferroni"]
    C --> W["Aether/web<br/>10 Hz SSE + REST Mission Control"]
    W --> N["scripts/deploy_ngrok.py<br/>On-Demand HTTPS Tunnel"]
```

| Package | Responsibility | Key Modules |
|---|---|---|
| **`Aether/core/`** | Simulation kernel, physics & deterministic search | `graph.py`, `osm_loader.py` (`1,529` / `18,715` nodes), `pricing.py`, `congestion.py` (EWMA), `hazards.py`, `weather.py`, `traversal.py` (Dijkstra, Dynamic A\*, Weighted A\* $\varepsilon=2.5$, Exact Bidir A\*), `rng.py` (6-stream `SeedSequence`), `incidents.py`, `agents.py` (6-FSM + CC-CV), `engine.py`, `traffic_profile.py` |
| **`Aether/ai/`** | Hierarchical caching, optimal dispatch & RL arms | `eta_cache.py`, `hpa_star.py`, `dispatchers.py` (Greedy, Exact $(m+k)\times(m+k)$ Hungarian, Genetic VRPTW), `repositioning.py` (Static, Role-Aware MEXCLP, Double-Q v2, NumPy Double DQN) |
| **`Aether/data/`** | Zero-dependency NYC Open Data ingestion | `nyc_traffic_fetcher.py` (NYC DOT `i4gi-tjb9` + NYPD `h9gi-nx95`), [`manhattan_traffic_profile.json`](Aether/data/manhattan_traffic_profile.json) (`57` severe stranding templates) |
| **`Aether/web/`** | Real-time visualization & interactive fault injection | `live_sim.py` (`LiveSimulationController`), `server.py` (10 Hz SSE + REST `ThreadingHTTPServer`), `static/index.html` |
| **`Aether/verification/`** | Statistical inference & CRN parallel execution | `stats.py` (Lentz-$t$, exact DP Wilcoxon, Wilson CI, Holm–Bonferroni), `training.py`, `benchmark_runner.py` |
| **`Aether/experiments/`** | Phase 1 audits & topology throughput benchmarks | `cost_model_experiments.py`, `benchmarks.py`, [`results/`](Aether/experiments/results/) |
| **`Aether/tests/`** | End-to-end automated regression & invariant coverage | **58** unit, physics, closure, dispatch, SSE, statistical & traffic tests |

---

## 2. Environment Setup

Create and activate an isolated Python virtual environment (**only `numpy` is required**):

<table>
<tr><th>Linux / macOS</th><th>Windows PowerShell</th></tr>
<tr>
<td>

```bash
python3 -m venv venv
source venv/bin/activate
pip install numpy
```

</td>
<td>

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install numpy
```

</td>
</tr>
</table>

> **Compatibility:** Requires **Python `>= 3.11`**; reference empirical verification runs were executed on Python `3.14`.

---

## 3. Running Commands (`Aether.cli`)

### Live Mission Control Web Server (`web` / `serve`)

Launches the interactive OpenStreetMap Mission Control SPA (default port `8080`, default map `manhattan_large`):

```bash
python3 -m Aether.cli --mode web --port 8080 --map manhattan_large
```

Supported `--map` topologies: `manhattan_large`, `manhattan`, `manhattan_midtown`, `grid32`, `grid50`, `grid10`.  
Open `http://localhost:8080` to stream vehicle kinematics at 10 Hz, trigger mid-run road closures / HazMat spills / blizzard shifts, and hot-swap dispatchers or repositioning policies live.

### On-Demand Public Tunnel via `ngrok` (Zero Cloud Lock-In)

> [!TIP]
> Stateless serverless hosts (such as Vercel) cannot sustain AetherGrid's long-lived `10 Hz` SSE simulation threads. Use [`scripts/deploy_ngrok.py`](scripts/deploy_ngrok.py) whenever you need a temporary shareable HTTPS URL with clean teardown on `Ctrl+C`.

```bash
# 1. One-time ngrok auth token setup (Linux / macOS / Windows `winget install ngrok.ngrok`)
ngrok config add-authtoken <YOUR_TOKEN>

# 2. Optional: copy and customize persistent settings (gitignored)
cp scripts/ngrok.env.example scripts/ngrok.env

# 3. Launch WebUI + temporary HTTPS tunnel using the Manhattan OSM map (Ctrl+C tears down both)
python3 scripts/deploy_ngrok.py --map manhattan --port 8080
```

<details>
<summary><strong>Advanced Flags & Script Wiring Details</strong></summary>

* `--domain my-aether.ngrok-free.app` — Pin a claimed static ngrok domain
* `--region in` — Select ngrok edge region (`us`, `eu`, `ap`, `au`, `sa`, `jp`, `in`)
* `--auth operator:secret` — Enforce HTTP Basic Auth on the public URL
* `--no-tunnel` — Validate local startup readiness without opening ngrok

**How the Script Wiring Works:**
1. **Configuration precedence:** CLI flags override environment variables (`AETHER_PORT`, `AETHER_MAP`, `NGROK_AUTHTOKEN`, `NGROK_DOMAIN`, `NGROK_REGION`, `NGROK_BASIC_AUTH`), which override values in `scripts/ngrok.env`.
2. **Backend Readiness Gate:** Spawns `python3 -m Aether.cli --mode web --port <port> --map manhattan` and polls `GET /api/status` until HTTP `200` before launching the tunnel (preventing `502 Bad Gateway` during OSM ingestion).
3. **Unbuffered Streaming:** `Aether/web/server.py` sets `X-Accel-Buffering: no` on `GET /api/sim/stream` with same-origin `/api/*` paths in `static/index.html`.
4. **Clean Teardown:** Reads the shareable `https://...` URL from `http://127.0.0.1:4040/api/tunnels` and terminates both processes cleanly on `SIGINT`/`SIGTERM`.

</details>

### Interactive Demos, Data Fetcher & Heavy Benchmarks

```bash
# Headless or real-time ASCII simulation demo
python3 -m Aether.cli --mode demo --map manhattan --speed 0.15
python3 -m Aether.cli --mode demo --map grid32 --headless

# Refresh cached NYC DOT speeds + NYPD collisions profile
python3 -m Aether.cli --mode fetch-traffic

# Phase 1 audits (2,462 admissibility checks, EWMA damping, 30 closures)
python3 -m Aether.cli --mode experiments

# Multi-scale topology shootout (16x16, 32x32, 50x50, Manhattan OSM)
python3 -m Aether.cli --mode benchmark --benchmark-scale heavy
python3 -m Aether.cli --mode benchmark --benchmark-scale quick
```

### Formal Statistical Verification & RL Calibration

Pre-registered paired Common Random Numbers (`k=20` held-out seeds `1..20`, strictly disjoint training seeds `1000..`):

```bash
# Pre-Traffic RL v2 k=20 verification + (Delta x mu) sensitivity sweep (4 CPU workers)
python3 -m Aether.cli --mode verify --scenario burst_eval --seeds 20 --train-episodes 60 --workers 4 --sweep

# Post-Traffic Real NYC k=20 verification (DOT speeds + NYPD crash templates)
python3 -m Aether.cli --mode verify --scenario nyc_traffic_grid --seeds 20 --train-episodes 60 --workers 4

# Compare Pre-Traffic v1, Pre-Traffic RL v2, and Post-Traffic NYC side by side
python3 -m Aether.cli --mode compare-runs
```

<details>
<summary><strong>Additional Calibration & Ablation Scenarios (<code>reference_diurnal</code>, <code>smoke</code>, <code>DQN</code>)</strong></summary>

```bash
python3 -m Aether.cli --mode verify --scenario reference_diurnal --seeds 20 --workers 4
python3 -m Aether.cli --mode verify --scenario smoke --seeds 5 --train-episodes 5
python3 -m Aether.cli --mode verify --scenario burst_eval --seeds 20 --include-dqn

# Standalone Double-Q / Double-DQN training diagnostics
python3 -m Aether.cli --mode train --scenario burst_eval --train-episodes 60
python3 -m Aether.cli --mode train --scenario nyc_traffic_grid --train-episodes 60 --include-dqn
```

</details>

---

## 4. Testing Commands (`58 / 58` Suite)

```bash
# Full discovery suite (58 tests)
python3 -m unittest discover -s Aether/tests -v

# Equivalent CLI runner
python3 -m Aether.cli --mode test
```

| Test Module | Subsystem Coverage | Count |
|---|---|---:|
| [`Aether/tests/test_phase1.py`](Aether/tests/test_phase1.py) | Admissible A\*, cost pricing, EWMA damping, Invariants I1–I2 | 11 |
| [`Aether/tests/test_corridor_closure.py`](Aether/tests/test_corridor_closure.py) | Mid-edge grace exits, snow/rain priority corridor impedance | 10 |
| [`Aether/tests/test_phase_a.py`](Aether/tests/test_phase_a.py) | Exact Bidirectional A\*, entrance-portal HPA\*, CC-CV physics | 9 |
| [`Aether/tests/test_phase_b.py`](Aether/tests/test_phase_b.py) | $(m+k)\times(m+k)$ Hungarian duals, Invariant I5, Double-Q CRN | 9 |
| [`Aether/tests/test_phase_c.py`](Aether/tests/test_phase_c.py) | HTTP + SSE Mission Control endpoints, arrival-based live KPIs | 6 |
| [`Aether/tests/test_phase_d.py`](Aether/tests/test_phase_d.py) | Exact Lentz-$t$, DP Wilcoxon (`<1e-10`), Holm–Bonferroni, H3 suite | 8 |
| [`Aether/tests/test_phase_e_traffic.py`](Aether/tests/test_phase_e_traffic.py) | Offline NYC DOT/NYPD loader, $\rho_{\mathrm{bg}}$ independence blend | 5 |

---

## 5. Master Cost Model & Hard Invariants

Every edge traversal cost $c(e, t)$ in effective seconds obeys:

$$c(e, t) = \max\bigl(\varepsilon,\; \ell_e\,\tau_e\,(1 + \alpha_{\mathrm{eff}}\,\rho_e(t))\,\omega_{\mathrm{eff}}(e, W_t)\bigr) + \beta\,H_e(t)$$

where $\alpha = 0.85$ ($0.35\times$ under active siren), $\beta = 45.0\text{ s}$, $\varepsilon = 10^{-4}\text{ s}$, corridor-specific plowing factors $\omega_{\mathrm{eff}}$, and independence blend $\rho_e(t) = 1 - (1 - \rho_{\mathrm{bg}}(e, t))(1 - \rho_{\mathrm{fleet}}(e, t))$.

| Invariant | Formal Guarantee | Verification Status |
|---|---|---|
| **I1 · Safe Mid-Edge Rerouting** | Complete active segment cleanly on closure (`lag <= 1` tick, `0` closed-edge entries) | **5 / 5 H3 scenarios** (`0` violations) |
| **I2 · Positive Battery SoC** | $0 < \mathrm{SoC}_i(t) \le 1.0$ via proactive `SEEKING_CHARGER` diversion & CC-CV taper | **Verified** across full runs |
| **I3 · Role Compatibility** | Strict eligibility gating ($\mathrm{role}(a_i) \in \mathrm{eligible}(\mathrm{inc}_j)$) with mutual exclusivity | **Enforced** ($M = 10^9$ block) |
| **I4 · Bit-Identical Replay** | Canonical SHA-256 (`054a929eff94272c`) identical across headless, parallel & 10 Hz SSE | **6 PCG64 streams isolated** |
| **I5 · Batch Optimality** | $(m+k)\times(m+k)$ Hungarian dual certificates ($u_i + v_j \le C_{ij}$, $\sum u + \sum v = C^\star$) | **50 / 50 windows won** |

---

## 6. Empirical Verification Summary ($k = 20$ Paired CRN)

Holm–Bonferroni familywise error control ($\alpha = 0.05$) spans `["H1", "H2"]` ($m = 2$); deterministic **H3** invariant verification executes independently:

| Hypothesis | Pre-Traffic v1 (`burst_eval`) | Pre-Traffic RL v2 (`burst_eval`) | Post-Traffic Real NYC (`nyc_traffic_grid`) |
|---|---|---|---|
| **H1:** Hungarian vs. Greedy | **CONFIRMED** (`-129.85 s`, `-14.3%`, $p_{\mathrm{adj}} = 2.0\times 10^{-6}$) | **CONFIRMED** (`-129.85 s`, `-14.3%`, $p_{\mathrm{adj}} = 1.9\times 10^{-6}$) | **CONFIRMED** (`-14.76 s`, `-4.1%`, $+3.48\text{ pp}$ SLA, $p_{\mathrm{adj}} = 0.0272$) |
| **H2:** Double-Q vs. Hungarian ($\le 25\%$ energy) | **FALSIFIED** (`-12.80 s`, breached $+25\%$ cap at `+30.67%`) | **FALSIFIED** (`-0.16 s`, `+0.67%` energy, $p_{\mathrm{adj}} = 0.0853$) | **FALSIFIED** (`+6.97 s` slower, `+5.57%` energy; beats MEXCLP by `-55.52 s`, $p < 10^{-5}$) |
| **H3:** $\le 1$-tick Reroute & 0 Violations | **CONFIRMED** (`5/5` scenarios, `0` violations) | **CONFIRMED** (`5/5` scenarios, `0` violations) | **CONFIRMED** (`5/5` scenarios, `0` violations) |

> [!IMPORTANT]
> **Root-Cause Diagnosis (Limitation L13) & Production Recommendation:** Because calls finish at the scene rather than transporting into centralized hospital sinks, idle fleet units naturally distribute across empirical NYC demand density. Blind sector roaming gambles against Poisson arrivals and triggers mid-edge commitment lag (**I1**). For dense urban cores, deploy **pure dynamic-priced $(m+k)\times(m+k)$ Hungarian batching at the sensitivity knee ($\Delta = 5.0\text{ s},\; \mu = 2.0$ -> `336.29 s` mean, `80.31%` SLA)** with proactive idle repositioning disabled by default.

---

## 7. Interactive Presentation, Reports & Authors

- **Interactive Slide Presentation:** Open [`presentation/index.html`](presentation/index.html) directly in a browser (or `python3 -m http.server 8090 -d presentation`)
- **Final System Report:** [`project_report_final/AetherGrid_Final_Report.pdf`](project_report_final/AetherGrid_Final_Report.pdf) ([LaTeX Source](project_report_final/main.tex))
- **Formal Test Cases Report (58/58):** [`docs/AetherGrid_Test_Cases_Report.pdf`](docs/AetherGrid_Test_Cases_Report.pdf) ([LaTeX Source](docs/raw_assets/test_cases_report.tex))
- **Proposal, UML / DFD / ER & Verification Captures:** [`docs/`](docs/) & [`Project_Proposal_&_ppt/`](Project_Proposal_%26_ppt/)
- **Persisted JSON Benchmarks & NYC Profile:** [`Aether/experiments/results/`](Aether/experiments/results/) & [`Aether/data/manhattan_traffic_profile.json`](Aether/data/manhattan_traffic_profile.json)

*(Note: `--mode verify`, `--mode train`, `--mode fetch-traffic`, `--mode compare-runs`, and Phase A–E test suites require all modules including `Aether/ai/` and `Aether/verification/` in the working tree.)*

---

<div align="center">

**Authors · UCS503P Software Engineering (Thapar Institute)**  
**Sparsh Verma** (`1024240011`) &nbsp;&middot;&nbsp; **Vishal Singla** (`1024240009`)

</div>
