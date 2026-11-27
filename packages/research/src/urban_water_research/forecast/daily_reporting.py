"""Human-readable reports for the Aalborg reference."""

import json

import numpy as np

from urban_water_research.forecast.daily_fit import METHODS


def plot_test_scores(directory, metrics):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(11, 5), layout="constrained")
    labels = {
        "seasonal_naive": "Weekly naive",
        "history_only": "History",
        "history_plus_intraday": "History + intraday",
    }
    colors = ("#64748b", "#287a54", "#d58936")
    for ax, scope, title in zip(
        axes,
        ("temporal", "household_holdout"),
        ("Known households", "Unseen households (history available)"),
        strict=True,
    ):
        for i, (method, color) in enumerate(zip(METHODS, colors, strict=True)):
            values = [
                next(
                    r["mae_liters"]
                    for r in metrics
                    if r["scope"] == scope
                    and r["split"] == "test"
                    and r["issuance_hour"] == hour
                    and r["method"] == method
                )
                for hour in (18, 23)
            ]
            bars = ax.bar(
                np.arange(2) + (i - 1) * 0.24, values, width=0.24, color=color, label=labels[method]
            )
            ax.bar_label(bars, fmt="%.1f", padding=3, fontsize=8)
        ax.set_xticks([0, 1], ["18:00", "23:00"])
        ax.set_xlabel("Issuance (Europe/Copenhagen)")
        ax.set_ylabel("Test MAE (litres / household-day)")
        ax.set_title(title, fontsize=11)
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_ylim(
            0,
            max(r["mae_liters"] for r in metrics if r["scope"] == scope and r["split"] == "test")
            * 1.18,
        )
    handles, legend_labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, legend_labels, loc="outside lower center", ncol=3, frameon=False)
    fig.suptitle(
        "Aalborg v1: retrospective daily forecasting of the published processed series", fontsize=11
    )
    fig.savefig(directory / "test-mae.png", dpi=170)
    fig.savefig(directory / "test-mae.svg")
    plt.close(fig)


def write_report(directory, config, inventory, metrics, paired):
    lines = [
        "# Aalborg: ilk günlük tahmin deneyi",
        "",
        "Kapsam: yayımlanmış, ön işlemden geçmiş seri üzerinde geriye dönük karşılaştırma.",
        "Kaynak: [Schaffer ve diğerleri (2025), Aalborg v1]"
        "(https://doi.org/10.5281/zenodo.15180141), CC BY 4.0.",
        "Saatlik erişim varsayımsaldır; geçmiş sağlayıcı teslimatı doğrulanmış değildir.",
        "",
        f"Takvim: {config.timezone}. Tahmin saatleri: 18:00 ve 23:00; hedef ertesi yerel gün.",
        f"Eğitim başlangıcı {config.split.train_start}; doğrulama {config.split.validation_start}; "
        f"test {config.split.test_start}; bitiş hariç {config.split.end_exclusive}.",
        "Testte önceden belirlenmiş Kasım/Aralık başlangıçlarında genişleyen eğitim kullanılır. "
        "Aralık modeli yalnız o zamana kadar bitmiş Kasım hedeflerinden yararlanabilir.",
        "",
        "| Örneklem | Saat | Yöntem | n | MAE (L) | RMSE (L) | WAPE |",
        "|---|---:|---|---:|---:|---:|---:|",
    ]
    for row in metrics:
        if row["split"] == "test":
            wape = f"{row['wape'] * 100:.2f}%" if row["wape"] is not None else "tanımsız"
            lines.append(
                f"| {row['scope']} | {row['issuance_hour']}:00 | {row['method']} | "
                f"{row['n']} | {row['mae_liters']:.3f} | {row['rmse_liters']:.3f} | {wape} |"
            )
    lines += [
        "",
        f"Elde tutulan örnek sayısı: {inventory['retained_examples']}; "
        f"aday örnek: {inventory['candidate_examples']}.",
        "Dışlama nedenleri: "
        + json.dumps(inventory["excluded_by_reason"], ensure_ascii=False)
        + ".",
        "",
        "İki saatin karşılaştırması aynı hane/hedef günlerin kesişiminde ayrıca kaydedildi.",
        "Hane holdout modelleri ayrılan hanelerin hedefleriyle hiçbir dönemde eğitilmedi. "
        "Bu hanelerin tahmin anına kadar olan geçmiş tüketimi özellik olarak kullanılabilir.",
        "Hane kimliği, doluluk etiketi, anket ve hava bilgisi model özelliği değildir.",
        "Tahmin aralıkları üretilmedi; kapsama başarısı hesaplanmadı.",
        "",
        "Veri sınırlaması: upstream interpolasyon ve günlük minimum çıkarımı gelecekteki "
        "saatlerden etkilenebilir. Gerçek zamanlı ham tüketim/kaçak/saha başarısı çıkarılamaz.",
        "",
        "Dosyalar: `metrics.json`, `paired.json`, `folds.json`, `examples.parquet`, "
        "`predictions.parquet`, `exclusions.json`, `models/`, `manifest.json`.",
        "",
        "![Test MAE](test-mae.png)",
        "",
    ]
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")
