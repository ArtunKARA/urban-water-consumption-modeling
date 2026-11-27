# hihAigua: ilk UTC günlük tahmin deneyi

5 Kasım 2026. Gerçek açık arşivin iki ayrı su bileşeniyle **sınırlı çevrim dışı
F01 deneyi çalıştırıldı**. Bu, İSU saha sonucu, doğrulanmış İspanya yerel takvimi
veya gerçek zamanlı servis kanıtı değildir. Ana tezdeki Europe/Istanbul kararı
değişmedi. Kaynak ve genel veri hazırlığı bayrakları açılmadı; eğitim yetkisi
yalnız [bu deney protokolündeki](../research/experiments/hihaigua-utc-daily-v1.json)
`offline_reference_training_allowed=true` kapsamındadır.

## Veri ve zaman kuralı

Girdi, [litreli günlük sınırlar](hihaigua-unit-review.md) ile aynı manifestten
hazırlanmış hassas sayaç kayıtlarıdır. Koşum başında iki girdinin kaynak manifesti
eşitliği ve bütünlükleri denetlenir. Soğuk ve sıcak su ayrı modellerdir; toplam
hane tüketimi veya HVAC hacmiyle birleşim yapılmaz.

- Takvim: açıkça **epoch UTC**. GMT+1 / yerel takvim çelişkisi çözülmüş değildir.
- Hedef: ertesi UTC takvim gününün kayıtlı endeksten türetilen litre hacmi.
- Tahmin: önceki gün 18:00 ve 23:00; ayrı fit ve raporlar.
- Varsayımsal erişim: örnek zamanı + sabit **0 veya 15 dakika**, tahmin/eğitim
  anından **kesin olarak önce** olmalı. Eşit zamanlı kayıt kullanılmaz.
- Gerçek 2026 arşiv alımı ayrı metadata olarak korunur; model girdisi yapılmaz.
  Varsayımsal gecikme tarihsel cihaz geliş zamanı veya geriye dönük düzeltme
  davranışının ölçümü değildir.

Son 28 tamamlanmış gün içindeki erişilebilir tek değerli hedeflerden en az 14'ü
gereklidir. Son tamamlanmış gün, yedi gün önceki hedef, 7/28 günlük özetler,
erişilebilir örnek sayıları ve takvim özellikleri üretilir. Eksik gecikmeli özellik
null kalır; model matrisinde NaN olarak taşınır. Hane kimliği öğrenme özelliği değildir.

Gün içi veri, gün başı sınırından **tahmin anında erişilebilir son örneğe** kadar
kayıtlı artışın alt/üst sınırıdır. Sınırı çevreleyen gelecek örnek kullanılamaz.
Son örnekten tahmin saatine tüketim uydurulmaz; geçen süre ve örnek yaşı ayrıca
verilir. Eksik endeks, gözlenen düşüş veya saat çelişkisinde gün içi değerler null
olur. Örnekleme boşluğu ayrıca sayılır; otomatik sıfır veya kaçak etiketi değildir.

## Eğitim ve değerlendirme

İlk tanılama dönemi Eylül–Ekim, test dönemi Kasım–Aralık 2025'tir.
İlk fit **31 Ağustos 00:00 UTC**, test fit'i **31 Ekim 00:00 UTC** yapılmış gibi
kurulur. Bu zamanlar, ilk hedef günlerinin önceki akşamındaki tahminlerinden
öncedir. Fit anına kadar erişilemeyen etiketler eğitimden çıkarılır. Test fit'i
geçmiş doğrulama döneminden erişilebilir etiketleri kullanabilir; Kasım/Aralık
test hedeflerini kullanmaz. Aralıkta yeniden eğitim yapılmaz.

İlk geliştirme koşumunda fit başlangıcının hedef günü gece yarısına konması,
ilk tahmin anından sonra eğitim yaratıyordu. Sonuçlar yorumlanmadan denetimde
yakalandı; o koşum `erratum.json` ile geçersiz tutuldu. Düzeltme ve raporlama
kontrollerinden sonraki iki geçerli koşumun tahmin Parquet hash'leri aynıdır.
Hiperparametreler test sonuçlarına göre seçilmedi. Test artık tüketilmiştir;
sonraki değişiklikler aynı testte bağımsız doğrulama iddiası taşıyamaz.

Üç yöntem sabittir:

1. Yedi gün önceki erişilebilir tek değer; yoksa geçmiş ortalamasına açık fallback.
2. Yalnız geçmiş ve takvim kullanan HistGradientBoostingRegressor.
3. Aynı özellikler + gün içi kayıtlı artış sınırları.

İki öğrenilmiş yöntem Poisson kaybı, 100 iterasyon, 15 yaprak ve sabit tohum
kullanır. Gizli rastgele doğrulama yaratmamak için early stopping kapalıdır.
Doğrulama dönemi tanı içindir; parametre araması yapılmadı.

Zaman deneyinde aynı hanelerin geleceği değerlendirilir. Ayrı hane deneyinde
**H08 ve H09 bütün fitlerden çıkarılır**; yalnız tahmin anında erişilebilir
kendi geçmişleri özellik olarak kullanılabilir. Bu, 10 hanelik verinin İSU
nüfusunu temsil ettiğini göstermez.

Eğitim yalnız kayıtlı tek değerli hedefleri kullanır; aralıklı hedeflerin ortalaması
alınmaz. Tahmin üretimi gelecekteki hedef türüne bakılarak filtrelenmez.
Çözümsüz günlere de geçmiş yeterliyse tahmin üretilir. MAE/RMSE/WAPE yalnız
tek değerli hedef alt kümesinde hesaplanır. Sıfır WAPE paydasında sonuç null'dır.
Aralıklı hedeflerde mutlak hatanın mümkün alt/üst zarfları raporlanır; bunlar
model tahmin aralığı, kalibrasyon sınırı veya gerçek hata dağılımı değildir.

## Gerçek koşum sonuçları

26.556 özellik örneği, 2.644 geçmiş-yetersizliği kaydı ve 31.728 yöntem/kapsam
tahmini kaydedildi. Saatler, gecikmeler, yöntemler ve kapsamlar aynı hane/hedefi
tekrarlayabilir; bunlar bağımsız hane sayıları değildir. Koşumda **64 model
dosyası ve toplam 78 hash'li dosya** var.

Aşağıdaki MAE değerleri sıfır gecikme varsayımındaki zaman testinin **kayıtlı
tek değerli hedef alt kümesidir**. Soğuk suda n=534, sıcak suda n=554; her saatte
aynı hane/hedef günler karşılaştırıldı.

| Bileşen | Haftalık/geçmiş tabanı | Yalnız geçmiş | Gün içi ekli 18:00 | Gün içi ekli 23:00 |
|---|---:|---:|---:|---:|
| Soğuk su | 64,81 L | 50,00 L | 47,73 L | 46,28 L |
| Sıcak su | 49,36 L | 38,70 L | 38,84 L | 37,85 L |

23:00 gün içi modelinin basit tabana göre farkı soğukta %28,59, sıcakta %23,33
daha düşük MAE'dir. **Yalnız geçmiş modeline göre ek fark** ise sırasıyla
%7,44 ve %2,20'dir. Toplam iyileşme gün içi verinin tek başına katkısı sayılmaz.

15 dakika varsayımındaki 23:00 MAE soğukta 45,68 L, sıcakta 37,72 L çıktı.
Gecikmeli senaryonun bu koşumda biraz iyi görünmesi, gecikmenin faydalı olduğuna
kanıt değildir; iki varsayım ayrı tanısal sonuçlardır.

Eğitime girmeyen iki hanede, sıfır gecikmede 23:00 sonucu:

| Bileşen | Tek-değer n | Yalnız geçmiş | Gün içi ekli |
|---|---:|---:|---:|
| Soğuk su | 107 | 58,87 L | 53,47 L |
| Sıcak su | 113 | 31,38 L | 31,47 L |

Sıcak su hane deneyinde gün içi eklemek küçük bir kötüleşme verdi. 18:00 sıcak
su zaman deneyinde de gün içi model yalnız geçmişten biraz kötüydü.
"Gün içi veri her durumda daha iyi" sonucu çıkarılmadı.

Her bileşenin 610 olası test hane-gününden 575'ine tahmin üretildi. **H01'in
Kasım ayındaki 30 günü ve Aralık ayındaki ilk 5 günü**, geçmiş tek-değerli gün
yetersizliği nedeniyle kapsam dışında kaldı. 575 tahminin soğukta 31'i, sıcakta
11'i aralıklı hedef; her bileşende 10'u çözümsüz hedeftir. Geçmiş yeterliliği ve
tek-değer seçimi gece tüketimi/kapsama yanlılığı yaratabilir; kapsam ve hata birlikte okunmalı.

## Dosyalar ve tekrar çalıştırma

```powershell
.\.venv\Scripts\python.exe scripts/run_hihaigua_forecast.py
```

Yeni koşum `var/experiments/hihaigua-utc-daily-v1/<run-id>/` altında oluşturulur;
eski koşuma yazılmaz. `latest.json` yalnız tamamlanmış ve doğrulanmış koşuma geçer.
Girdiler değişirse kaynak/günlük/litre hazırlığı önce yenilenmelidir.
Eğitimden önce her sayaç akışının protokoldeki UTC günleri kontrol edilir.
Günlük tabloda eksik satır varsa hata, akışı ve ilk eksik günü gösterir.
Tüketimi belirlenemeyen gün günlük tabloda `unresolved` durumuyla yer alır.

- [Protokol](../research/experiments/hihaigua-utc-daily-v1.json).
- [Koşum manifesti](../research/experiments/results/hihaigua-utc-daily-v1.json).
- [Notebook](../notebooks/07_hihaigua_utc_forecast.ipynb).
- `counter_forecast.py`: kaynaktan bağımsız as-of özellik, fit seçimi ve hata zarfı.
- `counter_io.py`: günlük inceleme ile paylaşılan hassas sayaç okuyucusu.
- `counter_benchmark.py`: kaynak bağlama, fit, tahmin, raporlama ve koşum doğrulama.
- `metrics.json`, `paired.json`, `households.json`: ayrı genel/saat/hane sonuçları.
- `coverage.json`, `exclusions.json`: hane/ay bazında adaylar ve kapsam dışı kayıtlar.
- `fits.json`: eğitim başlangıcı, haneler, satır sayısı ve son etiket erişim anı.
- Model bundle'ları: estimator, özellik sırası, fit kimliği ve protokol hash'i.

`verify_run()` dosya hash'leri yanında özellik/fit/etiket zamanlarını, eğitimden
ayrılmış haneleri, model dosyalarını ve örnek kimliklerini denetler. Joblib
dosyaları doğrulama sırasında yüklenmez. Yalnız güvenilen yerel model dosyaları
çalıştırılmalıdır. Bağımlılık kilidi, Python/kütüphane sürümleri ve kod hash'leri
manifestte saklanır.

İlk deney teslimatında 354 test geçti, atlanan test yok. Sentetik kontrollü sınamalar;
tahmin anındaki eşit zaman sınırını, gelecek kayıt değişikliklerini, belirsiz
hedefin tahmini filtrelememesini, gecikmiş etiketi, gece yarısı fit hatasını,
holdout ayrımını ve checksum değiştirilse bile geçersiz fit metadata'sını sınar.
Gerçek arşiv sonucu bu mekanik testlerden ayrı raporlanır.
Notebook'un dört kod hücresi de hatasız yürütüldü; grafik görsel olarak kontrol
edildi. Kod/bağımlılık hash'leri, 29.200 adayın kapsam muhasebesi ve koşum
doğrulaması [ayrı doğrulama kaydında](../research/experiments/results/hihaigua-utc-daily-validation.v1.json).

Sonraki [derin denetim](hihaigua-forecast-audit.md), 64 modeli yeniden yükleyip
tahmin eşitliğini, ham kayıttan özellik üretimini ve hane bazındaki hata farklarını
ayrıca sınar. Özgün koşum ve skorlar korunur.
