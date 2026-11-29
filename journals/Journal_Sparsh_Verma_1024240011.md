# Project Journal

**Name:** Sparsh Verma  
**Roll No.:** 1024240011  
**Course:** UCS503P – Software Engineering  
**Project:** AetherGrid AI – Autonomous Multi-Agent Logistics & Emergency Dispatch Simulation  
**Presented to:** Dr. Zeelani  
**Institute:** Thapar Institute of Engineering and Technology  

---

## Week 01 (2026-08-10 to 2026-08-16) — Repository Setup, Problem Framing & Stack Decision
- **Focus:** Domain scoping, dependency minimalism, and unified cost-unit definition.
- **Key Decisions:**
  - Chose pure Python 3.11+ Standard Library + `numpy` only over heavier traffic simulators (SUMO / ROS2) so pathfinding, matrix matching, and statistical tests execute deterministically with zero binary lock-in.
  - Standardized all routing, congestion, weather, and SLA deadline terms into **effective seconds** ($c(e,t)$), allowing travel time and lateness penalties to combine without arbitrary scaling constants.
- **Obstacles & Fixes:**
  - *Obstacle:* Early design coupled fleet-routing metrics directly to Euclidean pixel coordinates, breaking when switching between synthetic grids and metric geographic bounds.
  - *Resolution:* Separated graph geometry (`x, y` in meters) from normalized congestion/weather factors at the pricing abstraction boundary.

---

## Week 02 (2026-08-17 to 2026-08-23) — Design Proposal & Pre-Registered Scientific Protocol
- **Focus:** Drafting `AEG-RPT-001 Rev 0.1.0` (`project_proposal_1.tex`) and locking falsifiable hypotheses.
- **Key Decisions:**
  - Pre-registered three formal hypotheses (**H1** Hungarian vs. Greedy, **H2** RL repositioning vs. Hungarian with a $+25\%$ energy cap, **H3** disruption recovery Invariant I1) *before* writing simulation runtime code to eliminate post-hoc p-hacking.
  - Fixed Holm–Bonferroni multiple-comparison adjustment strictly to the confirmatory statistical family `["H1", "H2"]` ($m = 2$, $\alpha = 0.05$).
- **Obstacles & Fixes:**
  - *Obstacle:* Confusion between `project_proposal_0.tex` and `0.1.0.tex` revisions caused conflicting PDF outputs during upload.
  - *Resolution:* Consolidated onto `Project_Proposal_&_ppt/project_proposal_1.tex` as the canonical Rev `0.1.0` baseline and retired duplicate draft files.

---

## Week 03 (2026-08-24 to 2026-08-30) — Cost-Field Mathematics & Hard Invariant Specification
- **Focus:** Deriving the master traversal pricing equation and formal admissibility proof.
- **Key Decisions:**
  - Formulated $c(e, t) = \ell_e \tau_e (1 + \alpha_{\mathrm{eff}} \rho_e(t)) \omega_{\mathrm{eff}}(e, W_t) + \beta \mathbf{1}[\text{hazard}_e(t)]$ with $\alpha = 0.85$, siren attenuation $0.35$, and $\beta = 45.0\,\text{s}$.
  - Proved Euclidean admissibility $h(u, g) = \|u - g\|_2 / v_{\max} \le c^\star(u, g)$ whenever $\tau_e \ge 1, \omega_{\mathrm{eff}} \ge 1, \rho_e \ge 0$.
  - Established hard invariants **I1** (zero closed-edge entry) through **I5** (Hungarian batch optimality).
- **Obstacles & Fixes:**
  - *Obstacle:* Zero-free-flow degenerate edges in synthetic test graphs risked zero-weight loops in A\*.
  - *Resolution:* Added `min_cost_epsilon = 1e-4` floor on $\ell_e$ inside `CostModelParameters`.

---

## Week 04 (2026-08-31 to 2026-09-06) — Architecture Vault Baseline & Repo Organization
- **Focus:** Writing the 12-phase technical vault specifications (`vault/00..12`) and project governance artifacts.
- **Key Decisions:**
  - Partitioned PRNG streams from a single master `SeedSequence` (`arrivals`, `service`, `marks`, `rl`, `ga`, `weather`) so changing an AI policy never alters incident arrival schedules (CRN Invariant I4).
  - Enforced Layer Separation (Assumption 5.1): idle repositioning runs strictly between dispatch windows on macro-sectors without overriding Hungarian assignments.
- **Obstacles & Fixes:**
  - *Obstacle:* Experimental GitHub Pages / `mkdocs.yml` static wrappers cluttered the root workspace without serving live Python SSE telemetry.
  - *Resolution:* Removed static site scaffolds in favor of a dedicated zero-framework Python HTTP server and clean `docs/` artifact layout.

---

## Week 05 (2026-09-07 to 2026-09-13) — Phase 01 Engine, OSM Tarjan SCC & Multi-Scale Shootout
- **Focus:** Implementing `Aether/core/` (`graph.py`, `pricing.py`, `congestion.py`, `osm_loader.py`, `traversal.py`) and verifying Phase 01 experiments (`11/11` tests).
- **Key Decisions:**
  - Built streaming XML `iterparse` OpenStreetMap ingestion (`manhattan_midtown.osm`: `2,175` nodes, `2,774` edges) plus complete Manhattan Island (`manhattan_large.osm`: `18,912` nodes, `24,164` corridors).
  - Used EWMA congestion smoothing ($\tau_{\text{smooth}}$) to prevent route chatter under pulsed arrivals ($85.89\%$ variance reduction measured: $0.2400 \to 0.0339$).
- **Obstacles & Fixes:**
  - *Obstacle 1 (`AssertionError: Goal node must be reachable!`):* Raw OSM graphs contained directed one-way slip-road dead ends when extracted with weak connectivity. *Fix:* Implemented iterative Tarjan Strongly Connected Component extraction (`OSMRoadNetworkLoader`), yielding a guaranteed-reachable `1,529`-node / `1,974`-edge Midtown SCC.
  - *Obstacle 2 (`test_headless_demo_simulation_execution` failure):* Bridge closure at fixed $t = 12\text{ s}$ triggered after vehicle arrival on compact $6 \times 6$ test grids. *Fix:* Scheduled demo disruptions proportionally ($\lfloor L/4 \rfloor, \lfloor L/3 \rfloor, \lfloor L/2 \rfloor$ of planned path length).
  - *Obstacle 3 (`ModuleNotFoundError: No module named 'Aether'`):* Fixed via root `sys.path[0]` bootstrap in `Aether/run_demo.py`.
- **Verified Results:** `2,462` admissibility pairs checked with `0` violations; `30/30` closure cuts rerouted in `0.570 ms` mean latency (`1.150x` detour ratio).

---

## Week 06 (2026-09-14 to 2026-09-20) — Phase A Design: Six-State Fleet FSM & Battery Kinetics
- **Focus:** Extending single-vehicle pathfinding into a continuous multi-agent discrete-event kernel (`Aether/core/engine.py`, `agents.py`, `incidents.py`, `rng.py`).
- **Key Decisions:**
  - Designed the 6-state hybrid FSM (`IDLE`, `EN_ROUTE`, `SERVICING`, `SEEKING_CHARGER`, `RECHARGING`, `RELOCATING`) with mid-relocation emergency preemption.
  - Integrated tare empty-vehicle propulsion drag ($p_{\text{idle}} = 1.5\text{ kW}$, $p_{\text{drive}} = 1.2\text{ kW/mps}$) and Constant-Current Constant-Voltage (CC-CV) charging tapering above `80%` SoC.
- **Obstacles & Fixes:**
  - *Obstacle:* Sampling lognormal on-scene durations lazily when vehicles reached the scene caused CRN drift between policies whenever dispatch order changed.
  - *Resolution:* Switched to **eager service-duration draws** at incident birth inside `IncidentGenerator` using dedicated `rng.service`.

---

## Week 07 (2026-09-21 to 2026-09-27) — Non-Homogeneous Poisson Arrivals & Grace-Exit Semantics
- **Focus:** Hardening time-varying NHPP incident streams and continuous mid-edge movement invariants.
- **Key Decisions:**
  - Implemented Lewis–Shedler thinning for diurnal Poisson intensity waves and verified time-rescaled inter-arrival intervals match $\mathrm{Exp}(1)$.
  - Formalized mid-edge grace-exit behavior: if edge $(u, v)$ closes while an agent is mid-segment, the agent exits safely onto $v$ and replans on the next tick ($\text{lag} \le 1$) without ever entering a closed edge.
- **Obstacles & Fixes:**
  - *Obstacle:* Low-battery preemption while `EN_ROUTE` risked dropping the assigned incident silently.
  - *Resolution:* Added `Guard 1` preemption logic releasing unassigned calls back into `BUFFERED` while preserving the incident's original `arrival_time_s` SLA clock.

---

## Week 08 (2026-09-28 to 2026-10-04) — Phase B Pathfinding Acceleration: Entrance-Portal HPA\*
- **Focus:** Reducing routing CPU overhead on large grids (`Aether/ai/hpa_star.py`, `eta_cache.py`).
- **Key Decisions:**
  - Constructed chunked cluster boundary portals for Hierarchical Pathfinding A\* (`HPAStarRouter`), bounding abstract graph size strictly below `0.25 * |V|`.
  - Built direction-adaptive `ETACache` supporting both forward and reverse Dijkstra queries with automatic invalidation on road closures or $>15\%$ congestion drift.
- **Obstacles & Fixes:**
  - *Obstacle:* Mid-run closures stale-cached full chunk abstractions across unaffected regions, causing unnecessary full-graph rebuild spikes.
  - *Resolution:* Added dirty-chunk selective invalidation so only clusters bordering toggled edges recompute local boundary weights while holding suboptimality $\le 1.25\times$.

---

## Week 09 (2026-10-05 to 2026-10-11) — Repositioning MDP & Tabular Double Q-Learning v1
- **Focus:** Designing idle fleet repositioning (`Aether/ai/repositioning.py`) across `StaticPostingPolicy`, `MEXCLPPolicy`, and `DoubleQLearningPolicy`.
- **Key Decisions:**
  - Partitioned urban graphs into $4 \times 4$ spatial sectors with Euclidean anchor nodes and 5 discrete actions (`STAY`, `N`, `S`, `E`, `W`).
  - Selected Double Q-Learning ($Q_A, Q_B$) to curb maximization bias under noisy Poisson arrivals, plus a rolling TD-error watchdog falling back to MEXCLP if unstable.
- **Obstacles & Fixes:**
  - *Obstacle:* Sequential greedy repositioning caused multiple idle vehicles in the same tick to stampede into the same highest-demand sector ("herding").
  - *Resolution:* Added projected occupancy increments during sequential selection, verified by `test_sequential_anti_herding_and_mexclp_coverage`.

---

## Week 10 (2026-10-12 to 2026-10-18) — Pure-NumPy Double DQN Baseline & Training Isolation
- **Focus:** Implementing the optional zero-PyTorch MLP Double DQN arm and strict train/eval seed separation (`Aether/verification/training.py`).
- **Key Decisions:**
  - Implemented forward/backward passes, target-network sync, and replay buffer strictly in NumPy with deterministic `rng.rl` initialization (`test_numpy_double_dqn_learning_and_determinism`).
  - Isolated training episodes strictly on seeds `1000+` while freezing Q-tables (`training=False`) before evaluating on held-out seeds `1..20`.
- **Obstacles & Fixes:**
  - *Obstacle:* Episode resets originally risked clearing accumulated Q-tables alongside temporary pending transition tracking.
  - *Resolution:* Split `reset_episode_state()` to clear only per-episode trackers (`_pending`, `_tracker`) while leaving `q_a`/`q_b` intact, audited by `test_rl_train_freeze_and_episode_reset_isolation`.

---

## Week 11 (2026-10-19 to 2026-10-25) — Zero-SciPy Statistical Verification Engine
- **Focus:** Building exact pure-Python / NumPy statistical inference (`Aether/verification/stats.py`).
- **Key Decisions:**
  - Implemented Lentz continued-fraction regularized incomplete beta $I_x(\mathrm{df}/2, 1/2)$ (`EPS = 3e-12`) for exact Student-$t$ $p$-values, exact dynamic-programming Wilcoxon signed-rank distributions, Wilson 95% binomial CIs, and 10,000-replicate paired bootstrap intervals.
  - Verified every routine against SciPy reference values to `< 1e-10` accuracy while keeping runtime SciPy-free.
- **Obstacles & Fixes:**
  - *Obstacle:* Zero paired differences (`d_r == 0`) skewed rank totals in naive Wilcoxon implementations.
  - *Resolution:* Filtered zero differences consistently before DP signed-rank enumeration.

---

## Week 12 (2026-10-26 to 2026-11-01) — UML Architecture Sync & Initial Pre-Traffic Verification
- **Focus:** Completing `class_diagram`, `sequence`, `collaboration`, `deployment` LaTeX models (`docs/`) and running initial Phase D $k=20$ experiments.
- **Key Decisions:**
  - Issued initial $k=20$ Pre-Traffic v1 verification (`burst_eval`, `20` train episodes): confirmed **H1** ($\bar{d} = -129.85\,\text{s}$, $p_{\mathrm{adj}} = 2.0\times 10^{-6}$) and **H3** (`5/5` disruption scenarios, `0` violations).
- **Obstacles & Fixes:**
  - *Obstacle (**Honest Negative Finding — H2 Falsified v1**):* Double-Q v1 reduced mean response by `-12.80 s`, **but breached the pre-registered $+25\%$ energy cap at `+30.67%` (`+68.92 MJ`)** due to excessive deadheading under unscaled joule penalties.
  - *Decision:* Archived v1 faithfully (`phase_d_burst_eval_v1_archive.json`) rather than hiding the energy failure, and diagnosed reward scaling as a Phase E/Hydrogen fix.

---

## Week 13 (2026-11-02 to 2026-11-08) — Pre-Traffic & Post-Traffic Verification Harness (`benchmark_runner.py`)
- **Focus:** Orchestrating automated multi-arm paired CRN runs, schema `aeg-bench-1`, and `determinism_audit`.
- **Key Decisions:**
  - Added automated `determinism_audit` verifying identical canonical JSON SHA-256 (`054a929eff94272c...`) across repeated headless runs and `LiveSimulationController`.
  - Audited all 5 adversarial **H3** disruption stress tests (`bridge_closure_mid_run`, `spatial_hazmat_corridor`, `blizzard_weather_shift`, `compound_closure_and_burst`, `mid_edge_grace_exit_closure`).
- **Obstacles & Fixes:**
  - *Obstacle:* Full $k=20$ multi-arm runs initially took minutes serially because `CongestionManager` and `ETACache` scanned all graph edges every tick.
  - *Resolution:* Flagged full-graph sweeps as the primary CPU bottleneck for optimization in Week 15.

---

## Week 14 (2026-11-09 to 2026-11-15) — RL v2 Reward Redesign ($1.0\text{ MJ}$ Calibration & Potential Shaping)
- **Focus:** Redesigning Double Q-Learning v2 to eliminate excessive idle fuel/energy burn (`Aether/ai/repositioning.py`).
- **Key Decisions:**
  - Reduced state tuple to compact `(sector_id, is_overcrowded, deficit_dir, rush_phase)` (`33`–`42` visited states), introduced a `30.0 s` minimum idle-dwell guard (`min_idle_s`), normalized move energy cost by $E_{\mathrm{move\_ref}} = 1.0\text{ MJ}$ (`w_energy = 0.35`), and added potential-based role coverage shaping $\Delta\Phi$.
  - Assigned localized response credit (`1.0` direct responder, `0.25` in-sector support) rather than noisy global fleet reward.
- **Obstacles & Fixes:**
  - *Obstacle:* Under uniform `burst_eval` demand, $1.0\text{ MJ}$ scaling pushed RL v2 toward mostly `STAY` (`-0.16 s`, `+0.67%` energy, $p_{\mathrm{adj}} = 0.0853$), confirming stationary hold beats blind proactive roaming without strong spatial sinks.

---

## Week 15 (2026-11-16 to 2026-11-22) — Real NYC Open Data Post-Traffic Runs & Root-Cause L13
- **Focus:** Evaluating all 4 arms under cached Manhattan DOT speeds (`13,801` rows) & NYPD crash intensity (`880` crashes, `57` templates) across `nyc_traffic_grid`.
- **Key Decisions & Measured Outcomes:**
  - Confirmed **H1** ($\bar{d} = -14.76\,\text{s}$, $+3.48\text{ pp}$ SLA, $p_{\mathrm{adj}} = 0.0272$) and **H3** (`5/5` green).
  - Observed **H2 Falsified** under real NYC load: RL v2 (`355.81 s`) crushed role-aware MEXCLP (`411.32 s`, `-55.52 s`, $p < 10^{-5}$) and slashed deadhead energy overhead from `+69.0%` down to `+5.57%`, yet trailed stationary pure Hungarian (`348.84 s`) by `+6.97 s` ($p_{\mathrm{adj}} = 0.9955$).
- **Root-Cause Synthesis (**Limitation L13**):**
  - Identified 4 structural reasons: (1) incidents complete on scene rather than transporting patients to centralized hospitals, so vehicles naturally equilibrate along empirical call density; (2) asymmetric Poisson guessing risk on a compact `4.8 km × 4.8 km` grid; (3) Invariant I1 mid-edge commitment lag + centroid drag; and (4) deadheading injects $\rho_{\mathrm{fleet}}$ self-congestion. Recommended deploying pure Hungarian ($\Delta = 5.0\text{ s}, \mu = 2.0$) with repositioning disabled by default.

---

## Week 16 (2026-11-23 to 2026-11-29) — Final Reports (`AEG-RPT-001` & `AEG-TST-001`), Windows Fixes & Release
- **Focus:** Drafting and visually auditing the 35-page final report (`project_report_final/AetherGrid_Final_Report.pdf`), rewriting the 58-test report (`docs/AetherGrid_Test_Cases_Report.pdf`), and fixing cross-platform repo issues.
- **Key Decisions & Fixes:**
  - Fixed Windows NTFS clone failures (`error: invalid path`) by renaming trailing-space directories (`"project report final "` $\rightarrow$ `project_report_final/`, `"project report prototype stage "` $\rightarrow$ `project_report_prototype_stage/`) and pruning all tracked `*.pyc` caches.
  - Computed tight bounding-box trims via `gs -sDEVICE=bbox` for all 11 external PDF figures so every UML/DFD/ER chart renders full-scale without dead whitespace, fixed planar FSM edge crossings (`fig:fsm`), rewrote all 58 test specifications with live results (`58/58 PASS` in `84.865 s`), and synced `README.md`.
