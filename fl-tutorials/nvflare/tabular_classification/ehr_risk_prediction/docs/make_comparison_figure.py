# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Compare the two models and the three ways of training them; draw the README's figure.

For each seed and each way of cutting the cohort into two sites (the columns of the dataset's
``sites.csv``: like-for-like halves, regions, a large and a small site, different diagnosis rates,
age bands), train the shipped model:

    local      each site alone, on its own training split
    federated  both sites, weights averaged after every round
    pooled     one model on the two training splits put together (what federation stands in for)

and score every model on the two sites' held-out splits put together. The other ``MODEL`` value is
trained the same three ways on the like-for-like halves. The splits are the app's own
(``split_frame``: a pure function of ``person_id`` and the seed), so all three arms hold out the same
persons and the pooled arm never trains on one of them.

This is not the simulator. It trains with the app's modules (``feature_engineering``, ``models`` and
the trainer's ``local_train``, with ``config.json``'s hyperparameters) and averages the sites'
weights by their step counts, as the FedAvg recipe does. A simulator run with the shipped seed is
the check that the two agree: ``make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction``.
A site standardises with its own training statistics, so a local model is scored on the other
site's persons as that site would feed them to it.

Run from the tutorial directory (needs the dataset: ``make -C fl-tutorials download-synthea-data``):

    make comparison-figure          # writes docs/model_comparison.png and prints the tables
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score, roc_curve
from torch.utils.data import DataLoader, TensorDataset

TUTORIAL_DIR = Path(__file__).resolve().parents[1]
FL_TUTORIALS_DIR = TUTORIAL_DIR.parents[2]
sys.path.insert(0, str(TUTORIAL_DIR / "app_files"))

import feature_engineering as fe  # noqa: E402
import trainer  # noqa: E402
from models import MODELS, get_model  # noqa: E402

REGIMES = ("local", "federated", "pooled")
# sites.csv column -> how the figure and the table name the two sites it makes
SPLITS = {
    "person_id_modulo": "Like-for-like halves",
    "region": "Larger / smaller counties",
    "size": "Large / small site",
    "outcome": "More / fewer diagnosed",
    "age": "Younger / older",
}
REFERENCE_SPLIT = "person_id_modulo"  # the split the two models are compared on
CONTRAST_SPLIT = "age"  # the split whose ROC curves the figure draws
FPR_GRID = np.linspace(0.0, 1.0, 201)

# Categorical slots in fixed order, one per entity drawn anywhere in the figure.
COLORS = {"logistic": "#257de0", "mlp": "#f47230", "local": "#00b894", "federated": "#f2a600", "pooled": "#ee7fac"}
LINESTYLES = {"logistic": "-", "mlp": "-", "local": "--", "federated": "-", "pooled": ":"}
NAMES = {"logistic": "Logistic regression", "mlp": "MLP"}
TEXT, TEXT_SECONDARY, GRID = "#191919", "#666666", "#e6e6e6"


class _NoWriter:
    """Stands in for the trainer's metrics writer: this script streams nothing."""

    def add_scalar(self, *args: object, **kwargs: object) -> None:
        pass


def _loader(config: dict, frame: pd.DataFrame, stats: dict, shuffle: bool) -> DataLoader:
    features, labels = fe.select_features(frame, config["FEATURES"], config["LABEL_COLUMN"])
    x, y = fe.to_tensors(fe.apply_preprocessor(features, stats), labels)
    return DataLoader(TensorDataset(x, y), batch_size=config["BATCH_SIZE"], shuffle=shuffle)


def _train_set(config: dict, train: pd.DataFrame, val: pd.DataFrame) -> dict:
    """Loaders and loss for one training population, standardised on its own training rows."""
    features, labels = fe.select_features(train, config["FEATURES"], config["LABEL_COLUMN"])
    stats = fe.fit_preprocessor(features)
    return {
        "stats": stats,
        "loaders": {"train": _loader(config, train, stats, True), "val": _loader(config, val, stats, False)},
        "criterion": torch.nn.BCEWithLogitsLoss(pos_weight=fe.positive_class_weight(labels)),
    }


def _fit(config: dict, model_name: str, populations: list[dict]) -> torch.nn.Module:
    """FedAvg over ``populations`` (one population: plain training with the same round schedule)."""
    device = torch.device("cpu")
    torch.manual_seed(config["SEED"])
    global_model = get_model(len(config["FEATURES"]), model_name)
    members = []
    for _ in populations:
        model = copy.deepcopy(global_model)
        members.append((model, torch.optim.Adam(model.parameters(), lr=config["LR_START"])))
    for global_round in range(config["GLOBAL_ROUNDS"]):
        states, steps = [], []
        for (model, optimizer), population in zip(members, populations, strict=True):
            model.load_state_dict(global_model.state_dict())
            steps.append(
                trainer.local_train(
                    model,
                    population["loaders"],
                    optimizer,
                    config["LR_START"],
                    config["LR_END"],
                    population["criterion"],
                    torch.nn.BCEWithLogitsLoss(),
                    device,
                    epochs=config["LOCAL_ROUNDS"],
                    writer=_NoWriter(),
                    global_round=global_round,
                )
            )
            states.append(copy.deepcopy(model.state_dict()))
        total = float(sum(steps))
        global_model.load_state_dict(
            {key: sum(state[key] * (n / total) for state, n in zip(states, steps, strict=True)) for key in states[0]}
        )
    return global_model


def _predict(model: torch.nn.Module, loader: DataLoader) -> tuple[np.ndarray, np.ndarray]:
    model.eval()
    labels, probabilities = [], []
    with torch.no_grad():
        for x, y in loader:
            labels.append(y.numpy().ravel())
            probabilities.append(torch.sigmoid(model(x)).numpy().ravel())
    return np.concatenate(labels), np.concatenate(probabilities)


def _score(model: torch.nn.Module, config: dict, tests: list[pd.DataFrame], stats: list[dict]) -> dict:
    """AUROC and ROC of one model over the two sites' held-out persons put together."""
    per_site = [_predict(model, _loader(config, test, s, False)) for test, s in zip(tests, stats, strict=True)]
    labels = np.concatenate([y for y, _ in per_site])
    probabilities = np.concatenate([p for _, p in per_site])
    fpr, tpr, _ = roc_curve(labels, probabilities)
    return {"auroc": roc_auc_score(labels, probabilities), "tpr": np.interp(FPR_GRID, fpr, tpr)}


def run_once(config: dict, frame: pd.DataFrame, site_index: np.ndarray, model_name: str) -> dict[str, dict]:
    """One seed, one model, one site cut: the three arms, scored on the same held-out persons."""
    parts = [
        fe.split_frame(frame[site_index == site], config["VAL_SPLIT"], config["TEST_SPLIT"], config["SEED"])
        for site in (0, 1)
    ]
    tests = [test for _, _, test in parts]
    sites = [_train_set(config, train, val) for train, val, _ in parts]
    site_stats = [site["stats"] for site in sites]

    federated = _score(_fit(config, model_name, sites), config, tests, site_stats)
    alone = [_score(_fit(config, model_name, [site]), config, tests, site_stats) for site in sites]
    together = _train_set(config, pd.concat([train for train, _, _ in parts]), pd.concat([val for _, val, _ in parts]))
    pooled = _score(_fit(config, model_name, [together]), config, tests, [together["stats"]] * 2)
    return {
        "site1": alone[0],
        "site2": alone[1],
        "local": {
            "auroc": float(np.mean([result["auroc"] for result in alone])),
            "tpr": np.mean([result["tpr"] for result in alone], axis=0),
        },
        "federated": federated,
        "pooled": pooled,
    }


def _style(ax: plt.Axes, title: str) -> None:
    ax.set_title(title, loc="left", fontsize=11, color=TEXT, pad=10)
    ax.grid(color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=TEXT_SECONDARY, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)


def _legend(ax: plt.Axes, title: str | None, **kwargs: object) -> None:
    legend = ax.legend(frameon=False, title=title, fontsize=9, **kwargs)
    legend.get_title().set_color(TEXT_SECONDARY)
    legend.get_title().set_fontsize(9)
    for text in legend.get_texts():
        text.set_color(TEXT)


def _roc_panel(ax: plt.Axes, title: str, curves: list[tuple[str, str, list[dict]]]) -> None:
    ax.plot([0, 1], [0, 1], color=GRID, linewidth=1.5, zorder=1)
    for key, label, results in curves:
        tprs = np.array([result["tpr"] for result in results])
        aurocs = np.array([result["auroc"] for result in results])
        mean = tprs.mean(axis=0)
        ax.fill_between(
            FPR_GRID, mean - tprs.std(axis=0), mean + tprs.std(axis=0), color=COLORS[key], alpha=0.15, linewidth=0
        )
        ax.plot(
            FPR_GRID,
            mean,
            color=COLORS[key],
            linestyle=LINESTYLES[key],
            linewidth=2,
            label=f"{label}  {aurocs.mean():.3f} ± {aurocs.std():.3f}",
        )
    _style(ax, title)
    ax.set_xlabel("False positive rate", color=TEXT_SECONDARY)
    ax.set_ylabel("True positive rate", color=TEXT_SECONDARY)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_box_aspect(1)
    _legend(ax, "AUROC, mean ± SD over seeds", loc="lower right")


# The four models of one site cut, top to bottom within its row: (result key, colour key, marker, filled, label)
ARMS = (
    ("site1", "local", "o", False, "First site alone"),
    ("site2", "local", "s", False, "Second site alone"),
    ("federated", "federated", "o", True, "Federated"),
    ("pooled", "pooled", "D", True, "Pooled data"),
)


def _split_panel(ax: plt.Axes, title: str, by_split: dict[str, dict], sizes: dict[str, str]) -> None:
    """One row per site cut; a marker with a ± 1 SD bar for each of the four models trained on it."""
    lanes = np.linspace(-0.27, 0.27, len(ARMS))  # the y axis is inverted: the first arm is drawn on top
    for row, split in enumerate(SPLITS):
        for (key, colour, marker, filled, label), lane in zip(ARMS, lanes, strict=True):
            aurocs = np.array([result["auroc"] for result in by_split[split][key]])
            ax.errorbar(
                aurocs.mean(),
                row + lane,
                xerr=aurocs.std(),
                fmt=marker,
                markersize=8,
                color=COLORS[colour],
                markerfacecolor=COLORS[colour] if filled else "white",
                markeredgewidth=2,
                elinewidth=2,
                label=label if row == 0 else None,
            )
    ax.set_yticks(range(len(SPLITS)), [f"{SPLITS[split]}\n{sizes[split]}" for split in SPLITS])
    ax.invert_yaxis()
    _style(ax, title)
    ax.grid(axis="y", visible=False)
    for tick in ax.get_yticklabels():
        tick.set_color(TEXT)
    low, high = ax.get_xlim()
    ax.set_xlim(low - 0.005, high + 0.005)
    ax.set_xlabel("AUROC on the held-out persons of both sites", color=TEXT_SECONDARY)
    _legend(ax, None, loc="upper center", bbox_to_anchor=(0.5, -0.24), ncol=len(ARMS))


def draw(models: dict, splits: dict, sizes: dict[str, str], n_seeds: int, shipped: str, output: Path) -> None:
    fig = plt.figure(figsize=(11, 9.4), facecolor="white")
    grid = fig.add_gridspec(1, 2, left=0.08, right=0.97, top=0.94, bottom=0.5, wspace=0.22)
    _roc_panel(
        fig.add_subplot(grid[0, 0]),
        "The two models, trained federated\n(like-for-like sites)",
        [(model, NAMES[model], models[model]["federated"]) for model in MODELS[::-1]],
    )
    _roc_panel(
        fig.add_subplot(grid[0, 1]),
        f"Three ways to train the {NAMES[shipped]}\n(a younger site and an older site)",
        [
            ("local", "Each site alone", splits[CONTRAST_SPLIT]["local"]),
            ("federated", "Federated", splits[CONTRAST_SPLIT]["federated"]),
            ("pooled", "Pooled data", splits[CONTRAST_SPLIT]["pooled"]),
        ],
    )
    _split_panel(
        fig.add_axes((0.25, 0.14, 0.72, 0.25)),  # a wide left margin: each row is named by its two sites
        f"The {NAMES[shipped]} under five ways of cutting the cohort into two sites; persons (diagnosed) per site",
        splits,
        sizes,
    )
    fig.text(
        0.01,
        0.008,
        f"Held-out persons of both sites together; seeds: {n_seeds}; bands and bars = ± 1 SD. "
        "Synthetic data (Synthea).",
        color=TEXT_SECONDARY,
        fontsize=8.5,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=150)


def _cell(runs: list[dict]) -> str:
    aurocs = [run["auroc"] for run in runs]
    return f"{np.mean(aurocs):.3f} ± {np.std(aurocs):.3f}"


def tables(models: dict, splits: dict, sizes: dict[str, str]) -> str:
    lines = ["| Model | Each site alone | Federated | Pooled data |", "| --- | --- | --- | --- |"]
    for model in MODELS[::-1]:
        lines.append(f"| {NAMES[model]} | " + " | ".join(_cell(models[model][regime]) for regime in REGIMES) + " |")
    lines += [
        "",
        "| Sites | Persons (diagnosed) | First site alone | Second site alone | Federated | Pooled data |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for split, name in SPLITS.items():
        cells = " | ".join(_cell(splits[split][key]) for key in ("site1", "site2", "federated", "pooled"))
        lines.append(f"| {name} | {sizes[split]} | {cells} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=FL_TUTORIALS_DIR / "data" / "synthea")
    parser.add_argument("--seeds", type=int, default=10, help="Number of seeds (split and initialisation)")
    parser.add_argument("--output", type=Path, default=TUTORIAL_DIR / "docs" / "model_comparison.png")
    args = parser.parse_args()
    if not (args.data_dir / "sites.csv").exists():
        raise SystemExit(f"❌ {args.data_dir}/sites.csv not found — run `make -C fl-tutorials download-synthea-data`.")

    logging.getLogger("trainer").setLevel(logging.WARNING)
    config = json.loads((TUTORIAL_DIR / "app_files" / "config.json").read_text())
    shipped = config.get("MODEL", "mlp")
    frame = pd.read_csv(args.data_dir / "dataframe.csv")
    sites = pd.read_csv(args.data_dir / "sites.csv").set_index("person_id").reindex(frame["person_id"])

    sizes = {}
    for split in SPLITS:
        counts = frame.groupby(sites[split].to_numpy())["label_t2dm"].agg(["size", "sum"])
        sizes[split] = " / ".join(f"{int(n):,} ({int(positive)})" for n, positive in counts.to_numpy())

    keys = ("site1", "site2", *REGIMES)
    by_split: dict = {split: {key: [] for key in keys} for split in SPLITS}
    by_model: dict = {model: {key: [] for key in keys} for model in MODELS}
    for seed in range(args.seeds):
        seeded = {**config, "SEED": config["SEED"] + seed}
        jobs = [(split, shipped) for split in SPLITS] + [(REFERENCE_SPLIT, m) for m in MODELS if m != shipped]
        for split, model in jobs:
            run = run_once(seeded, frame, sites[split].to_numpy(), model)
            targets = [by_model[model]] if model != shipped else [by_split[split]]
            if model == shipped and split == REFERENCE_SPLIT:
                targets.append(by_model[model])
            for target in targets:
                for key in keys:
                    target[key].append(run[key])
            print(
                f"seed {seeded['SEED']} {split:17s} {model:8s} "
                + " ".join(f"{key}={run[key]['auroc']:.3f}" for key in ("site1", "site2", "federated", "pooled")),
                flush=True,
            )
    draw(by_model, by_split, sizes, args.seeds, shipped, args.output)
    print(f"\n✅ {args.output}\n\n{tables(by_model, by_split, sizes)}")


if __name__ == "__main__":
    main()
