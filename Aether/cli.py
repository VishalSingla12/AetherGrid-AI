"""
AetherGrid-AI Command Line Interface (CLI)
Entry point for executing simulations, running heavy benchmarks, and verifying test suites.
"""

import argparse
import json
import os
import sys
import unittest

from Aether.data.nyc_traffic_fetcher import DEFAULT_OUTPUT_PATH, fetch_and_build_manhattan_profile
from Aether.simulation.demo_sim import DemoSimulation
from Aether.simulation.large_scale_demo import LargeScaleSimulation
from Aether.experiments.cost_model_experiments import run_all_experiments
from Aether.experiments.benchmarks import MultiScaleBenchmarkSuite
from Aether.verification.benchmark_runner import SCENARIOS, VerificationRunner
from Aether.verification.training import train_double_dqn_policy, train_double_q_policy
from Aether.web.server import start_mission_control_server


def main():
    parser = argparse.ArgumentParser(
        description="AetherGrid-AI: Autonomous Logistics & Emergency Dispatch Simulation"
    )
    parser.add_argument(
        "--mode",
        choices=["web", "serve", "demo", "experiments", "test", "benchmark", "verify", "train", "fetch-traffic", "compare-runs"],
        default="web",
        help="Execution mode (default: web [OpenStreetMap Mission Control])",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port for Mission Control web server (default: 8080)",
    )
    parser.add_argument(
        "--map",
        choices=["manhattan_large", "manhattan", "manhattan_midtown", "grid32", "grid50", "grid10"],
        default="manhattan_large",
        help="Map topology for simulation demo (default: manhattan_large [18,912 nodes])",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=0.15,
        help="Simulation step sleep delay in seconds (default: 0.15)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run simulation in headless non-visual mode",
    )
    parser.add_argument(
        "--benchmark-scale",
        choices=["heavy", "quick"],
        default="heavy",
        help="Benchmark intensity: 'heavy' evaluates multi-scale topologies and churn",
    )
    parser.add_argument(
        "--scenario",
        choices=["burst_eval", "reference_diurnal", "smoke", "nyc_traffic_grid", "nyc_manhattan_osm"],
        default="burst_eval",
        help="Phase D/E verification scenario preset (default: burst_eval)",
    )
    parser.add_argument(
        "--seeds",
        type=int,
        default=20,
        help="Number of paired held-out test seeds for --mode verify (default: 20)",
    )
    parser.add_argument(
        "--train-episodes",
        type=int,
        default=15,
        help="Number of disjoint training episodes for RL/MEXCLP calibration (default: 15)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="Number of parallel worker processes for --mode verify (default: min(4, cpu_count))",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Optional custom JSON output path for --mode verify",
    )
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="Run parameter sensitivity sweep (batch_window_s x mu) during --mode verify",
    )
    parser.add_argument(
        "--include-dqn",
        action="store_true",
        help="Include NumpyDoubleDQNPolicy in --mode verify or --mode train",
    )

    args = parser.parse_args()

    if args.mode in ("web", "serve"):
        start_mission_control_server(port=args.port, initial_map=args.map, block=True)

    elif args.mode == "demo":
        if args.map in ("manhattan_large", "manhattan", "manhattan_midtown", "grid32", "grid50"):
            print(f"[*] Launching Aether Large-Scale Computational Simulation on '{args.map}'...")
            sim = LargeScaleSimulation(map_type=args.map, headless=args.headless)
            sim.run(step_delay=args.speed)
        else:
            print("[*] Launching Aether 10x10 Grid Simulation Demo...")
            demo = DemoSimulation(rows=10, cols=10, headless=args.headless)
            demo.run(sleep_delay=args.speed)

    elif args.mode == "experiments":
        print("[*] Launching Phase 01 Empirical Experimentation Suite...")
        run_all_experiments()

    elif args.mode == "benchmark":
        print("[*] Executing Industrial Multi-Scale Performance Benchmark Suite...")
        suite = MultiScaleBenchmarkSuite()
        suite.run_full_suite(scale=args.benchmark_scale)

    elif args.mode == "test":
        print("[*] Executing Aether Unit and Invariant Test Suite...")
        loader = unittest.TestLoader()
        suite = loader.discover("Aether/tests")
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        sys.exit(0 if result.wasSuccessful() else 1)

    elif args.mode == "verify":
        train_seeds = list(range(1000, 1000 + max(1, args.train_episodes)))
        test_seeds = list(range(1, 1 + max(1, args.seeds)))
        out_path = args.output or f"Aether/experiments/results/phase_d_{args.scenario}.json"
        print(
            f"[*] Executing Phase D/E Statistical Verification (scenario={args.scenario}, "
            f"k={len(test_seeds)}, train={len(train_seeds)}, workers={args.workers})..."
        )
        runner = VerificationRunner(
            scenario_name=args.scenario,
            test_seeds=test_seeds,
            train_seeds=train_seeds,
            include_dqn=args.include_dqn,
            run_sweep=args.sweep,
            max_workers=args.workers,
        )
        rep = runner.run(output_path=out_path)
        print("\n=== ARM SUMMARIES ===")
        print(f"{'Arm':20s} | {'Mean Resp':>10s} | {'W-Mean':>10s} | {'SLA %':>7s} | {'Energy (MJ)':>11s} | {'Viol':>4s}")
        print("-" * 76)
        for arm, s in rep["arm_summaries"].items():
            print(f"{arm:20s} | {s['mean_response_s']:9.2f}s | {s['weighted_response_s']:9.2f}s | {s['sla_rate']*100:6.2f}% | {s['total_energy_j']/1e6:11.3f} | {s['invariant_violations']:4d}")

        print("\n=== CONFIRMATORY CONTRASTS & HOLM-BONFERRONI (m=2, alpha=0.05) ===")
        for hid in ("H1", "H2"):
            c = rep["confirmatory_contrasts"][hid]
            hb = rep["holm_bonferroni"][hid]
            print(
                f"{hid}: {c['contrast']} | d_bar={c['d_bar']:+.3f}s | 95%CI=[{c['ci95_t'][0]:+.3f}, {c['ci95_t'][1]:+.3f}] | "
                f"t_p_1s={c['t_p_one_sided_less']:.6f} | wilcox_p_1s={c['wilcoxon_p_one_sided_less']:.6f} | "
                f"d_z={c['d_z']:+.3f} | adj_p={hb['adjusted_p']:.6f} | rejected={hb['rejected']}"
            )
        print(f"  H2 Energy Overhead (DoubleQ vs Hungarian): {rep['energy_overhead_pct_doubleq_vs_hungarian']:+.2f}% (gate <= +25.00%)")

        print("\n=== EXPLORATORY CONTRASTS ===")
        for ec in rep["exploratory_contrasts"]:
            print(
                f"  {ec['contrast']} ({ec['metric']}): d_bar={ec['d_bar']:+.4f} | t_p_2s={ec['t_p_two_sided']:.5f} | wilcox_p_2s={ec['wilcoxon_p_two_sided']:.5f}"
            )

        if rep.get("parameter_sweep"):
            print("\n=== PARAMETER SENSITIVITY SWEEP (Delta x mu) ===")
            print(f"{'Delta (s)':>10s} | {'mu':>6s} | {'Mean Resp (s)':>13s} | {'W-Mean (s)':>11s} | {'SLA %':>7s} | {'Energy (MJ)':>11s}")
            print("-" * 72)
            for row in rep["parameter_sweep"]:
                print(
                    f"{row['batch_window_s']:10.1f} | {row['mu']:6.1f} | {row['mean_response_s']:13.2f} | "
                    f"{row['weighted_response_s']:11.2f} | {row['sla_rate']*100:6.2f}% | {row['total_energy_mj']:11.3f}"
                )

        print(f"\n=== H3 DISRUPTION SUITE: {rep['verdicts']['H3']} ===")
        for sc in rep["h3_disruption_suite"]["scenarios"]:
            print(
                f"  {sc['scenario']:28s} | lag={sc['reroute_lag_ticks']} | replans={sc['replans']:2d} | "
                f"viol={sc['invariant_violations']} | unserved={sc['incidents_unserved']} | sha_match={sc['replay_sha256_match']}"
            )

        da = rep["determinism_audit"]
        print(f"\n=== DETERMINISM AUDIT: passed={da['passed']} (sha={da['headless_sha_1'][:16]}) ===")
        print(f"=== FINAL VERDICTS: H1={rep['verdicts']['H1']} | H2={rep['verdicts']['H2']} (beats_mexclp={rep['verdicts']['H2_beats_mexclp']}) | H3={rep['verdicts']['H3']} ===")
        print(f"[+] Saved structured report to: {out_path}")

    elif args.mode == "fetch-traffic":
        print("[*] Fetching 7-day NYC DOT Traffic Speeds (i4gi-tjb9) + 28-day NYPD Collisions (h9gi-nx95)...")
        prof = fetch_and_build_manhattan_profile(DEFAULT_OUTPUT_PATH)
        print(
            f"[+] Traffic profile saved to {DEFAULT_OUTPUT_PATH}\n"
            f"    source={prof['source']} | speed_obs={prof['speed_rows_used']} | "
            f"crash_obs={prof['crash_rows_used']} | templates={len(prof['severe_collision_templates'])}\n"
            f"    speed_window={prof['speed_window']} | crash_window={prof['crash_window']}"
        )

    elif args.mode == "compare-runs":
        candidates = [
            ("Pre-Traffic v1 (Archive)", "Aether/experiments/results/phase_d_burst_eval_v1_archive.json"),
            ("Pre-Traffic v2 (RL v2)", "Aether/experiments/results/phase_d_burst_eval.json"),
            ("Post-Traffic (Real NYC)", "Aether/experiments/results/phase_d_nyc_traffic_grid.json"),
        ]
        loaded = []
        for label, path in candidates:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    loaded.append((label, json.load(f)))
        if not loaded:
            print("[!] No Phase D verification reports found in Aether/experiments/results/. Run --mode verify first.")
            return
        print("\n=== SIDE-BY-SIDE VERIFICATION COMPARISON ===")
        print(
            f"{'Run':25s} | {'Traffic Source':28s} | {'H1 (d_bar)':>20s} | {'H2 (d_bar)':>20s} | "
            f"{'H2 E-Ovh':>8s} | {'Beats MEX':>9s} | {'H3':>9s}"
        )
        print("-" * 132)
        for label, rep in loaded:
            v = rep["verdicts"]
            c1 = rep["confirmatory_contrasts"]["H1"]
            c2 = rep["confirmatory_contrasts"]["H2"]
            e_ovh = rep.get("energy_overhead_pct_doubleq_vs_hungarian", 0.0)
            tsrc = rep.get("traffic_source", "none")[:28]
            h1_str = f"{v['H1']} ({c1['d_bar']:+.1f}s)"
            h2_str = f"{v['H2']} ({c2['d_bar']:+.1f}s)"
            print(
                f"{label:25s} | {tsrc:28s} | {h1_str:>20s} | {h2_str:>20s} | "
                f"{e_ovh:+7.2f}% | {str(v.get('H2_beats_mexclp', False)):>9s} | {v['H3']:>9s}"
            )

    elif args.mode == "train":
        spec = SCENARIOS[args.scenario]
        train_seeds = list(range(1000, 1000 + max(1, args.train_episodes)))
        print(f"[*] Training RL policies on scenario={args.scenario} ({len(train_seeds)} episodes)...")
        _, dq_tel = train_double_q_policy(
            spec["graph_factory"],
            spec["fleet_factory"],
            train_seeds,
            spec["horizon_s"],
            spec["lambda_0_per_hour"],
            spec["start_hour_of_day"],
            batch_window_s=spec["batch_window_s"],
        )
        out = {"scenario": args.scenario, "double_q": dq_tel, "double_dqn": None}
        if args.include_dqn:
            _, dqn_tel = train_double_dqn_policy(
                spec["graph_factory"],
                spec["fleet_factory"],
                train_seeds,
                spec["horizon_s"],
                spec["lambda_0_per_hour"],
                spec["start_hour_of_day"],
                batch_window_s=spec["batch_window_s"],
            )
            out["double_dqn"] = dqn_tel
        os.makedirs("Aether/experiments/results", exist_ok=True)
        with open("Aether/experiments/results/rl_training.json", "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2)
        print("[+] Training telemetry saved to: Aether/experiments/results/rl_training.json")
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
