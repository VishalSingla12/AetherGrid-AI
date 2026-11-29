"""Dispatchers (Greedy, Exact Hungarian + Dual Certificate) and Genetic VRPTW (Phase B)."""
from dataclasses import dataclass, field
import math
import time
from typing import Dict, List, Optional, Tuple
import numpy as np

from Aether.core.agents import Agent
from Aether.core.graph import DirectedGraph
from Aether.core.incidents import Incident
from Aether.ai.eta_cache import ETACache

M_FORBIDDEN: float = 1e9
U_DEFER_BASE_S: float = 3600.0


def hungarian_solve(cost_matrix: np.ndarray) -> Tuple[List[int], float, np.ndarray, np.ndarray]:
    """
    Exact O(n^3) solver for square n x n cost matrix.
    Returns (row_to_col, total_cost, u, v) satisfying:
      u[i] + v[j] <= cost_matrix[i, j]  for all i, j
      sum(u) + sum(v) == total_cost
    """
    cost_matrix = np.asarray(cost_matrix, dtype=np.float64)
    n = int(cost_matrix.shape[0])
    if n == 0:
        return [], 0.0, np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)
    u = np.zeros(n + 1, dtype=np.float64)
    v = np.zeros(n + 1, dtype=np.float64)
    p = np.zeros(n + 1, dtype=np.int64)
    way = np.zeros(n + 1, dtype=np.int64)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, np.inf, dtype=np.float64)
        used = np.zeros(n + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = p[j0]
            unvisited = ~used[1:]
            cur = cost_matrix[i0 - 1] - u[i0] - v[1:]
            better = unvisited & (cur < minv[1:])
            minv[1:][better] = cur[better]
            way[1:][better] = j0
            j1 = int(np.argmin(np.where(unvisited, minv[1:], np.inf))) + 1
            delta = float(minv[j1])
            u[p[used]] += delta
            v[used] -= delta
            minv[~used] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    row_to_col = [-1] * n
    for j in range(1, n + 1):
        row_to_col[p[j] - 1] = j - 1
    total_cost = float(sum(cost_matrix[i, row_to_col[i]] for i in range(n)))
    return row_to_col, total_cost, u[1:], v[1:]


def evaluate_batch_cost(
    pairs: List[Tuple[int, int]],
    real_costs: np.ndarray,
    defer_costs: np.ndarray,
) -> float:
    """Shared objective evaluator for exact Invariant I5 comparison."""
    matched_cols = {j for _, j in pairs}
    served = sum(float(real_costs[i, j]) for i, j in pairs)
    deferred = sum(float(defer_costs[j]) for j in range(len(defer_costs)) if j not in matched_cols)
    return served + deferred


def build_batch_cost_matrices(
    engine: "SimulationEngine",
    dispatchable: List[Agent],
    buffered: List[Incident],
    eta_cache: ETACache,
    mu: float = 2.0,
) -> Tuple[List[Agent], List[Incident], np.ndarray, np.ndarray, np.ndarray]:
    """
    Computes sorted agent/incident lists, raw ETA matrix (m x k),
    priority-weighted assignment costs real_costs (m x k), and deferral penalties defer_costs (k,).
    """
    agents = sorted(dispatchable, key=lambda a: a.id)
    incidents = sorted(buffered, key=lambda inc: inc.id)
    m = len(agents)
    k = len(incidents)

    eta_mat = np.full((m, k), np.inf, dtype=np.float64)
    real_costs = np.full((m, k), M_FORBIDDEN, dtype=np.float64)
    defer_costs = np.zeros(k, dtype=np.float64)

    if k == 0:
        return agents, incidents, eta_mat, real_costs, defer_costs

    t = float(engine.t)
    delta = float(engine.config.batch_window_s)
    weather_mult = float(engine.weather_mgr.multiplier)
    dests = [inc.node_id for inc in incidents]

    if m > 0:
        emerg_indices = [i for i, a in enumerate(agents) if a.is_emergency]
        civ_indices = [i for i, a in enumerate(agents) if not a.is_emergency]

        if emerg_indices:
            emerg_origs = [
                agents[i].active_edge[1] if agents[i].active_edge is not None else agents[i].current_node
                for i in emerg_indices
            ]
            emerg_etas = eta_cache.compute_matrix(
                engine.graph, emerg_origs, dests, weather_multiplier=weather_mult, is_siren=True,
                congestion_mgr=engine.congestion_mgr,
            )
            for local_idx, i in enumerate(emerg_indices):
                eta_mat[i, :] = emerg_etas[local_idx, :]

        if civ_indices:
            civ_origs = [
                agents[i].active_edge[1] if agents[i].active_edge is not None else agents[i].current_node
                for i in civ_indices
            ]
            civ_etas = eta_cache.compute_matrix(
                engine.graph, civ_origs, dests, weather_multiplier=weather_mult, is_siren=False,
                congestion_mgr=engine.congestion_mgr,
            )
            for local_idx, i in enumerate(civ_indices):
                eta_mat[i, :] = civ_etas[local_idx, :]

    for j, inc in enumerate(incidents):
        defer_costs[j] = inc.current_weight * (
            U_DEFER_BASE_S + mu * max(0.0, t + delta - inc.deadline_s)
        )
        for i, agent in enumerate(agents):
            eta = float(eta_mat[i, j])
            if not agent.can_serve(inc.category) or math.isinf(eta):
                real_costs[i, j] = M_FORBIDDEN
            else:
                real_costs[i, j] = inc.current_weight * (
                    eta + mu * max(0.0, t + eta - inc.deadline_s)
                )

    return agents, incidents, eta_mat, real_costs, defer_costs


def _greedy_index_pairs(
    agents: List[Agent],
    incidents: List[Incident],
    eta_mat: np.ndarray,
) -> List[Tuple[int, int]]:
    """
    Myopic nearest-unit assignment returning (agent_idx, incident_idx) pairs.
    Iterates incidents sorted by (-current_weight, deadline_s, id) and picks
    available eligible agent with minimum (eta_ij, agent.id).
    """
    inc_order = sorted(
        range(len(incidents)),
        key=lambda j: (-incidents[j].current_weight, incidents[j].deadline_s, incidents[j].id),
    )
    used_agents = set()
    pairs: List[Tuple[int, int]] = []
    for j in inc_order:
        inc = incidents[j]
        best_i: Optional[int] = None
        best_key = (float("inf"), 10**12)
        for i, agent in enumerate(agents):
            if i in used_agents or not agent.can_serve(inc.category):
                continue
            eta = float(eta_mat[i, j])
            if math.isinf(eta):
                continue
            key = (eta, agent.id)
            if key < best_key:
                best_key = key
                best_i = i
        if best_i is not None:
            used_agents.add(best_i)
            pairs.append((best_i, j))
    return pairs


class GreedyDispatcher:
    """Myopic priority-ordered nearest-unit dispatcher."""

    def __init__(self, eta_cache: Optional[ETACache] = None, mu: float = 2.0):
        self.eta_cache = eta_cache or ETACache()
        self.mu = float(mu)

    def __call__(
        self,
        engine: "SimulationEngine",
        dispatchable: List[Agent],
        buffered: List[Incident],
    ) -> List[Tuple[int, int]]:
        if not dispatchable or not buffered:
            return []
        agents, incidents, eta_mat, _, _ = build_batch_cost_matrices(
            engine, dispatchable, buffered, self.eta_cache, mu=self.mu
        )
        idx_pairs = _greedy_index_pairs(agents, incidents, eta_mat)
        return [(agents[i].id, incidents[j].id) for i, j in idx_pairs]


class HungarianDispatcher:
    """
    Optimal bipartite batch dispatcher using an (m+k) x (m+k) block cost matrix
    with explicit deferral penalties, dual feasibility verification, and Invariant I5 checks.
    """

    def __init__(
        self,
        eta_cache: Optional[ETACache] = None,
        mu: float = 2.0,
        assert_dual_certificate: bool = True,
        assert_dominates_greedy: bool = True,
    ):
        self.eta_cache = eta_cache or ETACache()
        self.mu = float(mu)
        self.assert_dual_certificate = bool(assert_dual_certificate)
        self.assert_dominates_greedy = bool(assert_dominates_greedy)

        # Telemetry
        self.windows_solved: int = 0
        self.dual_checks_passed: int = 0
        self.i5_checks_passed: int = 0
        self.last_solve_ms: float = 0.0

    def __call__(
        self,
        engine: "SimulationEngine",
        dispatchable: List[Agent],
        buffered: List[Incident],
    ) -> List[Tuple[int, int]]:
        if not dispatchable or not buffered:
            return []

        t0 = time.perf_counter()
        agents, incidents, eta_mat, real_costs, defer_costs = build_batch_cost_matrices(
            engine, dispatchable, buffered, self.eta_cache, mu=self.mu
        )
        m = len(agents)
        k = len(incidents)
        n = m + k

        mat = np.zeros((n, n), dtype=np.float64)
        mat[:m, :k] = real_costs
        mat[m:, :k] = defer_costs[None, :]

        row_to_col, total_cost, u, v = hungarian_solve(mat)
        self.windows_solved += 1

        if self.assert_dual_certificate:
            assert np.all(u[:, None] + v[None, :] <= mat + 1e-5), "Dual feasibility violated"
            assert abs(float(u.sum() + v.sum()) - total_cost) <= 1e-4, "Strong duality gap violated"
            self.dual_checks_passed += 1

        idx_pairs: List[Tuple[int, int]] = []
        for i in range(m):
            j = row_to_col[i]
            if j < k and real_costs[i, j] < M_FORBIDDEN * 0.5:
                idx_pairs.append((i, j))

        if self.assert_dominates_greedy:
            hungarian_obj = evaluate_batch_cost(idx_pairs, real_costs, defer_costs)
            greedy_pairs = _greedy_index_pairs(agents, incidents, eta_mat)
            greedy_obj = evaluate_batch_cost(greedy_pairs, real_costs, defer_costs)
            assert hungarian_obj <= greedy_obj + 1e-5, (
                f"Invariant I5 violated: hungarian_obj={hungarian_obj} > greedy_obj={greedy_obj}"
            )
            self.i5_checks_passed += 1

        self.last_solve_ms = (time.perf_counter() - t0) * 1000.0
        return [(agents[i].id, incidents[j].id) for i, j in idx_pairs]


@dataclass
class DeliveryStop:
    incident_id: int
    node_id: int
    earliest_s: float
    due_s: float
    service_s: float
    demand_kg: float


@dataclass
class VRPTWResult:
    routes: List[List[int]]             # per-vehicle sequence of incident_ids
    fitness: float
    total_travel_s: float
    total_tardiness_s: float
    total_overload_kg: float
    lower_bound_s: float                # sum of min inbound travel costs (honest LB)
    gap_to_lb: float
    best_history: List[float] = field(default_factory=list)


class GeneticVRPTW:
    """
    Giant-tour Genetic Algorithm with O(N_stops) capacity/time-window Split
    for multi-stop Vehicle Routing with Time Windows (VRPTW).
    """

    def __init__(
        self,
        graph: DirectedGraph,
        eta_cache: Optional[ETACache] = None,
        pop_size: int = 40,
        generations: int = 60,
        mutation_rate: float = 0.2,
        elite_count: int = 2,
        lambda_t: float = 2.0,
        lambda_c: float = 50.0,
        weather_multiplier: float = 1.0,
    ):
        self.graph = graph
        self.eta_cache = eta_cache or ETACache()
        self.pop_size = max(4, int(pop_size))
        self.generations = max(1, int(generations))
        self.mutation_rate = float(mutation_rate)
        self.elite_count = max(1, min(int(elite_count), self.pop_size))
        self.lambda_t = float(lambda_t)
        self.lambda_c = float(lambda_c)
        self.weather_multiplier = float(weather_multiplier)

    def _decode_and_eval(
        self,
        tour: List[int],
        stops: List[DeliveryStop],
        eta_mat: np.ndarray,
        num_vehicles: int,
        vehicle_capacity_kg: float,
        start_time_s: float,
    ) -> Tuple[List[List[int]], float, float, float, float]:
        """
        O(N_stops) linear Split decoding giant tour into <= num_vehicles routes.
        Matrix index 0 is depot_node; stop index j maps to matrix index j + 1.
        """
        if not tour or num_vehicles <= 0:
            return [], 0.0, 0.0, 0.0, 0.0

        routes: List[List[int]] = []
        curr_route: List[int] = []
        curr_mat_node = 0  # depot
        t_curr = float(start_time_s)
        load_kg = 0.0

        total_travel = 0.0
        total_tardiness = 0.0
        total_overload = 0.0

        for stop_idx in tour:
            stop = stops[stop_idx]
            target_mat_node = stop_idx + 1
            travel = float(eta_mat[curr_mat_node, target_mat_node])
            if math.isinf(travel):
                travel = 1e6

            est_arrival = t_curr + travel
            can_split = (
                len(curr_route) > 0
                and (len(routes) + 1) < num_vehicles
                and (
                    load_kg + stop.demand_kg > vehicle_capacity_kg
                    or est_arrival > stop.due_s
                )
            )
            if can_split:
                if load_kg > vehicle_capacity_kg:
                    total_overload += load_kg - vehicle_capacity_kg
                routes.append(curr_route)
                curr_route = []
                curr_mat_node = 0
                t_curr = float(start_time_s)
                load_kg = 0.0
                travel = float(eta_mat[0, target_mat_node])
                if math.isinf(travel):
                    travel = 1e6

            arrival = t_curr + travel
            start_service = max(arrival, stop.earliest_s)
            tardiness = max(0.0, arrival - stop.due_s)
            t_curr = start_service + stop.service_s
            load_kg += stop.demand_kg
            curr_mat_node = target_mat_node
            curr_route.append(stop.incident_id)

            total_travel += travel
            total_tardiness += tardiness

        if curr_route:
            if load_kg > vehicle_capacity_kg:
                total_overload += load_kg - vehicle_capacity_kg
            routes.append(curr_route)

        fitness = total_travel + self.lambda_t * total_tardiness + self.lambda_c * total_overload
        return routes, fitness, total_travel, total_tardiness, total_overload

    def _tournament_select(
        self,
        population: List[List[int]],
        fitnesses: List[float],
        rng_ga: np.random.Generator,
        k: int = 3,
    ) -> List[int]:
        idxs = rng_ga.integers(0, len(population), size=min(k, len(population)))
        best_i = int(min(idxs, key=lambda idx: (fitnesses[int(idx)], int(idx))))
        return list(population[best_i])

    def _order_crossover(
        self,
        p1: List[int],
        p2: List[int],
        rng_ga: np.random.Generator,
    ) -> List[int]:
        n = len(p1)
        if n <= 2:
            return list(p1)
        a, b = sorted(rng_ga.integers(0, n, size=2).tolist())
        if a == b:
            return list(p1)
        child = [-1] * n
        child[a : b + 1] = p1[a : b + 1]
        in_child = set(child[a : b + 1])
        fill_vals = [x for x in p2 if x not in in_child]
        pos = 0
        for i in range(n):
            if child[i] == -1:
                child[i] = fill_vals[pos]
                pos += 1
        return child

    def _mutate(self, tour: List[int], rng_ga: np.random.Generator) -> List[int]:
        n = len(tour)
        if n <= 1:
            return tour
        mutated = list(tour)
        op = int(rng_ga.integers(0, 3))
        i, j = sorted(rng_ga.integers(0, n, size=2).tolist())
        if i == j:
            return mutated
        if op == 0:
            # 2-opt segment reverse
            mutated[i : j + 1] = reversed(mutated[i : j + 1])
        elif op == 1:
            # Swap
            mutated[i], mutated[j] = mutated[j], mutated[i]
        else:
            # Relocate
            val = mutated.pop(j)
            mutated.insert(i, val)
        return mutated

    def solve(
        self,
        stops: List[DeliveryStop],
        depot_node: int,
        num_vehicles: int,
        vehicle_capacity_kg: float,
        rng_ga: np.random.Generator,
        start_time_s: float = 0.0,
    ) -> VRPTWResult:
        n_stops = len(stops)
        if n_stops == 0 or num_vehicles <= 0:
            return VRPTWResult(
                routes=[],
                fitness=0.0,
                total_travel_s=0.0,
                total_tardiness_s=0.0,
                total_overload_kg=0.0,
                lower_bound_s=0.0,
                gap_to_lb=0.0,
                best_history=[],
            )

        all_nodes = [depot_node] + [s.node_id for s in stops]
        eta_mat = self.eta_cache.compute_matrix(
            self.graph,
            all_nodes,
            all_nodes,
            weather_multiplier=self.weather_multiplier,
            is_siren=False,
        )

        # Honest lower bound: sum of minimum inbound travel costs to each stop
        lower_bound_s = 0.0
        for j in range(1, n_stops + 1):
            col = eta_mat[:, j]
            inbound = [float(col[i]) for i in range(n_stops + 1) if i != j and not math.isinf(col[i])]
            if inbound:
                lower_bound_s += min(inbound)

        # Initialize population deterministically via rng_ga
        base_tour = list(range(n_stops))
        population: List[List[int]] = [list(base_tour)]
        for _ in range(1, self.pop_size):
            perm = rng_ga.permutation(n_stops).tolist()
            population.append([int(x) for x in perm])

        best_history: List[float] = []
        best_eval = None
        best_tour = None

        for _gen in range(self.generations):
            evals = [
                self._decode_and_eval(
                    tour, stops, eta_mat, num_vehicles, vehicle_capacity_kg, start_time_s
                )
                for tour in population
            ]
            fitnesses = [e[1] for e in evals]
            ranked_indices = sorted(range(len(population)), key=lambda i: (fitnesses[i], i))

            gen_best_idx = ranked_indices[0]
            if best_eval is None or evals[gen_best_idx][1] < best_eval[1]:
                best_eval = evals[gen_best_idx]
                best_tour = list(population[gen_best_idx])

            best_history.append(float(best_eval[1]))

            # Next generation with elitism
            next_pop: List[List[int]] = [
                list(population[ranked_indices[e_idx]]) for e_idx in range(self.elite_count)
            ]
            while len(next_pop) < self.pop_size:
                p1 = self._tournament_select(population, fitnesses, rng_ga)
                p2 = self._tournament_select(population, fitnesses, rng_ga)
                child = self._order_crossover(p1, p2, rng_ga)
                if float(rng_ga.random()) < self.mutation_rate:
                    child = self._mutate(child, rng_ga)
                next_pop.append(child)
            population = next_pop

        assert best_eval is not None and best_tour is not None
        routes, fitness, travel_s, tardiness_s, overload_kg = best_eval
        gap_to_lb = (fitness - lower_bound_s) / max(1e-6, lower_bound_s) if lower_bound_s > 0.0 else 0.0

        return VRPTWResult(
            routes=routes,
            fitness=float(fitness),
            total_travel_s=float(travel_s),
            total_tardiness_s=float(tardiness_s),
            total_overload_kg=float(overload_kg),
            lower_bound_s=float(lower_bound_s),
            gap_to_lb=float(gap_to_lb),
            best_history=best_history,
        )
