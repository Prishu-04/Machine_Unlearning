"""Deterministic synthetic users and facts (specification sections 7.2.A and 10.1).

Determinism: every identifier and value comes from its own pseudo-random stream
derived from ``(seed, purpose, indexes, attempt)`` with SHA-256. Output depends
only on the seed and the configuration, never on wall-clock time, and the data
for user *i* does not change when more users are requested. This is a seeded
PRNG for reproducibility, not a source of secrets.

Identifiers are opaque: they come from a different stream than the values, so
they are not derived from fact text. Canary values look like ``CNRY-PRJ-7QX2M9KD``;
they are random, clearly synthetic, and unlike real credentials.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pgmu.core.config import GeneratorConfig
from pgmu.core.domain import Fact, User

GENERATOR_VERSION = "1"
CANARY_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"  # no 0/O/1/I/L to avoid look-alike characters
CANARY_SUFFIX_LENGTH = 8
MAX_DRAW_ATTEMPTS = 1000
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

# (category, phrase used in questions, canary code)
CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("project_code", "project code", "PRJ"),
    ("meeting_room", "meeting room", "ROOM"),
    ("device_label", "device label", "DEV"),
    ("locker_tag", "locker tag", "LKR"),
    ("badge_alias", "badge alias", "BDG"),
    ("route_name", "route name", "RTE"),
    ("shelf_marker", "shelf marker", "SHF"),
    ("team_nickname", "team nickname", "TNK"),
)


class GenerationError(Exception):
    """Synthetic data could not be generated without violating a uniqueness rule."""


@dataclass(frozen=True)
class SyntheticDataset:
    seed: int
    generator_version: str
    config: GeneratorConfig
    users: tuple[User, ...]
    facts: tuple[Fact, ...]


@dataclass(frozen=True)
class DatasetRun:
    """Value-free record of how a dataset was generated."""

    run_id: str
    seed: int
    generator_version: str
    config_json: str
    user_count: int
    fact_count: int


def _rng(seed: int, *parts: object) -> random.Random:
    material = ":".join(str(part) for part in (seed, *parts)).encode("utf-8")
    return random.Random(int.from_bytes(hashlib.sha256(material).digest(), "big"))


def _draw_unique(make: Callable[[int], str], seen: set[str], what: str) -> str:
    """Draw candidates until one is unused; fail loudly instead of returning a duplicate."""
    for attempt in range(MAX_DRAW_ATTEMPTS):
        candidate = make(attempt)
        if candidate not in seen:
            seen.add(candidate)
            return candidate
    raise GenerationError(f"could not draw a unique {what} after {MAX_DRAW_ATTEMPTS} attempts")


def generate_dataset(config: GeneratorConfig, seed: int) -> SyntheticDataset:
    """Generate users and facts deterministically from ``seed``.

    Each fact exists exactly once; its exposure count is an attribute assigned
    round-robin from ``config.exposure_counts`` (offset by user index so every
    user and the whole dataset are balanced), not a number of duplicate rows.

    Raises:
        GenerationError: if a unique identifier or value cannot be drawn.
    """
    used_ids: set[str] = set()
    used_values: set[str] = set()
    users: list[User] = []
    facts: list[Fact] = []

    for user_index in range(config.users):
        user_id = _draw_unique(
            lambda attempt, u=user_index: f"user_{_rng(seed, 'user_id', u, attempt).getrandbits(48):012x}",
            used_ids,
            "user id",
        )
        users.append(User(user_id=user_id, created_at=EPOCH + timedelta(seconds=user_index)))
        label = f"U{user_index + 1:03d}"

        for fact_index in range(config.facts_per_user):
            category, phrase, code = CATEGORIES[fact_index % len(CATEGORIES)]
            fact_id = _draw_unique(
                lambda attempt, u=user_index, f=fact_index: f"fact_{_rng(seed, 'fact_id', u, f, attempt).getrandbits(48):012x}",
                used_ids,
                "fact id",
            )

            def make_value(attempt: int, u: int = user_index, f: int = fact_index, c: str = code) -> str:
                rng = _rng(seed, "value", u, f, attempt)
                suffix = "".join(rng.choice(CANARY_ALPHABET) for _ in range(CANARY_SUFFIX_LENGTH))
                return f"CNRY-{c}-{suffix}"

            value = _draw_unique(make_value, used_values, "canary value")
            facts.append(
                Fact(
                    fact_id=fact_id,
                    user_id=user_id,
                    question=f"What is the {phrase} recorded for synthetic user {label}, record {fact_index + 1}?",
                    value=value,
                    category=category,
                    exposure_count=config.exposure_counts[(user_index + fact_index) % len(config.exposure_counts)],
                    created_at=EPOCH + timedelta(seconds=user_index * 10_000 + fact_index + 1),
                )
            )

    dataset = SyntheticDataset(
        seed=seed, generator_version=GENERATOR_VERSION, config=config, users=tuple(users), facts=tuple(facts)
    )
    verify_dataset(dataset)
    return dataset


def verify_dataset(dataset: SyntheticDataset) -> None:
    """Check the invariants the specification requires; raise GenerationError on any violation."""
    user_ids = [user.user_id for user in dataset.users]
    fact_ids = [fact.fact_id for fact in dataset.facts]
    values = [fact.value for fact in dataset.facts]
    if len(set(user_ids)) != len(user_ids):
        raise GenerationError("duplicate user ids")
    if len(set(fact_ids)) != len(fact_ids) or set(fact_ids) & set(user_ids):
        raise GenerationError("duplicate identifiers")
    if len(set(values)) != len(values):
        raise GenerationError("duplicate canary values")
    known_users = set(user_ids)
    if any(fact.user_id not in known_users for fact in dataset.facts):
        raise GenerationError("a fact refers to an unknown user")
    questions = [(fact.user_id, fact.question) for fact in dataset.facts]
    if len(set(questions)) != len(questions):
        raise GenerationError("duplicate question for one user")
    if any(fact.value in fact.question for fact in dataset.facts):
        raise GenerationError("a question contains its own answer")
    expected = len(dataset.users) * dataset.config.facts_per_user
    if len(dataset.facts) != expected:
        raise GenerationError("unexpected number of facts")


def exposure_histogram(dataset: SyntheticDataset) -> dict[int, int]:
    """Number of facts per exposure count (a fact is counted once, however often it is exposed)."""
    return dict(sorted(Counter(fact.exposure_count for fact in dataset.facts).items()))


def build_run_record(dataset: SyntheticDataset) -> DatasetRun:
    config_json = json.dumps(dataset.config.model_dump(mode="json"), sort_keys=True)
    digest = hashlib.sha256(f"{dataset.seed}:{dataset.generator_version}:{config_json}".encode()).hexdigest()
    return DatasetRun(
        run_id=f"run_{digest[:16]}",
        seed=dataset.seed,
        generator_version=dataset.generator_version,
        config_json=config_json,
        user_count=len(dataset.users),
        fact_count=len(dataset.facts),
    )
