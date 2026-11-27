# İlk Veri Teslimi ve Tek Komut Rapor Sözleşmesi (T1)

26 Kasım 2026 · Çalışan arayüz sözleşmesi (`uw deliver` · `urban-water.delivery-report.v1`)

Bu belge, ilk saha veya sentetik veri tesliminden tüketim, kalite, F01 ertesi gün tahmini ve ek veri kapsamı raporunun üretilmesine kadar olan girdi alanlarını, dönüşüm kurallarını, tek komut imzasını ve çıktı sözleşmesini sabitler. Tasarım gerekçesi [veri geçiş planındaki](research-data-bootstrap.md) “İlk saha tesliminin provası” bölümüne dayanır.

---

## 1. Girdi Alanları ve Kaynak Eşlemesi

### 1.1. Kayıt ve Kurulum (`examples/sources/registry.json` — `urban-water.registry.v1`)

Her kurulum kaydı yalnızca kodlanmış anonim kimlikleri ve geçerlilik aralığını taşır; gerçek abone adı, telefon, adres veya TC kimlik numarası kabul edilmez:

| Alan | Tür / Kural | Açıklama |
|---|---|---|
| `household_code` | `^[A-Za-z0-9_-]{1,80}$` | Anonim araştırma hane kodu |
| `meter_code` | `^[A-Za-z0-9_-]{1,80}$` | Anonim sayaç kodu |
| `stream_code` | `^[A-Za-z0-9_-]{1,80}$` | Ölçüm akış kodu (`Measurement.stream_code` ile eşleşir) |
| `kind` | `"pulse" \| "interval" \| "index"` | Akışın ölçüm türü |
| `valid_from` | Offsetli ISO-8601 (`AwareDatetime`) | Kurulum ve akış geçerlilik başlangıcı (dahil) |
| `valid_to` | `AwareDatetime \| null` | Geçerlilik bitişi (hariç); `null` hâlâ geçerli |
| `liters_per_pulse` | Pozitif kesin `Decimal` (yalnız `kind == "pulse"`) | Darbe başına litre katsayısı (`interval`/`index` için `null`) |

### 1.2. Kaynak Yapılandırması (`configs/sources/*.toml` — `SourceSpec`)

Kaynak eşlemesi TOML yapılandırmasından seçilir; şifre/token ortam değişkeninden alınır ve veritabanı snapshot'ına yazılmaz:

- `namespace`: Sağlayıcı/veri seti olay kimlik alanı (`^[A-Za-z0-9_-]{1,64}$`; dosya ve HTTP aynı olayları taşıyorsa aynı kalır; `"legacy"` yalnızca `synthetic` için ayrılmıştır).
- `family`: `"meter_measurements"`
- `data_kind`: `"synthetic" | "public_research" | "institutional"` (çalışma ortamı `UW_ENV` ile bire bir eşleşmelidir; `"production"` reddedilir).
- `reader`: `"local_file_v1"` (`path` veya `path_env`) ya da `"http_file_v1"` (`url_env`, isteğe bağlı `token_env`).
- `normalizer`: `"measurement_jsonl_v1"`, `"mapped_csv_v1"` veya `"aalborg_daily_v1"`.
- `fields` ve `constants`: Kaynak sütun adlarının veya sabitlerinin ortak ölçüm alanlarına eşlemesi (`stream_code`, `event_id`, `kind`, `occurred_at`, `received_at`, `value`, `unit` zorunlu; `revision`, `interval_start` isteğe bağlı).
- `delimiter`: CSV ayırıcısı (varsayılan `","`).
- `receipt_basis`: `"source_receipt"` (teslimat / erişim zamanı izi mevcut) veya `"research_archive_import"`.
- `value_semantics`: `"as_delivered"` veya `"upstream_processed_volume"`.

### 1.3. Kanonik Ölçüm (`packages/contracts/` — `Measurement` / `ResearchMeasurement`)

- `schema_version`: `synthetic` ortamında `"synthetic.measurement.v1"`, `public_research` veya `institutional` ortamında `"urban-water.measurement.v1"`.
- `stream_code`, `event_id` (çekirdekte `src:<sha256(namespace + "\0" + event_id)>` biçiminde nitelenir), `revision` (1'den başlayan tam sayı; önceki sürümün yerine geçer, üzerine eklemez), `kind`, `occurred_at` (offsetli), `interval_start` (yalnız `interval` için ve `< occurred_at`), `received_at` (`>= occurred_at`), `value` (`Decimal >= 0`), `unit` (`"pulse" | "L" | "m3"`).

### 1.4. Ölçüm Türüne Göre Dönüşüm ve Atama Kuralları

1. **`pulse`:** `unit == "pulse"` ve `value` tam sayı olmalıdır. `occurred_at` anını kapsayan job'a pinlenmiş `stream_configuration.liters_per_pulse` ile çarpılarak litreye çevrilir.
2. **`interval`:** `unit` değeri `"L"` (`* 1`) veya `"m3"` (`* 1000`) olmalıdır. `[interval_start, occurred_at)` aralığının tek kurulum/üyelik ve tek saatlik/günlük özet kovası içinde kalması gerekir; kovayı aşan aralıklar atanamayan hacme (`unallocated_liters`) ve `diagnostics.cross_bucket_interval` sayacına yazılır, hanelere bölünmez.
3. **`index`:** Kümülatif sayaç okumasıdır (`unit` değeri `"L"` veya `"m3"`). İlk okuma referans alındığından `diagnostics.index_without_previous` olarak izlenir; ardışık okumalar `[prior.occurred_at, current.occurred_at)` aralığında `current.liters - prior.liters` farkıyla işlenir. Negatif farktan uydurma tüketim üretilmez (`diagnostics.negative_index_delta`).

---

## 2. Yapısal Hata ile Satır Kalite Sorunu Ayrımı

- **Tüm teslimatı durduran yapısal hatalar (fail-closed):** Bilinmeyen eşleme/normalizer, eksik CSV sütunu veya yinelenen başlık, ortam (`UW_ENV` vs `data_kind`) uyuşmazlığı, sabitlenmiş SHA-256 uyuşmazlığı, boş kaynak, aynı `(stream_id, event_id, revision)` için içerik çatışması, kesintili `revision` geçmişi veya çakışan aralıklar tüm kaynak yayınını durdurur. İş `failed` durumuna geçer ve tamamlanmış teslimat raporu (`report.json`) yazılmaz.
- **Tek satıra ait kalite sorunları:** `invalid_contract`, `unknown_stream`, `stream_kind_mismatch`, `outside_stream_configuration` ve `volume_out_of_range` hataları tekil satırı `quality_issue(source_id, row_no, code)` tablosuna ayırır (`locator: "source:<source_id>:row:<row_no>"`). Geçerli satırlar yayınlanmaya devam eder; eksik değer sıfıra çevrilmez.
- **İletim sürekliliği:** Beklenen gönderim sıklığı sözleşmede/teslimde tanımlı olmadıkça `coverage_status` değeri `"unknown"` olarak kalır ve `transmission_continuity.reason = "expected_transmission_frequency_not_declared"` bildirilir; eksik ölçüm sıfır tüketim veya cihaz arızası sayılmaz.

---

## 3. Tek Komut İmzası (`uw deliver`)

```powershell
.\.venv\Scripts\uw.exe [--env-file <dosya>] deliver [kaynak_adi] `
  --config <sources.toml> `
  [--registry <registry.json>] `
  [--output-dir <rapor_dizini>] `
  [--target-day <YYYY-AA-GG>] `
  [--protocol <protocol.toml>] `
  [--no-forecast] `
  [--household-context <hane_baglami.json>] `
  [--regional-total <bolge_toplami.json>] `
  [--meter-error-curve <sayac_egrisi.json>]
```

- `kaynak_adi` varsayılan olarak `"meter_readings"` değerini alır.
- Komut sırayla: (1) ileri yönlü migration (`migrate`), (2) varsa açık kurulum kaydı (`register_file`), (3) kaynak kabulü (`collect`), (4) **yalnız bu teslime ait `source_id` için** fenced worker yürütmesi (`work_source`), (5) `source.state == 'published'` ve `job.state == 'succeeded'` doğrulaması, (6) saatlik ve günlük özet + dondurulmuş snapshot (`freeze` + `verify_dataset`), (7) varsa F01 saha tahmini ve ek dosya kapsam değerlendirmesi, (8) atomik rapor yazımı adımlarını yürütür.
- Paylaşılan kuyrukta başka bir kaynak işinin tamamlanması bu teslimi tamamlanmış göstermez; yarım kalan koşum tamamlanmış rapor yayınlamaz.

---

## 4. Çıktı Sözleşmesi (`urban-water.delivery-report.v1`)

Komut `--output-dir` altında (varsayılan `<storage_root>/deliveries`) `<run_id>/report.json`, `<run_id>/report.md` oluşturur, `latest.json` işaretçisini atomik olarak günceller ve stdout'a JSON özetini yazar.

### Temel Alanlar

```json
{
  "format": "urban-water.delivery-report.v1",
  "run_id": "<uuid>",
  "generated_at": "<ISO-8601 UTC>",
  "elapsed_seconds": 0.42,
  "status": "ready | partial | insufficient_data",
  "environment": "synthetic | public_research | institutional",
  "study_code": "<string>",
  "cohort_code": "<string>",
  "timezone": "Europe/Istanbul",
  "code_sha256": "<sha256>",
  "summary_tr": "<Kısa Türkçe özet>",
  "report_path": "<.../report.json>",
  "markdown_report_path": "<.../report.md>",
  "delivery_scope": {
    "source_id": "<uuid>",
    "source_name": "meter_readings",
    "source_sha256": "<sha256>",
    "byte_size": 1234,
    "duplicate_delivery": false,
    "job_id": "<uuid>",
    "job_state": "succeeded",
    "contract_version": "synthetic.measurement.v1 | urban-water.measurement.v1",
    "parser_version": "mapped-csv/1 | measurement-jsonl/1 | synthetic-jsonl/1",
    "namespace": "<string>",
    "mapping_sha256": "<options_sha256>",
    "normalizer_options": {},
    "receipt_basis": "source_receipt | research_archive_import",
    "value_semantics": "as_delivered | upstream_processed_volume",
    "input_rows": 0,
    "accepted_rows": 0,
    "newly_published_measurements": 0,
    "quarantined_rows": 0,
    "quarantine_by_code": {},
    "quarantine_issues": [
      {
        "source_id": "<uuid>",
        "row_no": 1,
        "code": "unknown_stream",
        "locator": "source:<uuid>:row:1"
      }
    ],
    "period": {
      "min_interval_start": "<ISO-8601 | null>",
      "min_occurred_at": "<ISO-8601 | null>",
      "max_occurred_at": "<ISO-8601 | null>",
      "min_received_at": "<ISO-8601 | null>",
      "max_received_at": "<ISO-8601 | null>"
    },
    "matched_streams": [],
    "matched_meters": [],
    "matched_households": []
  },
  "cohort_scope": {
    "dataset_ids": { "day": "<uuid>", "hour": "<uuid>" },
    "dataset_paths": { "day": "<.../observed_volume.parquet>", "hour": "<.../observed_volume.parquet>" },
    "datasets_verified": true,
    "period": { "start": "<ISO-8601 | null>", "end": "<ISO-8601 | null>", "local_days": [] },
    "population": {
      "registered_households": 0,
      "registered_meters": 0,
      "registered_streams": 0,
      "matched_meters": 0,
      "matched_households": 0,
      "represented_households": 0,
      "input_observations": 0
    },
    "observed_liters": "0",
    "unallocated_liters": "0",
    "diagnostics": {},
    "transmission_continuity": {
      "coverage_status": "unknown",
      "expected_frequency": null,
      "reason": "expected_transmission_frequency_not_declared"
    },
    "daily_household_totals": [
      {
        "household_code": "H-IST-01",
        "local_date": "2026-03-01",
        "start": "<ISO-8601>",
        "end": "<ISO-8601>",
        "observed_liters": "26.00",
        "observations": 3,
        "coverage_status": "unknown"
      }
    ],
    "hourly_summary": {
      "bucket_count": 0,
      "observed_liters": "0",
      "unallocated_liters": "0"
    }
  },
  "forecast_report": {
    "status": "ready | partial | insufficient_data | not_requested | model_error",
    "reason_codes": [],
    "target_day": "YYYY-MM-DD | null",
    "timezone": "Europe/Istanbul",
    "protocol_id": "field-daily-v1 | null",
    "protocol_sha256": "<sha256 | null>",
    "dataset_id": "<hourly_dataset_id>",
    "model_version": "<string | null>",
    "issuance_hours": [18, 23],
    "predictions": [
      {
        "prediction_id": "<string>",
        "household_code": "H-IST-01",
        "target_day": "2026-02-14",
        "issuance_hour": 18,
        "as_of": "2026-02-13T18:00:00+03:00",
        "method": "seasonal_naive | history_only | history_plus_intraday",
        "predicted_liters": 120.5,
        "latest_feature_available_at": "2026-02-13T17:05:00+03:00",
        "features_sha256": "<sha256>",
        "training_examples_n": 30,
        "purged_examples_n": 3,
        "actual_liters": null,
        "absolute_error_liters": null,
        "originally_issued_run_id": "<run_id>"
      }
    ],
    "exclusions": [
      {
        "household_code": "H-IST-04",
        "target_day": "2026-02-14",
        "issuance_hour": 18,
        "reason": "history_grid_incomplete",
        "detail": "available_complete_history_days=9, required_lookback_days=28"
      }
    ],
    "evaluation": {
      "status": "pending_actual_target | evaluated | not_applicable",
      "evaluated_predictions_n": 0,
      "by_hour_and_method": [],
      "paired_18_vs_23": []
    }
  },
  "supplemental_analyses": {
    "household_context": {
      "depends_on": "survey_responses / institutional_profiles",
      "enables": ["P01", "F01_context"],
      "status": "not_provided | ready | partial | insufficient_data | invalid",
      "matched_households_count": 0,
      "matched_household_codes": [],
      "unmatched_household_codes": [],
      "total_records": 0,
      "period": { "start": null, "end": null },
      "file_sha256": null
    },
    "regional_total": {
      "depends_on": "area_consumption",
      "enables": ["F03"],
      "status": "not_provided | ready | partial | insufficient_data | invalid",
      "matched_areas_count": 0,
      "matched_area_ids": [],
      "overlapping_periods_count": 0,
      "total_records": 0,
      "period": { "start": null, "end": null },
      "total_regional_liters": null,
      "file_sha256": null
    },
    "meter_error_curve": {
      "depends_on": "meter_error_curves",
      "enables": ["E01"],
      "status": "not_provided | ready | partial | insufficient_data | invalid",
      "matched_meters_count": 0,
      "matched_meter_codes": [],
      "matched_curve_ids": [],
      "total_curves": 0,
      "period": { "start": null, "end": null },
      "file_sha256": null
    }
  }
}
```
