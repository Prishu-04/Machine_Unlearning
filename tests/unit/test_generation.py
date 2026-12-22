from __future__ import annotations

import dataclasses

import pytest
from pydantic import ValidationError

from pgmu.core.config import GeneratorConfig
from pgmu.generation import synthetic
from pgmu.generation.synthetic import (
    GenerationError,
    SyntheticDataset,
    build_run_record,
    exposure_histogram,
    generate_dataset,
    verify_dataset,
)


def test_same_seed_gives_identical_output(small_config: GeneratorConfig) -> None:
    first = generate_dataset(small_config, seed=99)
    second = generate_dataset(small_config, seed=99)
    assert first == second
    assert build_run_record(first) == build_run_record(second)


def test_different_seed_changes_every_identifier_and_value(small_config: GeneratorConfig) -> None:
    one = generate_dataset(small_config, seed=1)
    two = generate_dataset(small_config, seed=2)
    assert one != two
    assert {u.user_id for u in one.users}.isdisjoint({u.user_id for u in two.users})
    assert {f.fact_id for f in one.facts}.isdisjoint({f.fact_id for f in two.facts})
    assert {f.value for f in one.facts}.isdisjoint({f.value for f in two.facts})
    assert build_run_record(one).run_id != build_run_record(two).run_id


def test_multiple_users_and_facts_are_generated(dataset: SyntheticDataset) -> None:
    assert len(dataset.users) == 3
    assert len(dataset.facts) == 18
    for user in dataset.users:
        assert sum(1 for f in dataset.facts if f.user_id == user.user_id) == 6


def test_no_collisions_in_a_large_dataset() -> None:
    big = generate_dataset(GeneratorConfig(users=50, facts_per_user=40), seed=2026)
    assert len(big.facts) == 2000
    assert len({f.value for f in big.facts}) == 2000
    assert len({f.fact_id for f in big.facts} | {u.user_id for u in big.users}) == 2050
    verify_dataset(big)


def test_exposure_counts_do_not_duplicate_fact_identities(dataset: SyntheticDataset) -> None:
    assert len(dataset.facts) == len({f.fact_id for f in dataset.facts}) == 18  # one row per fact
    assert exposure_histogram(dataset) == {1: 6, 3: 6, 5: 6}
    for user in dataset.users:  # every user sees every configured exposure count
        counts = sorted(f.exposure_count for f in dataset.facts if f.user_id == user.user_id)
        assert counts == [1, 1, 3, 3, 5, 5]


def test_exposure_counts_follow_the_configuration() -> None:
    only_three = generate_dataset(GeneratorConfig(users=2, facts_per_user=4, exposure_counts=(3,)), seed=5)
    assert exposure_histogram(only_three) == {3: 8}
    assert len(only_three.facts) == 8


def test_identifiers_are_opaque_and_independent_of_fact_text(
    small_config: GeneratorConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = generate_dataset(small_config, seed=7)
    monkeypatch.setattr(synthetic, "CANARY_SUFFIX_LENGTH", 10)
    changed_values = generate_dataset(small_config, seed=7)
    # Changing how values are generated leaves every identifier untouched: ids are not derived from values.
    assert [f.fact_id for f in baseline.facts] == [f.fact_id for f in changed_values.facts]
    assert [u.user_id for u in baseline.users] == [u.user_id for u in changed_values.users]
    assert [f.value for f in baseline.facts] != [f.value for f in changed_values.facts]
    for fact in baseline.facts:
        assert fact.fact_id.startswith("fact_") and fact.value not in fact.fact_id
        assert fact.value.split("-")[-1] not in fact.fact_id


def test_values_look_synthetic_and_questions_do_not_leak_answers(dataset: SyntheticDataset) -> None:
    for fact in dataset.facts:
        assert fact.value.startswith("CNRY-")
        assert fact.value not in fact.question
    questions = [(f.user_id, f.question) for f in dataset.facts]
    assert len(set(questions)) == len(questions)


def test_a_users_data_does_not_change_when_more_users_are_requested() -> None:
    three = generate_dataset(GeneratorConfig(users=3, facts_per_user=4), seed=11)
    five = generate_dataset(GeneratorConfig(users=5, facts_per_user=4), seed=11)
    assert five.users[:3] == three.users
    assert five.facts[:12] == three.facts


def test_timestamps_are_deterministic_and_timezone_aware(dataset: SyntheticDataset) -> None:
    assert all(u.created_at.tzinfo is not None for u in dataset.users)
    assert all(f.created_at.tzinfo is not None for f in dataset.facts)
    assert [f.created_at for f in dataset.facts] == [f.created_at for f in generate_dataset(dataset.config, dataset.seed).facts]


def test_value_collisions_are_retried_until_unique(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(synthetic, "CANARY_SUFFIX_LENGTH", 2)  # only 900 possible suffixes, so draws will collide
    crowded = generate_dataset(GeneratorConfig(users=4, facts_per_user=50), seed=3)
    assert len({f.value for f in crowded.facts}) == 200


def test_exhausting_the_value_space_fails_loudly_instead_of_duplicating(monkeypatch: pytest.MonkeyPatch) -> None:
    # One-character suffixes give 30 values per category code; there are 8 codes, so only 240 distinct
    # values exist. Asking for 300 facts makes a duplicate unavoidable.
    monkeypatch.setattr(synthetic, "CANARY_SUFFIX_LENGTH", 1)
    assert len(synthetic.CATEGORIES) * len(synthetic.CANARY_ALPHABET) == 240
    with pytest.raises(GenerationError, match="unique canary value"):
        generate_dataset(GeneratorConfig(users=1, facts_per_user=300), seed=3)


def test_verify_dataset_detects_corruption(dataset: SyntheticDataset) -> None:
    duplicate_value = dataset.facts[1].model_copy(update={"value": dataset.facts[0].value})
    with pytest.raises(GenerationError, match="duplicate canary"):
        verify_dataset(dataclasses.replace(dataset, facts=(dataset.facts[0], duplicate_value, *dataset.facts[2:])))
    duplicate_id = dataset.facts[1].model_copy(update={"fact_id": dataset.facts[0].fact_id})
    with pytest.raises(GenerationError, match="duplicate identifiers"):
        verify_dataset(dataclasses.replace(dataset, facts=(dataset.facts[0], duplicate_id, *dataset.facts[2:])))
    orphan = dataset.facts[0].model_copy(update={"user_id": "user_unknown01"})
    with pytest.raises(GenerationError, match="unknown user"):
        verify_dataset(dataclasses.replace(dataset, facts=(orphan, *dataset.facts[1:])))
    with pytest.raises(GenerationError, match="number of facts"):
        verify_dataset(dataclasses.replace(dataset, facts=dataset.facts[:-1]))
    leaky = dataset.facts[0].model_copy(update={"question": f"What is {dataset.facts[0].value}?"})
    with pytest.raises(GenerationError, match="own answer"):
        verify_dataset(dataclasses.replace(dataset, facts=(leaky, *dataset.facts[1:])))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"users": 0}, {"users": 1001}, {"facts_per_user": 0}, {"facts_per_user": 501},
        {"exposure_counts": ()}, {"exposure_counts": (0,)}, {"exposure_counts": (101,)},
        {"users": 1000, "facts_per_user": 200},  # 200000 > 100000
        {"surprise": 1},
    ],
)
def test_invalid_generator_config_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GeneratorConfig(**kwargs)  # type: ignore[arg-type]


def test_run_record_is_value_free_and_stable(dataset: SyntheticDataset) -> None:
    run = build_run_record(dataset)
    assert run.run_id.startswith("run_") and run.user_count == 3 and run.fact_count == 18
    for fact in dataset.facts:
        assert fact.value not in run.config_json
