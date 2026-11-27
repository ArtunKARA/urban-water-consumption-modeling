"""Descriptive post-run diagnostics. Never chooses models or changes test predictions."""

from collections import defaultdict
from statistics import mean, median

import numpy as np


def distribution(rows):
    exact = [r for r in rows if r["target_status"] == "exact_counter"]
    if not exact:
        return {
            "n": 0,
            "households": 0,
            "pooled_mae_liters": None,
            "macro_household_mae_liters": None,
        }
    per_home = defaultdict(list)
    errors, signed = [], []
    for r in exact:
        difference = r["prediction_liters"] - float(r["target_point_liters"])
        per_home[r["household"]].append(abs(difference))
        errors.append(abs(difference))
        signed.append(difference)
    return {
        "n": len(exact),
        "households": len(per_home),
        "pooled_mae_liters": mean(errors),
        "macro_household_mae_liters": mean(mean(v) for v in per_home.values()),
        "median_household_mae_liters": median(mean(v) for v in per_home.values()),
        "median_absolute_error_liters": median(errors),
        "p90_absolute_error_liters": float(np.quantile(errors, 0.9, method="linear")),
        "mean_signed_error_liters": mean(signed),
        "overprediction_rows": sum(v > 0 for v in signed),
        "underprediction_rows": sum(v < 0 for v in signed),
        "interpretation": "Descriptive observed-household errors; no population significance claim",
    }


def paired_comparison(rows, *, dimension, arms, group_keys):
    groups = defaultdict(lambda: {a: {} for a in arms})
    for r in rows:
        if r["target_status"] != "exact_counter" or r[dimension] not in arms:
            continue
        group = tuple(r[k] for k in group_keys)
        identity = (r["household"], r["target_date"])
        arm = groups[group][r[dimension]]
        if identity in arm:
            raise ValueError("duplicate diagnostic comparison identity")
        arm[identity] = r
    results = []
    for key, values in sorted(groups.items()):
        first, second = values[arms[0]], values[arms[1]]
        common = sorted(set(first) & set(second))
        if not common:
            continue
        differences, by_home = [], defaultdict(list)
        for identity in common:
            a, b = first[identity], second[identity]
            if a["target_point_liters"] != b["target_point_liters"]:
                raise ValueError("diagnostic comparison target mismatch")
            truth = float(a["target_point_liters"])
            delta = abs(b["prediction_liters"] - truth) - abs(a["prediction_liters"] - truth)
            differences.append(delta)
            by_home[identity[0]].append(delta)
        household_delta = {h: mean(v) for h, v in sorted(by_home.items())}
        results.append(
            {
                **dict(zip(group_keys, key, strict=True)),
                "dimension": dimension,
                "reference": arms[0],
                "comparison": arms[1],
                "common_exact_rows": len(common),
                "unmatched_reference": len(first) - len(common),
                "unmatched_comparison": len(second) - len(common),
                "mean_absolute_error_difference_liters": mean(differences),
                "macro_household_mae_difference_liters": mean(household_delta.values()),
                "improved_days": sum(v < -1e-10 for v in differences),
                "worse_days": sum(v > 1e-10 for v in differences),
                "tied_days": sum(abs(v) <= 1e-10 for v in differences),
                "improved_households": sum(v < -1e-10 for v in household_delta.values()),
                "worse_households": sum(v > 1e-10 for v in household_delta.values()),
                "tied_households": sum(abs(v) <= 1e-10 for v in household_delta.values()),
                "household_mae_difference_liters": household_delta,
                "interpretation": (
                    "Negative means lower error for comparison; descriptive, not significance"
                ),
            }
        )
    return results


def diagnostics(rows):
    grouped, monthly = defaultdict(list), defaultdict(list)
    keys = ("component", "delay_minutes", "hour", "scope", "split", "method")
    for r in rows:
        identity = tuple(r[k] for k in keys)
        grouped[identity].append(r)
        monthly[(*identity, r["target_date"].strftime("%Y-%m"))].append(r)
    return {
        "schema": "urban-water.counter-diagnostics.v1",
        "aggregate": [
            {**dict(zip(keys, k, strict=True)), **distribution(v)}
            for k, v in sorted(grouped.items())
        ],
        "monthly": [
            {**dict(zip((*keys, "month"), k, strict=True)), **distribution(v)}
            for k, v in sorted(monthly.items())
        ],
        "intraday_vs_history": paired_comparison(
            rows,
            dimension="method",
            arms=("history_only", "history_plus_intraday"),
            group_keys=keys[:-1],
        ),
        "hour23_vs18": paired_comparison(
            rows,
            dimension="hour",
            arms=(18, 23),
            group_keys=("component", "delay_minutes", "scope", "split", "method"),
        ),
        "delay15_vs0": paired_comparison(
            rows,
            dimension="delay_minutes",
            arms=(0, 15),
            group_keys=("component", "hour", "scope", "split", "method"),
        ),
        "model_selection_performed": False,
    }


def plot_coverage(directory, coverage):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.figure import Figure

    selected = [r for r in coverage if r["hour"] == 18 and r["delay_minutes"] == 0]
    months = sorted({r["month"] for r in selected})
    homes = sorted({r["household"] for r in selected})
    figure = Figure(figsize=(12, 8), dpi=150)
    FigureCanvasAgg(figure)
    axes = figure.subplots(2, 1)
    colors = LinearSegmentedColormap.from_list("coverage", ["#E6E8ED", "#267B8B"])
    for axis, component in zip(axes, ("water", "hotWater"), strict=True):
        data = np.full((len(homes), len(months)), np.nan)
        for r in selected:
            if r["component"] == component:
                data[homes.index(r["household"]), months.index(r["month"])] = (
                    r.get("forecast_available", 0) / r["candidates"]
                )
        chart = axis.imshow(data, vmin=0, vmax=1, cmap=colors, aspect="auto")
        axis.set_xticks(range(len(months)), [m[5:] for m in months])
        axis.set_yticks(range(len(homes)), [h.replace("HIHAIGUA-", "") for h in homes])
        axis.set_title("Soğuk su" if component == "water" else "Sıcak su", loc="left")
        axis.set_xlabel("2025 ayı")
        for y in range(len(homes)):
            for x in range(len(months)):
                value = data[y, x]
                if np.isfinite(value) and value < 0.999:
                    axis.text(
                        x,
                        y,
                        f"{value:.0%}",
                        ha="center",
                        va="center",
                        fontsize=8,
                        color="white" if value > 0.55 else "#23313A",
                    )
    colorbar = figure.colorbar(chart, ax=list(axes), fraction=0.025, pad=0.02)
    colorbar.set_label("Tahmin üretilebilen aday oranı")
    figure.suptitle("Tahmin kapsamı · 18:00 UTC · sıfır gecikme varsayımı")
    figure.text(
        0.5,
        0.025,
        "Eksik geçmişte tahmin üretilmez. Renkler model doğruluğunu göstermez.",
        ha="center",
        fontsize=10,
    )
    figure.subplots_adjust(left=0.09, right=0.84, bottom=0.10, top=0.91, hspace=0.44)
    figure.savefig(directory / "forecast-coverage.png")
    figure.savefig(directory / "forecast-coverage.svg", metadata={"Date": None})
