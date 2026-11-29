# Project Journal

**Name:** Vishal Singla  
**Roll No.:** 1024240009  
**Course:** UCS503P – Software Engineering  
**Project:** AetherGrid AI – Autonomous Multi-Agent Logistics & Emergency Dispatch Simulation  
**Presented to:** Dr. Zeelani  
**Institute:** Thapar Institute of Engineering and Technology  

---

## Week 01 (2026-08-10 to 2026-08-16) — Repository Initialization & Logistics/EMS Unification
- **Focus:** GitHub repository setup, literature survey on EMS/VRPTW dispatchers, and defining baseline simulator requirements.
- **Key Decisions:**
  - Unified emergency triage (medical, fire, hazmat, police) and parcel logistics (vans/drones) onto one role-gated fleet graph so shared congestion affects all urban responders realistically.
  - Selected greedy nearest-unit dispatch (`GreedyDispatcher`), exact Hungarian matching (`HungarianDispatcher`), and GA-VRPTW as core comparators.
- **Obstacles & Fixes:**
  - *Obstacle:* Combining hard priority weights with soft parcel time windows initially allowed urgent medical calls to be starved or misassigned during supply bursts.
  - *Resolution:* Specified an explicit deferral-cost slot design and strict `ELIGIBLE_ROLES` gating ahead of implementation.

---

## Week 02 (2026-08-17 to 2026-08-23) — Proposal Compilation, Gantt Milestones & Scope Alignment
- **Focus:** Issuing proposal PDFs/LaTeX (`Project_Proposal_&_ppt/`) and mapping project milestones (`gantt_chart_aethergrid.xlsx`).
- **Key Decisions:**
  - Locked dual-phase evaluation criteria: algorithmic solver benchmarks on synthetic grids (`16x16`, `32x32`, `50x50`) plus real OpenStreetMap Manhattan geometry, backed by automated unit tests before any UI work.
- **Obstacles & Fixes:**
  - *Obstacle:* Upload version drift between initial `project_proposal.pdf` and updated `project_proposal_0.tex` / `1.tex` drafts.
  - *Resolution:* Cleaned up stale proposal copies, standardized `README.md` attribution, and aligned deliverable timelines across 4 months.

---

## Week 03 (2026-08-24 to 2026-08-30) — Pathfinding Baselines & Bidirectional Search Analysis
- **Focus:** Reviewing shortest-path optimality guarantees across Dijkstra, Dynamic A\*, Weighted A\*, and Bidirectional A\*.
- **Key Decisions:**
  - Established Dijkstra ($h = 0$) as the exact ground-truth baseline, Dynamic A\* as the primary optimal workhorse, and Weighted A\* ($\varepsilon = 2.5$) as an explicit bounded-suboptimal speed comparator.
- **Obstacles & Fixes:**
  - *Obstacle:* Textbook bidirectional stopping checks occasionally terminate early with suboptimal paths when asymmetric one-way edge weights differ in forward vs. backward potentials.
  - *Resolution:* Designed regression tests directly comparing Bidirectional A\* against Dijkstra across asymmetric directed corridors.

---

## Week 04 (2026-08-31 to 2026-09-06) — Rubric Alignment, Licensing & Documentation Hierarchy
- **Focus:** Structuring repository documentation (`docs/`), MIT `LICENSE`, selection criteria, and engineering templates.
- **Key Decisions:**
  - Kept runtime strictly isolated in a lightweight Python `venv` with zero external web/JS build steps (`npm`/`webpack`) so evaluators can start Mission Control with a single `python3 -m Aether.cli` command.
- **Obstacles & Fixes:**
  - *Obstacle:* Placeholder files (`todo`, temporary folders) and static HTML pages conflicted with dynamic simulation endpoints.
  - *Resolution:* Separated static architecture diagrams cleanly into `docs/` and reserved `Aether/web/static/index.html` exclusively for the live REST/SSE Mission Control client.

---

## Week 05 (2026-09-07 to 2026-09-13) — Diagrams, Mission Control HMI, Corridor Shifts & HazMat Triage
- **Focus:** Producing Use Case & DFD Levels 0–2 diagrams (`docs/`) and building the live OpenStreetMap Mission Control server (`Aether/web/server.py`, `static/index.html`) + corridor safety tests (`test_corridor_closure.py`).
- **Key Decisions:**
  - Adopted HTML5 `<canvas>` rendering in Leaflet (`L.canvas`) to sustain 60 FPS pan/zoom across `18,912` Manhattan nodes (`manhattan_large.osm`) and `24,164` corridors.
  - Modeled real NYC priority snow-plow arteries (Central Park West, Broadway, 5th Ave at $1.10\times$) vs. unplowed secondary avenues ($2.15\times$) and riverfront flood zones ($1.85\times$), producing **93.7% corridor path divergence** under weather shifts, plus Weighted A\* ($\varepsilon = 2.5$) yielding **$5.5\times$ speedup** ($88.8\%$ path divergence).
- **Obstacles & Fixes:**
  - *Obstacle 1 (CartoDB API Watermarks):* CartoDB tile endpoints required authentication watermarks. *Fix:* Switched to zero-key Esri World Dark Gray Canvas, standard OSM, Esri Satellite, and OpenTopoMap tiles.
  - *Obstacle 2 (Microscopic Road Click Misses):* Default `0 px` canvas hit tolerance made clicking 60 m Manhattan corridors nearly impossible at zoom 13. *Fix:* Configured `tolerance: 15` plus screen-space `findNearestEdge(..., maxPixels=35)`.
  - *Obstacle 3 (OSM Micro-Segment Bypass Leaks & Street Name Loss):* Closing one 10 m OSM sub-segment left adjacent segments open and `close_edge` overwrote street names. *Fix:* Added dedicated immutable `EdgeData.street_name` and bidirectional BFS `get_corridor_block()` stopping at 4-way intersections (`test_corridor_closure.py`).
  - *Obstacle 4 (HazMat Level-3 Over-Escalation):* A single 9-segment spill on Park Ave South falsely triggered Level 3 spacesuits (`9 >= 4`). *Fix:* Built contiguous corridor clustering + micro-gap bridging (`Level 1/2/3 PPE` triage verified by `18/18` passing tests).

---

## Week 06 (2026-09-14 to 2026-09-20) — Exact $(m+k)\times(m+k)$ Hungarian Deferral Dispatcher
- **Focus:** Implementing `HungarianDispatcher`, `hungarian_solve`, and `GreedyDispatcher` (`Aether/ai/dispatchers.py`).
- **Key Decisions:**
  - Designed the square $(m+k)\times(m+k)$ block cost matrix (`A`: priority/tardiness real match $w_j(\eta_{ij} + \mu\max(0, t+\eta_{ij}-D_j))$, `B`: $0\text{ s}$ unit hold, `C`: explicit deferral $w_j(U_{\mathrm{def}} + \mu\max(0, t+\Delta-D_j))$, `D`: slack zero) paired with $O((m+k)^3)$ dual propagation $(u, v)$.
  - Enforced runtime dual-feasibility and Invariant I5 dominance checks (`hungarian_obj <= greedy_obj`) on every dispatch window.
- **Obstacles & Fixes:**
  - *Obstacle:* Direct $m \times k$ rectangular matching forced incompatible vehicle roles onto leftover calls or stranded urgent low-index incidents during supply deficits.
  - *Resolution:* Explicit $M_{\mathrm{forbid}} = 10^9$ gating + diagonal deferral block `C` solved both burst starvation and role safety cleanly (`100` random brute-force matrix checks + `50` window I5 audits).

---

## Week 07 (2026-09-21 to 2026-09-27) — Multi-Stop Genetic VRPTW Logistics Solver
- **Focus:** Building `GeneticVRPTWDispatcher` (`Aether/ai/dispatchers.py`) for multi-drop logistics tours with hard time windows.
- **Key Decisions:**
  - Implemented elitist permutation GA with ordered/PMX crossover operators running strictly on isolated `rng.ga` streams so evolutionary exploration stays 100% deterministic and non-interfering.
- **Obstacles & Fixes:**
  - *Obstacle:* Naive random swaps occasionally violated earliest-waiting time constraints without triggering explicit fitness penalties.
  - *Resolution:* Evaluated cumulative arrival wait + lateness against `lower_bound_s` in every fitness pass (`test_genetic_vrptw_windows_elitism_and_determinism`).

---

## Week 08 (2026-09-28 to 2026-10-04) — Bidirectional A\* Exactness Audit & Regression Guarding
- **Focus:** Eliminating subtle edge-case divergence in asymmetric weighted graphs (`Aether/core/traversal.py`).
- **Key Decisions:**
  - Audited Bidirectional A\* termination criteria across dense synthetic grids and 1,529-node Manhattan OSM components.
- **Obstacles & Fixes:**
  - *Obstacle:* An early stopping approximation (`1.5x` upper bound / dual-side pop) could terminate before a slightly lower-cost asymmetric path closed in the opposite priority queue.
  - *Resolution:* Replaced stopping criterion with provably exact `min_f >= best_cost or min_b >= best_cost` under single-side minimum-priority expansion and locked it with `test_bidirectional_exact_optimality_regression`.

---

## Week 09 (2026-10-05 to 2026-10-11) — Real-Time 10 Hz SSE Streaming & `LiveSimulationController`
- **Focus:** Implementing `Aether/web/live_sim.py` and upgrading `Aether/web/server.py` for non-blocking live multi-agent simulation playback.
- **Key Decisions:**
  - Built thread-safe `LiveSimulationController` wrapping `SimulationEngine` so live Mission Control ticks stay byte-identical to headless runs (`test_live_controller_determinism_matches_headless`).
  - Replaced heavy polling with monotonic `seq`-indexed `10 Hz` Server-Sent Events (`/api/sim/stream`) sending compact delta frames plus full keyframe resync (`/api/sim/diff`) if sequence gaps occur.
- **Obstacles & Fixes:**
  - *Obstacle:* High-frequency browser polling flooded stdout with `GET /api/` HTTP access logs and risked frame tearing during strategy switches.
  - *Resolution:* Suppressed routine `GET /api/` log spam and synchronized strategy hot-swaps (`greedy`, `hungarian`, `hungarian_mexclp`, `hungarian_doubleq`) cleanly inside controller locks without resetting simulation clocks.

---

## Week 10 (2026-10-12 to 2026-10-18) — Interactive Mission Control Telemetry & Strategy Hot-Swapping
- **Focus:** End-to-end REST + frontend wiring (`Aether/web/static/index.html`, `test_phase_c.py`) and comparative strategy playback.
- **Key Decisions:**
  - Added `/api/sim/benchmark_compare`, `/api/sim/disrupt`, `/api/sim/inspect`, and live Wilson 95% binomial SLA bounds directly in the browser telemetry sidebar.
- **Obstacles & Fixes:**
  - *Obstacle:* At $t = 360\text{ s}$ with `servicing == 4`, live HUD showed `mean_response_s: 0.0` and `sla_rate: 0.0` because KPIs waited until incidents moved to `COMPLETED` (after 6–25 min on-scene service).
  - *Resolution:* Refactored `_compute_kpis()` to compute response time, weighted latency, breaches, and Wilson SLA over **arrived** incidents (`arrival_at_scene_s is not None`) while still reporting both `arrived` and `completed` counters (`test_live_sim_kpis_update_on_arrival_before_completion`).

---

## Week 11 (2026-10-19 to 2026-10-25) — CLI Integration & Unified Multi-Mode Runner
- **Focus:** Unifying simulation demos, heavy benchmarks, test suites, training, verification, and web Mission Control under `Aether/cli.py`.
- **Key Decisions:**
  - Exposed `--mode` presets (`web`, `serve`, `demo`, `experiments`, `benchmark`, `test`, `verify`, `train`, `fetch-traffic`, `compare-runs`), `--scenario`, `--seeds`, `--train-episodes`, `--workers`, and `--sweep`.
- **Obstacles & Fixes:**
  - *Obstacle:* Fixed-width table formatting in `--mode compare-runs` clipped `CONFIRMED` to `CONFIRME` and mis-aligned mixed scenarios.
  - *Resolution:* Adjusted column padding and standardized archived vs. live JSON summary schemas cleanly.

---

## Week 12 (2026-10-26 to 2026-11-01) — Full Software Engineering UML Package & Phase-1 Report
- **Focus:** Authoring and refining vector TikZ/LaTeX software engineering diagrams (`class_diagram.tex`, `collaboration.tex`, `sequence.tex`, `deployment.tex`) and initial unit test verification PDF (`docs/`).
- **Key Decisions:**
  - Modeled all implemented and HazMat safety subsystems consistently across static (`Class`, `ER`), structural (`Deployment`, `Collaboration`), and behavioral (`Sequence`, `Activity`) views.
- **Obstacles & Fixes:**
  - *Obstacle:* Initial `sequence` and `deployment` PDFs had overlapping activation bars and clipped right margins.
  - *Resolution:* Corrected lifelines, margins, and typography in `docs/raw_assets/*.tex` and verified clean renders.

---

## Week 13 (2026-11-02 to 2026-11-08) — Active-Edge Tracking, Dirty ETA Caching & Parallel Pools
- **Focus:** Eliminating $O(|E|)$ per-tick simulation bottlenecks (`Aether/core/congestion.py`, `ai/eta_cache.py`, `verification/benchmark_runner.py`).
- **Key Decisions:**
  - Tracked only `sorted(self.active_edges)` during `CongestionManager.step(dt)` rather than iterating every edge across 1,529+ node networks.
  - Exposed `dirty_edges` so `ETACache` only invalidates affected cached origin/destination pairs while preserving exact equivalence to uncached Dijkstra (`test_active_edge_congestion_and_dirty_eta_cache_exact`).
  - Added `ProcessPoolExecutor` multi-worker seed evaluation (`--workers 4`).
- **Obstacles & Fixes:**
  - *Obstacle:* `StaticPostingPolicy.reset_episode_state()` crashed with `AttributeError` trying to clear a non-existent `eta_cache`.
  - *Resolution:* Replaced with clean stateless `pass` (`test_static_posting_reset_episode_state_safe`) and achieved $\approx 10\times$ benchmark speedup with bit-identical `sha256` across `workers=1` vs. `workers=4`.

---

## Week 14 (2026-11-09 to 2026-11-15) — Offline NYC Open Data Speed & Crash Ingestion
- **Focus:** Building zero-dependency Socrata API ingestion (`Aether/data/nyc_traffic_fetcher.py`) and runtime blending (`Aether/core/traffic_profile.py`).
- **Key Decisions:**
  - Used stdlib `urllib.request` (zero `requests` bloat) to cache 7 days of NYC DOT Traffic Speeds (`i4gi-tjb9`: `13,801` observations) and 28 days of NYPD Motor Vehicle Collisions (`h9gi-nx95`: `880` crashes, `57` severe multi-injury/fatal stranding templates) inside `Aether/data/manhattan_traffic_profile.json` so simulations never stall on live API limits.
  - Blended real background congestion with live fleet load via probabilistic independence union $\rho_e(t) = 1 - (1 - \rho_{\mathrm{bg}})(1 - \rho_{\mathrm{fleet}})$.
- **Obstacles & Fixes:**
  - *Obstacle:* Naive additive congestion capping clipped peak Manhattan corridors at `1.0` early, hiding dynamic fleet self-congestion effects.
  - *Resolution:* Smooth independence blending + terrain scaling (`HIGHWAY 1.10`, `ARTERIAL 1.00`, `URBAN 0.90`) preserved backward compatibility when `traffic_profile=None`.

---

## Week 15 (2026-11-16 to 2026-11-22) — Batch Window ($\Delta \times \mu$) Sweep & MEXCLP Comparison
- **Focus:** Running full post-traffic $k=20$ paired experiments and batch window sensitivity sweeps (`phase_d_nyc_traffic_grid.json`).
- **Key Decisions & Findings:**
  - Executed the 9-point $\Delta \in \{5, 10, 20\}\,\text{s} \times \mu \in \{0.5, 2.0, 5.0\}$ sweep, identifying **$\Delta = 5.0\text{ s},\; \mu = 2.0$** as the optimal latency-optimality knee (`336.29 s` mean, `80.31%` SLA; wider $\Delta = 20\text{ s}$ degraded response to `349.58 s` and SLA to `78.71%`).
  - Upgraded `MEXCLPPolicy` to allocate role-aware posts rather than fleet-agnostic sector counts, yet real NYC traffic still showed MEXCLP adding `+62.5 s` delay and `+69.0%` energy overhead—corroborating Limitation `L13`.

---

## Week 16 (2026-11-23 to 2026-11-29) — Patch Sync, Final Verification & On-Demand `ngrok` WebUI
- **Focus:** Merging split delivery patches cleanly across Windows/Linux clones, regenerating verified documentation, and scripting on-demand `ngrok` public tunneling for Mission Control.
- **Key Decisions & Fixes:**
  - Coordinated full patch convergence (`b402636`: `Aether/` package parity verified with **0 differences** and **58/58 unit tests passing** in `79.989 s`).
  - Avoided permanent cloud hosting costs (e.g., Vercel, which cannot host stateful 10 Hz SSE Python threading threads anyway) by creating a configurable on-demand launcher (`scripts/deploy_ngrok.py` + `scripts/ngrok.env.example`) that starts Mission Control, awaits `/api/status` readiness before exposing the tunnel, prevents SSE proxy buffering (`X-Accel-Buffering: no`), prints the temporary HTTPS share link, and tears everything down cleanly on `Ctrl+C`.
