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

For each seed, each model (``logistic``, ``mlp``) and each way of cutting the cohort into two sites
(the columns of the dataset's ``sites.csv``: like-for-like halves, regions, a large and a small
site, different diagnosis rates, age bands), train:

    local      each site alone, on its own training split
    federated  both sites, weights averaged after every round
    centralised  one model on the two training splits put together (what federation stands in for)

and score every model on the two sites' held-out splits put together, and on each site's own. The table has every model
and cut; the figure draws the ROC curves of the shipped model under the two cuts where the arms
separate. The splits are the app's own
(``split_frame``: a pure function of ``person_id`` and the seed), so all three arms hold out the same
persons and the centralised arm never trains on one of them.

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

KEYS = ("site1", "site2", "federated", "centralised")  # the four models of one run
# sites.csv column -> how the figure and the table name the two sites it makes
SPLITS = {
    "person_id_modulo": "Like-for-like halves",
    "region": "Larger / smaller counties",
    "size": "Large / small site",
    "outcome": "More / fewer diagnosed",
    "age": "Younger / older",
}
# What each cut's two sites are called where a site is named on its own
SITE_NAMES = {
    "person_id_modulo": ("First half", "Second half"),
    "region": ("Larger counties", "Smaller counties"),
    "size": ("Large site", "Small site"),
    "outcome": ("More diagnosed", "Fewer diagnosed"),
    "age": ("Younger", "Older"),
}
REFERENCE_SPLIT = "person_id_modulo"  # the split the two models are compared on
DRAWN_SPLITS = ("size", "age")  # the splits whose ROC curves the figure draws; the table has all five
FPR_GRID = np.linspace(0.0, 1.0, 201)

# Categorical slots in fixed order, one per entity drawn anywhere in the figure.
COLORS = {"logistic": "#257de0", "mlp": "#f47230", "local": "#00b894", "federated": "#f2a600", "centralised": "#ee7fac"}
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
    """AUROC and ROC of one model over the two sites' held-out persons put together, and AUROC at each site."""
    per_site = [_predict(model, _loader(config, test, s, False)) for test, s in zip(tests, stats, strict=True)]
    labels = np.concatenate([y for y, _ in per_site])
    probabilities = np.concatenate([p for _, p in per_site])
    fpr, tpr, _ = roc_curve(labels, probabilities)
    return {
        "auroc": roc_auc_score(labels, probabilities),
        "tpr": np.interp(FPR_GRID, fpr, tpr),
        # On each site's own held-out persons; undefined when a small site's split holds one class only.
        "auroc_at": [roc_auc_score(y, p) if len(set(y)) == 2 else np.nan for y, p in per_site],
    }


def run_once(config: dict, frame: pd.DataFrame, site_index: np.ndarray, model_name: str) -> dict[str, dict]:
    """One seed, one model, one site cut: the four models, scored on the same held-out persons."""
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
    centralised = _score(_fit(config, model_name, [together]), config, tests, [together["stats"]] * 2)
    return {
        "site1": alone[0],
        "site2": alone[1],
        "federated": federated,
        "centralised": centralised,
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


def _roc_panel(ax: plt.Axes, title: str, curves: list[tuple[str, str, str, list[dict]]]) -> None:
    """Mean ROC with a ± 1 SD band per curve: (colour key, line style, label, one result per seed)."""
    ax.plot([0, 1], [0, 1], color=GRID, linewidth=1.5, zorder=1)
    for colour, linestyle, label, results in curves:
        tprs = np.array([result["tpr"] for result in results])
        aurocs = np.array([result["auroc"] for result in results])
        mean = tprs.mean(axis=0)
        ax.fill_between(
            FPR_GRID, mean - tprs.std(axis=0), mean + tprs.std(axis=0), color=COLORS[colour], alpha=0.12, linewidth=0
        )
        ax.plot(
            FPR_GRID,
            mean,
            color=COLORS[colour],
            linestyle=linestyle,
            linewidth=2,
            label=f"{label}  {aurocs.mean():.3f} ± {aurocs.std():.3f}",
        )
    _style(ax, title)
    ax.set_xlabel("False positive rate", color=TEXT_SECONDARY)
    ax.set_ylabel("True positive rate", color=TEXT_SECONDARY)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_box_aspect(1)
    _legend(ax, None, loc="lower right")


# The curves of one site cut: (result key, colour key, line style, label)
ARMS = (
    ("site1", "local", "--", "First site alone"),
    ("site2", "local", "-.", "Second site alone"),
    ("federated", "federated", "-", "Federated"),
    ("centralised", "centralised", ":", "Centralised"),
)


def draw(results: dict, sizes: dict[str, str], n_seeds: int, shipped: str, output: Path) -> None:
    """Three ROC panels: the two models, then the shipped model under the two cuts that separate the curves."""
    fig, axes = plt.subplots(1, 3, figsize=(15, 5.7), facecolor="white")
    _roc_panel(
        axes[0],
        f"The two models, trained federated\n{SPLITS[REFERENCE_SPLIT]}",
        [(model, "-", NAMES[model], results[model][REFERENCE_SPLIT]["federated"]) for model in MODELS[::-1]],
    )
    for ax, split in zip(axes[1:], DRAWN_SPLITS, strict=True):
        _roc_panel(
            ax,
            f"{NAMES[shipped]}: {SPLITS[split][0].lower()}{SPLITS[split][1:]}\n{sizes[split]} persons (diagnosed)",
            [(colour, linestyle, label, results[shipped][split][key]) for key, colour, linestyle, label in ARMS],
        )
    fig.text(
        0.01,
        0.012,
        f"Held-out persons of both sites together; legends give AUROC, mean ± SD over {n_seeds} seeds; "
        "bands = ± 1 SD. Synthetic data (Synthea).",
        color=TEXT_SECONDARY,
        fontsize=8.5,
    )
    fig.tight_layout(rect=(0, 0.04, 1, 1), w_pad=1.5)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=150)


def table(results: dict, sizes: dict[str, str]) -> str:
    lines = [
        "| Sites | Persons (diagnosed) | Model | First site alone | Second site alone | Federated | Centralised |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for split, name in SPLITS.items():
        for model in MODELS[::-1]:
            aurocs = [[run["auroc"] for run in results[model][split][key]] for key in KEYS]
            cells = [f"{np.mean(a):.3f} ± {np.std(a):.3f}" for a in aurocs]
            best = max(cell[:5] for cell in cells)  # the row's highest mean, as printed, in bold
            cells = [f"**{cell}**" if cell.startswith(best) else cell for cell in cells]
            # The sites are named on the first of their two rows only.
            sites = f"| {name} | {sizes[split]} |" if model == MODELS[-1] else "| | |"
            lines.append(f"{sites} {NAMES[model]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def site_table(results: dict, model: str) -> str:
    """What a site gets on its own held-out persons from each model: the clinician's question."""
    lines = [
        "| Site | Its own model | The other site's model | Federated | Centralised |",
        "| --- | --- | --- | --- | --- |",
    ]
    for split in SPLITS:
        for site, name in enumerate(SITE_NAMES[split]):
            keys = (f"site{site + 1}", f"site{2 - site}", "federated", "centralised")
            aurocs = [[run["auroc_at"][site] for run in results[model][split][key]] for key in keys]
            cells = [f"{np.nanmean(a):.3f} ± {np.nanstd(a):.3f}" for a in aurocs]
            best = max(cell[:5] for cell in cells)
            cells = [f"**{cell}**" if cell.startswith(best) else cell for cell in cells]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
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
    frame = pd.read_csv(args.data_dir / "dataframe.csv")
    sites = pd.read_csv(args.data_dir / "sites.csv").set_index("person_id").reindex(frame["person_id"])

    sizes = {}
    for split in SPLITS:
        counts = frame.groupby(sites[split].to_numpy())["label_t2dm"].agg(["size", "sum"])
        sizes[split] = " / ".join(f"{int(n):,} ({int(positive)})" for n, positive in counts.to_numpy())

    results: dict = {model: {split: {key: [] for key in KEYS} for split in SPLITS} for model in MODELS}
    for seed in range(args.seeds):
        seeded = {**config, "SEED": config["SEED"] + seed}
        for split in SPLITS:
            for model in MODELS:
                run = run_once(seeded, frame, sites[split].to_numpy(), model)
                for key in KEYS:
                    results[model][split][key].append(run[key])
                scores = " ".join(f"{key}={run[key]['auroc']:.3f}" for key in KEYS)
                print(f"seed {seeded['SEED']} {split:17s} {model:8s} {scores}", flush=True)
    draw(results, sizes, args.seeds, config.get("MODEL", "mlp"), args.output)
    print(f"\n✅ {args.output}\n\n{table(results, sizes)}")
    for model in MODELS:
        print(f"\n{NAMES[model]}, on each site's own held-out persons:\n\n{site_table(results, model)}")


if __name__ == "__main__":
    main()
