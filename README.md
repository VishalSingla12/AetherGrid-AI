# AetherGrid-AI

**Autonomous Multi-Agent Logistics and Emergency Dispatch Simulation Engine**  
Built strictly on **Python 3.11+ Standard Library + `numpy`** — zero SciPy, zero PyTorch, and zero external web frameworks.

> **Final System Report:** Full mathematical derivations, UML/DFD/ER diagrams, Mission Control captures, and $k=20$ empirical verification tables are published in [`project_report_final/AetherGrid_Final_Report.pdf`](project_report_final/AetherGrid_Final_Report.pdf) (**AEG-RPT-001 Rev 1.0.0**).

---

## 1. Architecture & Directory Overview

- **`Aether/core/`** — Directed urban multigraph (`graph.py`), OpenStreetMap Manhattan topology loader (`osm_loader.py` — `1,529` nodes / `1,974` directed edges), temporal cost model with siren & corridor-weather factors (`pricing.py`), active-edge EWMA congestion filter (`congestion.py`), hazards & weather (`hazards.py`, `weather.py`), routing solvers (`traversal.py`: Dijkstra, Dynamic A\*, Weighted A\* $\varepsilon=2.5$, Exact Bidirectional A\*), 6-stream `SeedSequence` CRN PRNG isolation (`rng.py`), NHPP demand & priority escalation (`incidents.py`), 6-state hybrid FSM + CC-CV battery propulsion (`agents.py`), discrete-event kernel (`engine.py`), and offline NYC traffic profile loader (`traffic_profile.py`).
- **`Aether/ai/`** — Direction-adaptive dirty-edge `ETACache` (`eta_cache.py`), dynamic entrance-portal `HPAStarRouter` (`hpa_star.py`), pluggable Greedy / Exact $(m+k)\times(m+k)$ Deferral-Cost Hungarian / Genetic VRPTW dispatchers (`dispatchers.py`), and Static Posting / Role-Aware MEXCLP / Tabular Double Q-Learning v2 / Pure-NumPy Double DQN repositioning (`repositioning.py`).
- **`Aether/data/`** — Zero-dependency NYC Open Data fetcher (`nyc_traffic_fetcher.py`) caching 7 days of NYC DOT Traffic Speeds (`i4gi-tjb9`, `13,801` observations) + 28 days of NYPD Motor Vehicle Collisions (`h9gi-nx95`, `880` crashes, `57` severe stranding templates) in [`manhattan_traffic_profile.json`](Aether/data/manhattan_traffic_profile.json).
- **`Aether/web/`** — Thread-safe `LiveSimulationController` (`live_sim.py`), 10 Hz Server-Sent Events (SSE) + REST `ThreadingHTTPServer` (`server.py`), and single-file OpenStreetMap Mission Control SPA (`static/index.html`).
- **`Aether/verification/`** — Zero-SciPy exact Lentz incomplete-beta Student-$t$, exact DP Wilcoxon signed-rank, Wilson 95% binomial CI, and Holm-Bonferroni (`stats.py`), disjoint train/test RL calibration (`training.py`), and multi-core SHA-256 CRN runner (`benchmark_runner.py`).
- **`Aether/experiments/`** — Phase 1 admissibility/EWMA/closure verifier (`cost_model_experiments.py`), multi-scale topology shootout (`benchmarks.py`), and persisted JSON results in `Aether/experiments/results/`.
- **`Aether/tests/`** — **58** unit, physics, invariant, statistical, web, and NYC traffic integration tests.

---

## 2. Environment Setup

Create and activate an isolated virtual environment (only `numpy` is required):

```bash
# Linux / macOS
python3 -m venv venv
source venv/bin/activate
pip install numpy
```

```powershell
# Windows PowerShell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install numpy
```

*(Note: Verify Python version is `>= 3.11`; reference empirical runs were executed on Python 3.14.)*

---

## 3. Running Commands (`Aether.cli`)

### Live Mission Control Web Server (`web` / `serve`)
Launches the interactive OpenStreetMap Mission Control UI (default port `8080`, default topology `manhattan_large`):

```bash
python3 -m Aether.cli --mode web --port 8080 --map manhattan_large
```

Supported `--map` topologies: `manhattan_large`, `manhattan`, `manhattan_midtown`, `grid32`, `grid50`, `grid10`.  
Then open `http://localhost:8080` in a browser to stream live vehicle kinematics, inject road closures / hazards / snow/rain weather shifts, and hot-swap dispatchers or repositioning policies mid-run.

### On-Demand Public Tunnel via `ngrok` (Zero Cloud Lock-In)
To share Mission Control temporarily without permanently hosting or deploying to Vercel (whose stateless serverless functions cannot keep AetherGrid's 10 Hz SSE simulation threads alive), use the configurable on-demand launcher [`scripts/deploy_ngrok.py`](scripts/deploy_ngrok.py):

```bash
# 1. One-time ngrok setup (Linux / macOS / Windows via `winget install ngrok.ngrok`)
ngrok config add-authtoken <YOUR_TOKEN>

# 2. Optional: copy and customize persistent settings (gitignored)
cp scripts/ngrok.env.example scripts/ngrok.env

# 3. Launch WebUI + temporary HTTPS tunnel using the Manhattan OSM map (Ctrl+C tears down both)
python3 scripts/deploy_ngrok.py --map manhattan --port 8080

# Optional flags:
#   --domain my-aether.ngrok-free.app   (use your claimed static ngrok domain)
#   --region in                         (pin ngrok edge region: us, eu, ap, au, sa, jp, in)
#   --auth operator:secret              (require HTTP Basic Auth on public tunnel)
#   --no-tunnel                         (local readiness test without launching ngrok)
```

**How the Script Wiring Works:**
1. **Configuration precedence:** CLI flags override environment variables (`AETHER_PORT`, `AETHER_MAP`, `NGROK_AUTHTOKEN`, `NGROK_DOMAIN`, `NGROK_REGION`, `NGROK_BASIC_AUTH`), which override optional values in `scripts/ngrok.env`.
2. **Backend Readiness Gate:** Spawns `python3 -m Aether.cli --mode web --port <port> --map manhattan` and polls `GET /api/status` until HTTP `200` before starting the tunnel (preventing ngrok `502 Bad Gateway` errors during OSM graph ingestion).
3. **Unbuffered Live Streaming:** `Aether/web/server.py` sends `X-Accel-Buffering: no` on `GET /api/sim/stream` and relative same-origin `/api/*` requests in `static/index.html`, so 10 Hz SSE updates flow seamlessly through HTTPS reverse proxies.
4. **Clean Teardown:** Queries `http://127.0.0.1:4040/api/tunnels` to print the shareable `https://...` URL, and terminates both `ngrok` and the Mission Control Python process immediately on `Ctrl+C` (`SIGINT`/`SIGTERM`).

### Interactive CLI & Headless Simulation Demos (`demo`)
```bash
# Manhattan / Grid real-time ASCII or headless run
python3 -m Aether.cli --mode demo --map manhattan --speed 0.15
python3 -m Aether.cli --mode demo --map grid32 --headless
```

### Offline NYC Open Data Profile Fetcher (`fetch-traffic`)
Downloads/refreshes the cached Lower--Midtown Manhattan profile (`Aether/data/manhattan_traffic_profile.json`) from NYC Open Data Socrata APIs:

```bash
python3 -m Aether.cli --mode fetch-traffic
```

### Cost Model Experiments & Multi-Scale Benchmarks
```bash
# Phase 1: A* admissibility (2,462 pairs), EWMA damping, 30 randomized closures
python3 -m Aether.cli --mode experiments
# (equivalent module invocation)
python3 -m Aether.experiments.cost_model_experiments

# Multi-scale routing shootout (Grid 16x16, 32x32, 50x50, Manhattan OSM)
python3 -m Aether.cli --mode benchmark --benchmark-scale heavy
python3 -m Aether.cli --mode benchmark --benchmark-scale quick
```

### Formal Statistical Verification & Calibration (`verify`, `train`, `compare-runs`)
Pre-registered paired Common Random Numbers (`k=20` held-out seeds `1..20`, strictly disjoint RL/MEXCLP training seeds `1000..`):

```bash
# Pre-Traffic RL v2 k=20 verification + (Delta x mu) sensitivity sweep across 4 CPU workers
python3 -m Aether.cli --mode verify --scenario burst_eval --seeds 20 --train-episodes 60 --workers 4 --sweep

# Post-Traffic Real NYC k=20 verification (DOT speeds + NYPD crash templates)
python3 -m Aether.cli --mode verify --scenario nyc_traffic_grid --seeds 20 --train-episodes 60 --workers 4

# Optional scenarios & DQN comparison
python3 -m Aether.cli --mode verify --scenario reference_diurnal --seeds 20 --workers 4
python3 -m Aether.cli --mode verify --scenario smoke --seeds 5 --train-episodes 5
python3 -m Aether.cli --mode verify --scenario burst_eval --seeds 20 --include-dqn

# Standalone Double-Q / Double-DQN policy training & diagnostics
python3 -m Aether.cli --mode train --scenario burst_eval --train-episodes 60
python3 -m Aether.cli --mode train --scenario nyc_traffic_grid --train-episodes 60 --include-dqn

# Print side-by-side comparison across Pre-Traffic v1, Pre-Traffic RL v2, and Post-Traffic NYC
python3 -m Aether.cli --mode compare-runs
```

---

## 4. Testing Commands (`58 / 58` Suite)

Run the entire regression, physics, statistical, Mission Control, and NYC traffic test suite via CLI or `unittest`:

```bash
# Full discovery suite (58 tests)
python3 -m unittest discover -s Aether/tests -v

# Equivalent CLI test mode
python3 -m Aether.cli --mode test
```

Run individual phase suites when iterating on a specific subsystem:

| Command | Scope | Tests |
|---|---|---:|
| `python3 -m unittest Aether/tests/test_phase1.py -v` | Admissible A\*, cost pricing, EWMA damping, Invariants I1--I2 | 11 |
| `python3 -m unittest Aether/tests/test_corridor_closure.py -v` | Mid-edge grace exits, snow/rain priority corridor impedance | 10 |
| `python3 -m unittest Aether/tests/test_phase_a.py -v` | Exact Bidirectional A\*, entrance-portal HPA\*, CC-CV physics | 9 |
| `python3 -m unittest Aether/tests/test_phase_b.py -v` | $(m+k)\times(m+k)$ Hungarian duals, Invariant I5, Double-Q CRN | 9 |
| `python3 -m unittest Aether/tests/test_phase_c.py -v` | HTTP+SSE Mission Control endpoints, arrival-based live KPIs | 6 |
| `python3 -m unittest Aether/tests/test_phase_d.py -v` | Exact Lentz-$t$, DP Wilcoxon (`<1e-10`), Holm-Bonferroni, H3 suite | 8 |
| `python3 -m unittest Aether/tests/test_phase_e_traffic.py -v` | Offline NYC DOT/NYPD loader, $\rho_{\mathrm{bg}}$ independence blend | 5 |

---

## 5. Master Cost Model & Hard Invariants

Every edge traversal cost $c(e, t)$ in effective seconds obeys:

$$c(e, t) = \max\bigl(\varepsilon,\; \ell_e\,\tau_e\,(1 + \alpha_{\mathrm{eff}}\,\rho_e(t))\,\omega_{\mathrm{eff}}(e, W_t)\bigr) + \beta\,H_e(t)$$

with $\alpha = 0.85$ (scaled by $0.35$ in siren mode), $\beta = 45.0\text{ s}$, $\varepsilon = 10^{-4}\text{ s}$, corridor-specific snow/rain factors $\omega_{\mathrm{eff}}$, and probabilistic congestion union $\rho_e(t) = 1 - (1 - \rho_{\mathrm{bg}}(e, t))(1 - \rho_{\mathrm{fleet}}(e, t))$.

All executions enforce five hard invariants (**I1--I5**):
- **I1 (Safe Mid-Edge Rerouting):** Agents complete active-edge grace exits and reroute with lag $\le 1$ tick upon corridor closures without entering closed edges.
- **I2 (Positive Battery SoC):** $0 < \mathrm{SoC}_i(t) \le 1.0$ preserved via proactive `SEEKING_CHARGER` diversion and CC-CV taper.
- **I3 (Role Compatibility & Exclusivity):** Dispatches satisfy $\mathrm{role}(a_i) \in \mathrm{eligible}(\mathrm{inc}_j)$ with mutual exclusivity.
- **I4 (Byte-Identical Determinism):** Identical canonical SHA-256 logs (`054a929eff94272c`) across headless runs, 4-worker pools, and Mission Control streaming.
- **I5 (Batch Optimality):** $(m+k)\times(m+k)$ Hungarian dual certificates ($u_i + v_j \le C_{ij}$, $\sum u + \sum v = C^\star$) and strict dominance over myopic Greedy on shared batch cost.

---

## 6. Empirical Verification Summary ($k = 20$ Paired CRN)

Holm--Bonferroni familywise control ($\alpha = 0.05$) covers `["H1", "H2"]` ($m = 2$); deterministic **H3** invariant verification runs independently:

| Hypothesis | Pre-Traffic v1 (`burst_eval`) | Pre-Traffic RL v2 (`burst_eval`) | Post-Traffic Real NYC (`nyc_traffic_grid`) |
|---|---|---|---|
| **H1:** Hungarian vs.\ Greedy | **CONFIRMED** (`-129.85 s`, `-14.3%`, $p_{\mathrm{adj}} = 2.0\times 10^{-6}$) | **CONFIRMED** (`-129.85 s`, `-14.3%`, $p_{\mathrm{adj}} = 1.9\times 10^{-6}$) | **CONFIRMED** (`-14.76 s`, `-4.1%`, $+3.48\text{ pp}$ SLA, $p_{\mathrm{adj}} = 0.0272$) |
| **H2:** Double-Q vs.\ Hungarian ($\le 25\%$ energy) | **FALSIFIED** (`-12.80 s`, breached $+25\%$ cap at `+30.67%`) | **FALSIFIED** (`-0.16 s`, `+0.67%` energy, $p_{\mathrm{adj}} = 0.0853$) | **FALSIFIED** (`+6.97 s` slower, `+5.57%` energy; beats MEXCLP by `-55.52 s`, $p < 10^{-5}$) |
| **H3:** $\le 1$-tick Reroute & 0 Violations | **CONFIRMED** (`5/5` scenarios, `0` violations) | **CONFIRMED** (`5/5` scenarios, `0` violations) | **CONFIRMED** (`5/5` scenarios, `0` violations) |

- **Optimal Sensitivity Knee ($\Delta \times \mu$ sweep):** $\Delta = 5.0\text{ s},\; \mu = 2.0$ (`336.29 s` mean, `80.31%` SLA).
- **Root-Cause Diagnosis (Limitation L13) & Production Recommendation:** Because incidents complete on scene rather than emptying into fixed hospital sinks, idle fleet vehicles naturally self-balance along empirical demand without clustering. For dense urban cores, deploy **pure dynamic-priced $(m+k)\times(m+k)$ Hungarian batching ($\Delta = 5.0\text{ s}$) with proactive idle repositioning disabled by default** (`DoubleQLearningPolicy` retained as an experimental pluggable arm).

---

## 7. Documentation & Authors

- **Final System Report:** [`project_report_final/AetherGrid_Final_Report.pdf`](project_report_final/AetherGrid_Final_Report.pdf) ([LaTeX source](project_report_final/main.tex))
- **Initial Proposal & Slides:** [`Project_Proposal_&_ppt/`](Project_Proposal_%26_ppt/)
- **UML / DFD / ER Diagrams & Screenshots:** [`docs/`](docs/)
- **Formal Test Cases Report (58/58):** [`docs/AetherGrid_Test_Cases_Report.pdf`](docs/AetherGrid_Test_Cases_Report.pdf) ([LaTeX source](docs/raw_assets/test_cases_report.tex))
- **Empirical Output Artifacts:** [`Aether/experiments/results/`](Aether/experiments/results/) and [`Aether/data/manhattan_traffic_profile.json`](Aether/data/manhattan_traffic_profile.json)

*(Note: Modes `--mode verify`, `--mode train`, `--mode fetch-traffic`, `--mode compare-runs`, and Phase A--E test suites require all modules including `Aether/ai/` and `Aether/verification/` to be present in the working tree.)*

**Authors:**  
- **Sparsh Verma** — `1024240011`  
- **Vishal Singla** — `1024240009`
