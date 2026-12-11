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

"""Compare the two models and the three ways of training them; draw the README's ROC figure.

For each seed, each model (``logistic``, ``mlp``) and each way of cutting the cohort into two sites
(``person_id`` modulo: like-for-like sites; age bands: sites whose populations differ), train:

    local      each site alone, on its own training split
    federated  both sites, weights averaged after every round
    pooled     one model on the two training splits put together (what federation stands in for)

and score every model on the two sites' held-out splits put together. The splits are the app's own
(``split_frame``: a pure function of ``person_id`` and the seed), so all three arms hold out the same
persons and the pooled arm never trains on one of them.

This is not the simulator. It trains with the app's modules (``feature_engineering``, ``models`` and
the trainer's ``local_train``, with ``config.json``'s hyperparameters) and averages the sites'
weights by their step counts, as the FedAvg recipe does. A simulator run with the shipped seed is
the check that the two agree: ``make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction``.
A site standardises with its own training statistics, so a local model is scored on the other
site's persons as that site would feed them to it.

Run from the tutorial directory (needs the dataset: ``make -C fl-tutorials download-synthea-data``):

    make comparison-figure          # writes docs/model_comparison.png and prints the table
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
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
SPLITS = ("person_id", "age")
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


def _site_of(frame: pd.DataFrame, split_by: str) -> pd.Series:
    """Site index per row, from the dataset builder so the cut is the one the builder writes."""
    path = FL_TUTORIALS_DIR / "datasets" / "synthea" / "build_synthea_dataframe.py"
    spec = importlib.util.spec_from_file_location("build_synthea_dataframe", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.site_of(frame, 2, split_by)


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
    """AUROC and ROC of one model over the two sites' held-out persons, and per site."""
    per_site = [_predict(model, _loader(config, test, s, False)) for test, s in zip(tests, stats, strict=True)]
    labels = np.concatenate([y for y, _ in per_site])
    probabilities = np.concatenate([p for _, p in per_site])
    fpr, tpr, _ = roc_curve(labels, probabilities)
    return {
        "auroc": roc_auc_score(labels, probabilities),
        "tpr": np.interp(FPR_GRID, fpr, tpr),
        "site_auroc": [fe.safe_auroc(y, p) for y, p in per_site],
    }


def run_once(config: dict, frame: pd.DataFrame, split_by: str, model_name: str) -> dict[str, dict]:
    """One seed, one model, one site cut: the three arms, scored on the same held-out persons."""
    site_index = _site_of(frame, split_by)
    parts = [
        fe.split_frame(frame[site_index == site], config["VAL_SPLIT"], config["TEST_SPLIT"], config["SEED"])
        for site in (0, 1)
    ]
    tests = [test for _, _, test in parts]
    sites = [_train_set(config, train, val) for train, val, _ in parts]
    site_stats = [site["stats"] for site in sites]

    federated = _score(_fit(config, model_name, sites), config, tests, site_stats)

    locals_ = [_score(_fit(config, model_name, [site]), config, tests, site_stats) for site in sites]
    local = {
        "auroc": float(np.mean([result["auroc"] for result in locals_])),
        "tpr": np.mean([result["tpr"] for result in locals_], axis=0),
        # [own site, other site], averaged over the two local models
        "site_auroc": [
            float(np.mean([locals_[0]["site_auroc"][0], locals_[1]["site_auroc"][1]])),
            float(np.mean([locals_[0]["site_auroc"][1], locals_[1]["site_auroc"][0]])),
        ],
    }

    together = _train_set(
        config, pd.concat([train for train, _, _ in parts]), pd.concat([val for _, val, _ in parts])
    )
    pooled = _score(_fit(config, model_name, [together]), config, tests, [together["stats"]] * 2)
    return {"local": local, "federated": federated, "pooled": pooled}


def _panel(ax: plt.Axes, title: str, curves: list[tuple[str, str, list[dict]]]) -> None:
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
    ax.set_title(title, loc="left", fontsize=11, color=TEXT, pad=10)
    ax.set_xlabel("False positive rate", color=TEXT_SECONDARY)
    ax.set_ylabel("True positive rate", color=TEXT_SECONDARY)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_aspect("equal")
    ax.grid(color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=TEXT_SECONDARY, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    legend = ax.legend(loc="lower right", frameon=False, title="AUROC, mean ± SD over seeds", fontsize=9)
    legend.get_title().set_color(TEXT_SECONDARY)
    legend.get_title().set_fontsize(9)
    for text in legend.get_texts():
        text.set_color(TEXT)


def draw(results: dict, n_seeds: int, default_model: str, output: Path) -> None:
    fig, (left, right) = plt.subplots(1, 2, figsize=(11, 5.4), facecolor="white")
    _panel(
        left,
        "The two models, trained federated\n(like-for-like sites)",
        [(model, NAMES[model], results[("person_id", model)]["federated"]) for model in MODELS[::-1]],
    )
    _panel(
        right,
        f"Three ways to train the {NAMES[default_model]}\n(a younger site and an older site)",
        [
            ("local", "Each site alone", results[("age", default_model)]["local"]),
            ("federated", "Federated", results[("age", default_model)]["federated"]),
            ("pooled", "Pooled data", results[("age", default_model)]["pooled"]),
        ],
    )
    fig.text(
        0.01,
        0.01,
        f"Held-out persons of both sites together; {n_seeds} seeds; band = ± 1 SD. Synthetic data (Synthea).",
        color=TEXT_SECONDARY,
        fontsize=8.5,
    )
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=160)


def table(results: dict) -> str:
    def cell(values: list[float]) -> str:
        return f"{np.mean(values):.3f} ± {np.std(values):.3f}"

    lines = [
        "| Sites | Model | Trained | AUROC, both sites | Site 1 | Site 2 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    site_names = {"person_id": "like-for-like", "age": "younger / older"}
    regime_names = {"local": "each site alone", "federated": "federated", "pooled": "pooled data"}
    for split_by in SPLITS:
        for model in MODELS[::-1]:
            for regime in REGIMES:
                runs = results[(split_by, model)][regime]
                site_cells = [cell([run["site_auroc"][site] for run in runs]) for site in (0, 1)]
                if regime == "local":
                    site_cells = [f"{site_cells[0]} (own site)", f"{site_cells[1]} (the other site)"]
                lines.append(
                    f"| {site_names[split_by]} | {NAMES[model]} | {regime_names[regime]} | "
                    f"{cell([run['auroc'] for run in runs])} | {site_cells[0]} | {site_cells[1]} |"
                )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataframe", type=Path, default=FL_TUTORIALS_DIR / "data" / "synthea" / "dataframe.csv")
    parser.add_argument("--seeds", type=int, default=10, help="Number of seeds (split and initialisation)")
    parser.add_argument("--output", type=Path, default=TUTORIAL_DIR / "docs" / "model_comparison.png")
    args = parser.parse_args()
    if not args.dataframe.exists():
        raise SystemExit(f"❌ {args.dataframe} not found — run `make -C fl-tutorials download-synthea-data` first.")

    logging.getLogger("trainer").setLevel(logging.WARNING)
    config = json.loads((TUTORIAL_DIR / "app_files" / "config.json").read_text())
    frame = pd.read_csv(args.dataframe)
    results: dict = {(s, m): {regime: [] for regime in REGIMES} for s in SPLITS for m in MODELS}
    for seed in range(args.seeds):
        for split_by in SPLITS:
            for model in MODELS:
                run = run_once({**config, "SEED": config["SEED"] + seed}, frame, split_by, model)
                for regime in REGIMES:
                    results[(split_by, model)][regime].append(run[regime])
                print(
                    f"seed {config['SEED'] + seed} {split_by:9s} {model:8s} "
                    + " ".join(f"{regime}={run[regime]['auroc']:.3f}" for regime in REGIMES),
                    flush=True,
                )
    draw(results, args.seeds, config.get("MODEL", "mlp"), args.output)
    print(f"\n✅ {args.output}\n\n{table(results)}")


if __name__ == "__main__":
    main()
