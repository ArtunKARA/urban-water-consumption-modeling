"""Coverage, plots and human-readable report for the counter forecast."""

from collections import Counter, defaultdict

from urban_water_research.forecast.counter_protocol import METHODS


def coverage_rows(examples, excluded):
    coverage = defaultdict(Counter)
    for generated, candidates in ((True, examples), (False, excluded)):
        for row in candidates:
            key = (
                row["component"],
                row["household"],
                row["delay_minutes"],
                row["hour"],
                row["split"],
                str(row["target_date"])[:7],
            )
            coverage[key]["candidates"] += 1
            coverage[key]["forecast_available" if generated else "insufficient_history"] += 1
            coverage[key]["target_" + row["target_status"]] += 1
    return [
        {
            **dict(
                zip(
                    ("component", "household", "delay_minutes", "hour", "split", "month"),
                    key,
                    strict=True,
                )
            ),
            **counts,
        }
        for key, counts in sorted(coverage.items())
    ]


def plot_and_report(directory, rows, protocol, examples, excluded):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(11, 7), dpi=150)
    FigureCanvasAgg(figure)
    axes = figure.subplots(2, 2)
    for i, component in enumerate(protocol["components"]):
        for j, scope in enumerate(("temporal", "holdout")):
            axis = axes[i, j]
            for k, method in enumerate(METHODS):
                selected = sorted(
                    [
                        r
                        for r in rows
                        if r["component"] == component
                        and r["scope"] == scope
                        and r["split"] == "test"
                        and r["delay_minutes"] == 0
                        and r["method"] == method
                    ],
                    key=lambda r: r["hour"],
                )
                axis.bar(
                    [x + (k - 1) * 0.24 for x in range(2)],
                    [r["exact_subset"]["mae_liters"] for r in selected],
                    width=0.24,
                    label=("Haftalık / geçmiş", "Yalnız geçmiş", "Geçmiş + gün içi")[k],
                    color=("#A4ACB7", "#E4A33E", "#267B8B")[k],
                )
            axis.set_xticks([0, 1], ["18:00 UTC", "23:00 UTC"])
            axis.set_title(
                ("Soğuk su" if i == 0 else "Sıcak su")
                + " · "
                + ("Zaman testi" if j == 0 else "İki hane dışarıda")
            )
            axis.set_ylabel("Tek değerli alt kümede MAE (L)")
            axis.spines[["top", "right"]].set_visible(False)
    handles, labels = axes[0, 0].get_legend_handles_labels()
    figure.legend(
        handles, labels, ncol=3, loc="lower center", bbox_to_anchor=(0.5, 0.035), frameon=False
    )
    figure.suptitle("hihAigua · UTC arşiv deneyi · sıfır gecikme varsayımı")
    figure.text(
        0.5,
        0.018,
        "Kasım–Aralık 2025; yalnız kayıtlı tek değerli günler. "
        "Gerçek zamanlı saha başarısı değildir.",
        ha="center",
        fontsize=9,
    )
    figure.subplots_adjust(left=0.08, right=0.97, bottom=0.17, top=0.9, hspace=0.4, wspace=0.27)
    figure.savefig(directory / "test-mae.png")
    figure.savefig(directory / "test-mae.svg", metadata={"Date": None})
    text = [
        "# hihAigua UTC günlük arşiv deneyi",
        "",
        f"Üretilen örnek: {len(examples)}; geçmiş yetersizliğiyle dışlanan: {len(excluded)}.",
        "",
        "| Bileşen | Gecikme | Saat | Kapsam | Yöntem | Tek-değer n | MAE L | Çözümsüz hedef n |",
        "|---|---:|---:|---|---|---:|---:|---:|",
    ]
    for r in rows:
        if r["split"] == "test":
            s = r["exact_subset"]
            text.append(
                f"| {r['component']} | {r['delay_minutes']} | {r['hour']} | {r['scope']} | "
                f"{r['method']} | {s['n']} | {s['mae_liters']:.3f} | "
                f"{r['target_status_counts'].get('unresolved', 0)} |"
            )
    text += [
        "",
        *["- " + note for note in protocol["limitations"]],
        "",
        "Aralıklı hedeflerin hata zarfı metrics.json içinde; "
        "saat karşılaştırması paired.json içinde.",
        "Bunlar kalibrasyon veya tahmin güven aralığı değildir. "
        "Model dosyaları yalnız güvenilen yerel koşumdan yüklenmelidir.",
    ]
    (directory / "report.md").write_text("\n".join(text) + "\n", encoding="utf-8")
