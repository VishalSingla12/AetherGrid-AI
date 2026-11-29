"""Deterministic counter-based multi-stream PRNG (Invariant I4)."""
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from typing import Any
import numpy as np

STREAM_NAMES = ("arrivals", "service", "marks", "rl", "ga", "weather")


@dataclass
class DeterministicRNG:
    master_seed: int
    arrivals: np.random.Generator
    service: np.random.Generator
    marks: np.random.Generator
    rl: np.random.Generator
    ga: np.random.Generator
    weather: np.random.Generator

    @classmethod
    def from_seed(cls, master_seed: int) -> "DeterministicRNG":
        # Uses NumPy SeedSequence (NEVER Python built-in hash())
        ss = np.random.SeedSequence(int(master_seed))
        children = ss.spawn(len(STREAM_NAMES))
        gens = {name: np.random.default_rng(child) for name, child in zip(STREAM_NAMES, children)}
        return cls(master_seed=int(master_seed), **gens)


def canonical_json(payload: Any, float_precision: int = 6) -> str:
    """Recursively rounds floats for cross-platform stability, emits sorted-key compact JSON."""
    def _norm(obj: Any) -> Any:
        if isinstance(obj, (float, np.floating)):
            return round(float(obj), float_precision)
        if isinstance(obj, (int, np.integer)):
            return int(obj)
        if isinstance(obj, (bool, np.bool_)):
            return bool(obj)
        if isinstance(obj, Enum):
            return obj.value
        if isinstance(obj, dict):
            return {str(k): _norm(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
        if isinstance(obj, (list, tuple)):
            return [_norm(v) for v in obj]
        return obj

    return json.dumps(_norm(payload), sort_keys=True, separators=(",", ":"))


def canonical_sha256(payload: Any, float_precision: int = 6) -> str:
    return hashlib.sha256(canonical_json(payload, float_precision).encode("utf-8")).hexdigest()
