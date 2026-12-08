"""Generate offline-only scenario families with a fixed group allocation."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random

from .data import PARTITIONS, write_json
from .simulate import DEFAULT_SEED, WindowSpec, write_fixture


SCHEMA = "floodwatch_offline_fixture_v1"
DEVELOPMENT = ("gradual", "abrupt", "paused", "benign_surge")
HOLDOUT = ("alternating", "repeated", "benign_campaign")
FAMILIES = {
    "train": DEVELOPMENT * 3,
    "validation": DEVELOPMENT * 2,
    "test": DEVELOPMENT + HOLDOUT * 2,
}


def fixture_manifest(seed):
    runs = []
    for split in PARTITIONS:
        for family in FAMILIES[split]:
            index = len(runs) + 1
            runs.append({
                "run_id": f"offline-{index:02d}", "group": f"group-{index:02d}",
                "split": split, "family": family,
            })
    return {
        "schema": SCHEMA, "provenance": "synthetic_test", "seed": seed,
        "holdout_families": list(HOLDOUT), "runs": runs,
    }


def window(random, kind, episode=None, *, phase=0, precursor=False):
    """The three classes share count and IP distributions in some windows."""
    if random.random() < 0.37:
        count = random.randint(14, 38)
        ip_pool = random.choice((3, 5, 9, 15))
    else:
        low, high = {
            "background": (0, 27), "legitimate_surge": (16, 54),
            "attack": (17 + phase, 46 + phase),
        }[kind]
        count = random.randint(low, high)
        ip_pool = random.choice((2, 4, 8, 12, 24))
    path_bias, latency = {
        "background": (0.18, 1.0), "legitimate_surge": (0.44, 1.25), "attack": (0.56, 1.40),
    }[kind]
    if precursor:
        path_bias += 0.45
        latency += 0.8
    return WindowSpec(kind, count, episode, ip_pool,
                      min(1.0, max(0.0, path_bias + random.uniform(-0.19, 0.19))),
                      latency * random.uniform(0.75, 1.25))


def scenario(family, random, index):
    length = random.randint(53, 60)
    onset = random.randint(17, 22)
    surge = random.randint(9, 13)
    # Early and late lawful bursts, with an explicit observed idle slot.
    surges = set(range(surge, surge + random.randint(2, 4)))
    end_surge = random.randint(32, 37)
    surges.update(range(end_surge, end_surge + random.randint(2, 5)))
    if family in {"benign_campaign", "benign_surge"}:
        surges.update(range(onset - 3, onset + random.randint(6, 12)))
    attacks = {}
    precursors = set()
    if family not in {"benign_campaign", "benign_surge"}:
        duration = random.randint(4, 18)
        if family in {"paused", "alternating"}:
            duration = random.randint(11, 19)
        for offset in range(duration):
            if family == "paused" and 3 <= offset < 7:
                continue
            if family == "alternating" and offset % 4 == 2:
                continue
            phase = min(9, offset * 2) if family == "gradual" else random.randint(-5, 5)
            attacks[onset + offset] = (1, phase)
        if family in {"gradual", "paused", "alternating"}:
            precursors.update(range(onset - random.randint(2, 5), onset))
        if family == "repeated":
            second = length - random.randint(3, 5)
            for slot in range(second, min(length, second + random.randint(2, 5))):
                attacks[slot] = (2, random.randint(-4, 8))
            if index % 2:
                precursors.update(range(second - 4, second))
    elif family == "benign_campaign":
        # A lawful precursor lookalike occurs in the held-out background family.
        precursors.update(range(onset - 4, onset))
    slots = []
    for slot in range(length):
        if slot in attacks:
            episode, phase = attacks[slot]
            slots.append(window(random, "attack", episode, phase=phase))
        elif slot == 4:
            slots.append(WindowSpec("background", 0, ip_pool=1))
        else:
            kind = "legitimate_surge" if slot in surges else "background"
            slots.append(window(random, kind, precursor=slot in precursors))
    label_gaps = {length - 4} if index % 3 == 0 else set()
    reader_gaps = {onset - 8} if index % 5 == 0 else set()
    return slots, label_gaps, reader_gaps


def simulate(output: Path, seed=DEFAULT_SEED):
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError(f"Файлы уже есть в {output}. Выбери новый каталог для синтетической проверки.")
    manifest = fixture_manifest(seed)
    allocation = [{k: entry[k] for k in ("run_id", "group", "split")} for entry in manifest["runs"]]
    # Allocation does not depend on observed rows, features, scores or outcomes.
    write_json(output / "manifest.json", manifest)
    write_json(output / "split.json", {"runs": allocation})
    random = Random(seed)
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index, entry in enumerate(manifest["runs"]):
        run_random = Random(random.getrandbits(64))
        slots, labels, reads = scenario(entry["family"], run_random, index)
        run_id = entry["run_id"]
        write_fixture(output / "runs" / run_id, run_id, start + timedelta(days=index), run_random,
                      scenario=slots, family=entry["family"], label_gaps=labels, reader_gaps=reads)
    return {
        "status": "generated", "provenance": manifest["provenance"], "schema": SCHEMA,
        "seed": seed, "runs": len(allocation), "holdout_families": list(HOLDOUT),
    }
