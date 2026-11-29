# AetherGrid-AI — Formal Verification & Empirical Results Report

**Provenance:** Measured empirical outputs from `Aether/experiments/results/` (zero projected placeholders).  
**Runtime Stack:** Python 3.14 Standard Library + `numpy` ONLY (zero SciPy, zero PyTorch, zero external web frameworks).

---

## 1. Provenance, Environment & Test Coverage

- **Automated Verification Suite:** **58 / 58 tests PASSING** (`python3 -m unittest discover -s Aether/tests -v` in `91.999 s`):
  - `test_phase1.py`: 11 / 11
  - `test_corridor_closure.py`: 10 / 10
  - `test_phase_a.py`: 9 / 9
  - `test_phase_b.py`: 9 / 9
  - `test_phase_c.py`: 6 / 6
  - `test_phase_d.py`: 8 / 8
  - `test_phase_e_traffic.py`: 5 / 5
- **Determinism Audit (Invariant I4):** **PASSED** (`sha256 = 054a929eff94272c`) — byte-identical across repeated headless `SimulationEngine` runs, 4-worker `ProcessPoolExecutor`, and live Mission Control `LiveSimulationController`.
- **Real-World NYC Traffic Profile Provenance (`Aether/data/manhattan_traffic_profile.json`):**
  - **Source:** `nyc_open_data_i4gi-tjb9_h9gi-nx95` (Manhattan bounding box `40.70–40.80, -74.02–-73.94`, `4 × 4` sector grid, cached offline for deterministic zero-starvation replay).
  - **NYC DOT Real-Time Traffic Speeds (`i4gi-tjb9`):** **`13,801`** observations (`2026-11-21T23:18:10` to `2026-11-28T23:18:10`, 7 days).
  - **NYPD Motor Vehicle Collisions (`h9gi-nx95`):** **`880`** crashes (`2026-10-28` to `2026-11-25`, 28 days), **`57`** severe multi-injury/fatal collision stranding templates.

---

## 2. Phase 1 Cost Model & Routing Verification (`phase1_experiments.json`)

- **Experiment 1 (A\* Heuristic Admissibility):** `0 / 2,462` violations (`100%` proven; $h/c^\star$ mean `0.3384`, min `0.0949`, max `0.8168`).
- **Experiment 2 (EWMA Congestion Damping):** Variance reduced from `0.2400` to `0.0339` (**`85.89%`** reduction, exceeding `> 60%` target).
- **Experiment 3 (Dynamic Closure Detour & Invariant I1):** `30 / 30` randomized cuts rerouted with `0` Invariant I1 violations, mean latency **`0.570 ms`** (max `0.852 ms`), mean detour cost ratio **`1.150×`**.
- **Verified Routing Engines (5):** Dijkstra, Dynamic A\*, Weighted A\* ($\varepsilon = 2.5$), Exact Optimal Bidirectional A\* (potential-pruned stopping condition `min_f >= best_cost or min_b >= best_cost`), and Dynamic Entrance-Portal HPA\* (`num_abstract_nodes < 0.25 * |V|`, dirty-chunk invalidation).

---

## 3. Pre-Registered Hypothesis Evaluation ($k = 20$ Paired CRN Seeds)

### Statistical Protocol
- **Paired Common Random Numbers (CRN):** Isolated 6-stream `SeedSequence` (`arrivals, service, marks, rl, ga, weather`); eager service-time draws; strictly disjoint RL/MEXCLP training seeds (`1000..`) vs. `20` held-out test seeds (`1..20`).
- **Exact Pure-Python Inference:** Exact Lentz incomplete-beta Student-$t$, exact DP Wilcoxon signed-rank, Wilson 95% binomial CIs, and step-down Holm-Bonferroni correction over the statistical family `["H1", "H2"]` ($m = 2$, $\alpha = 0.05$; deterministic `H3` evaluated separately).

### 3.1 Pre-Traffic v1 (Original Pre-Registered Baseline, `burst_eval`, `20` train eps)
| Arm | Mean Resp (s) | Weighted Resp (s) | SLA % | Energy (MJ) | Violations |
|---|---:|---:|---:|---:|---:|
| `greedy` | `909.37 s` | `952.52 s` | `56.38%` | `264.25` | `0` |
| `hungarian` | `779.52 s` | `839.35 s` | `62.03%` | `224.71` | `0` |
| `hungarian_mexclp` | `790.60 s` | `863.64 s` | `60.09%` | `296.24` | `0` |
| `hungarian_doubleq` | `766.72 s` | `828.05 s` | `62.47%` | `293.63` | `0` |

- **H1 (`CONFIRMED`):** `d_bar = -129.85 s` (`-14.3%`), 95% CI `[-170.13, -89.57] s`, $d_z = -1.509$, $p_{\mathrm{adj}} = 2 \times 10^{-6}$, SLA `+5.65 pp`, energy `-15.0%`.
- **H2 (`FALSIFIED`):** `d_bar = -12.80 s`, $p_{\mathrm{adj}} = 0.0418$, breached pre-registered $\le 25\%$ energy cap at **`+30.67%`** (`+68.92 MJ`), SLA `+0.44 pp` (n.s.), `beats_mexclp = True`.
- **H3 (`CONFIRMED`):** `5 / 5` disruption scenarios passed (`0` violations).

### 3.2 Pre-Traffic v2 (Post-Hoc RL v2 Energy-Scale Calibration, `burst_eval`, `60` train eps)
| Arm | Mean Resp (s) | Weighted Resp (s) | SLA % | Energy (MJ) | Violations |
|---|---:|---:|---:|---:|---:|
| `greedy` | `909.37 s` | `952.52 s` | `56.38%` | `264.25` | `0` |
| `hungarian` | `779.52 s` | `839.35 s` | `62.03%` | `224.71` | `0` |
| `hungarian_mexclp` | `791.14 s` | `864.02 s` | `60.09%` | `295.76` | `0` |
| `hungarian_doubleq` | `779.36 s` | `839.21 s` | `62.03%` | `226.22` | `0` |

*(Note: `greedy` and `hungarian` numbers are bit-identical to v1 after ~10× CPU optimization and 4-worker parallelism.)*
- **H1 (`CONFIRMED`):** `d_bar = -129.85 s`, $p_{\mathrm{adj}} = 2 \times 10^{-6}$.
- **H2 (`FALSIFIED`):** `d_bar = -0.16 s`, $p_{\mathrm{adj}} = 0.0853$, energy overhead **`+0.67%`** — once energy was scaled to $E_{\mathrm{move\_ref}} = 1.0\text{ MJ}$, RL converged to `STAY`.
- **H3 (`CONFIRMED`):** `5 / 5` disruption scenarios passed (`0` violations).

### 3.3 Post-Traffic Real NYC (`nyc_traffic_grid`, 1-wk DOT speeds + 28-day NYPD crashes + collisions, `60` train eps)
| Arm | Mean Resp (s) | Weighted Resp (s) | SLA % | Energy (MJ) | Violations |
|---|---:|---:|---:|---:|---:|
| `greedy` | `363.59 s` | `386.31 s` | `79.60%` | `187.99` | `0` |
| `hungarian` | `348.84 s` | `369.55 s` | `83.08%` | `183.83` | `0` |
| `hungarian_mexclp` | `411.32 s` | `426.86 s` | `81.48%` | `310.68` | `0` |
| `hungarian_doubleq` | `355.81 s` | `376.08 s` | `83.24%` | `194.07` | `0` |

- **H1 (`CONFIRMED`):** `d_bar = -14.76 s` (`-4.1%`), 95% CI `[-27.67, -1.85] s`, $d_z = -0.535$, $p_{\mathrm{adj}} = 0.0272$, Wilcoxon $p = 0.0145$, SLA `+3.48 pp` ($p = 0.0034$), energy `-2.2%`.
- **H2 (`FALSIFIED`):** `d_bar = +6.97 s` slower than `hungarian` ($p_{\mathrm{adj}} = 0.9955$), energy overhead **`+5.57%`**, though beating role-aware `MEXCLP` by **`-55.52 s`** ($p < 10^{-5}$) and slashing energy burn from `+69.0%` to `+5.57%`.
- **H3 (`CONFIRMED`):** `5 / 5` disruption scenarios passed (`0` violations).

---

## 4. H3 Deterministic Disruption Replay Suite (`5 / 5 CONFIRMED`)

| Scenario | Reroute Lag (Ticks) | Replans | Invariant Violations | Unserved | Replay SHA-256 Match |
|---|---:|---:|---:|---:|:---:|
| `bridge_closure_mid_run` | `0` | `17` | `0` | `0` | `True` |
| `spatial_hazmat_corridor` | `0` | `17` | `0` | `0` | `True` |
| `blizzard_weather_shift` | `0` | `16` | `0` | `0` | `True` |
| `compound_closure_and_burst` | `1` | `17` | `0` | `0` | `True` |
| `mid_edge_grace_exit_closure` | `1` | `17` | `0` | `0` | `True` |

---

## 5. Batch Window & Deadline Penalty Sensitivity Sweep ($\Delta \times \mu$)

| $\Delta$ (s) | $\mu$ | Mean Resp (s) | Weighted Resp (s) | SLA % | Energy (MJ) |
|---:|---:|---:|---:|---:|---:|
| `5.0` | `0.5` | `336.29` | `372.99` | `80.31%` | `79.809` |
| `5.0` | `2.0` | `336.29` | `372.99` | `80.31%` | `79.809` |
| `5.0` | `5.0` | `337.80` | `374.84` | `81.05%` | `80.693` |
| `10.0` | `0.5` | `341.21` | `377.60` | `80.31%` | `79.890` |
| `10.0` | `2.0` | `341.21` | `377.60` | `80.31%` | `79.890` |
| `10.0` | `5.0` | `342.83` | `379.60` | `81.05%` | `80.814` |
| `20.0` | `0.5` | `349.77` | `388.07` | `78.71%` | `80.167` |
| `20.0` | `2.0` | `349.58` | `387.81` | `78.71%` | `80.263` |
| `20.0` | `5.0` | `349.53` | `387.64` | `80.31%` | `81.622` |

- **Optimal Knee:** **$\Delta = 5.0\text{ s}$** (`336.29 s` mean, `80.31%` SLA at $\mu \in \{0.5, 2.0\}$; `337.80 s`, `81.05%` SLA at $\mu = 5.0$). Increasing $\Delta$ to `10 s` (`341.21 s`) and `20 s` (`349.58 s`, SLA drops to `78.71%`) adds $\approx +\Delta/2$ buffering latency without matching gains.

---

## 6. Root-Cause Analysis of H2 Falsification, Limitation `L13` & Production Recommendation

Both classical `MEXCLP` (`+62.5 s`) and RL `DoubleQ` (`+7.0 s`) underperformed pure Hungarian on dense urban grids—even ignoring energy—due to four verified mechanisms:

1. **L13 — On-Scene Service Self-Balancing (No Hospital Transport Sink):** Incidents complete at the call node rather than transporting patients to centralized hospitals, so idle vehicles naturally self-distribute along the city's empirical demand density $p(\mathrm{loc})$ without forming hospital-clustering sinks.
2. **Asymmetric Poisson Gambling on a Compact `4.8 km × 4.8 km` Grid:** Guessing wrong against spatial Poisson arrivals incurs larger turnaround penalties than the capped upside of moving 1 sector closer.
3. **Mid-Edge Transit Commitment & Coarse Centroid Drag:** Relocating units must finish active edges when preempted and get pulled off crash-prone arterials onto interior sector centroids.
4. **Self-Inflicted Congestion ($\rho_{\mathrm{fleet}}$):** Roving idle units occupy edges and elevate EWMA congestion along active corridors.

**Production Engineering Recommendation:** For dense urban cores without spatial sinks, **deploy pure dynamic-priced $(m+k)\times(m+k)$ Hungarian batching ($\Delta = 5\text{ s}$) with proactive idle repositioning disabled by default** (retaining the RL module as a pluggable experimental arm). Future RL work should target **value-augmented Hungarian cost matrices** ($\tilde c_{ij} = c_{ij} + \gamma(V(\mathrm{orig}_i) - V(\mathrm{dest}_j))$, zero deadhead) or **hospital-transport / regional sparse networks**.

---

## 7. Key Algorithmic & Architecture Fixes Completed During Development

- **Deferral-Cost $(m+k)\times(m+k)$ Hungarian Matching:** Eliminated burst starvation and forced incompatible role assignments via explicit deferral penalties and dual feasibility certificates.
- **Exact Optimal Bidirectional A\*:** Replaced premature $1.5\times$ stopping bound with exact `min_f >= best_cost or min_b >= best_cost` and single-side min-priority expansion.
- **Dynamic Entrance-Portal HPA\*:** Bounded abstract graph size (`< 25%` of $|V|$) with per-chunk dirty invalidation under closures, weather, and congestion drift.
- **6-State Hybrid FSM & Physics:** Added `SEEKING_CHARGER`, `RELOCATING`, CC-CV charging, tare propulsion energy, and Invariant I1 mid-edge grace-exit replanning.
- **~10× CPU Optimization & Parallelism:** Active-edge `CongestionManager`, dirty-edge `ETACache`, and 4-worker `ProcessPoolExecutor` delivering byte-identical SHA-256 digests.

---

## 8. Exact Reproduction Commands

```bash
# 1. Fetch offline NYC DOT Traffic Speeds + NYPD Collisions
python3 -m Aether.cli --mode fetch-traffic

# 2. Run complete 58-test verification suite
python3 -m unittest discover -s Aether/tests -v

# 3. Run Phase 1 Cost Model Experiments
python3 -m Aether.experiments.cost_model_experiments

# 4. Run Pre-Traffic RL v2 verification + sweep (k=20, 60 train eps, 4 workers)
python3 -m Aether.cli --mode verify --scenario burst_eval --seeds 20 --train-episodes 60 --workers 4 --sweep

# 5. Run Post-Traffic Real NYC verification (k=20, 60 train eps, 4 workers)
python3 -m Aether.cli --mode verify --scenario nyc_traffic_grid --seeds 20 --train-episodes 60 --workers 4

# 6. Print side-by-side k=20 comparison table
python3 -m Aether.cli --mode compare-runs

# 7. Launch Mission Control Live Multi-Agent Server
python3 -m Aether.cli --mode web --port 8080 --map manhattan_large
```
