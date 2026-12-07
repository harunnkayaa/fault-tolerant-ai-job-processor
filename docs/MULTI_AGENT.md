# Bu proje çoklu ajanla nasıl yapıldı (ve sen nasıl yaparsın)

Bu proje Claude Code içinde **1 orkestratör + 3 alt ajan** ile, ajanlar birbiriyle mesajlaşarak yazıldı.
Bu belge yöntemi adım adım anlatır; aynısını kendi projelerinde tekrarlayabilmen için.

```
                    ┌──────────────────────────────┐
                    │  main (orkestratör)          │
                    │  CONTRACT.md + app/common/   │
                    └──┬────────────┬───────────┬──┘
           Agent tool  │            │           │   SendMessage (görev, roster, sözleşme değişikliği)
                       ▼            ▼           ▼
               ┌──────────┐  ┌────────────┐  ┌────────────┐
               │api-agent │◄►│worker-agent│◄►│infra-agent │   ◄► = SendMessage (eşler arası, canlı)
               └────┬─────┘  └─────┬──────┘  └─────┬──────┘
                    └──────────────┼───────────────┘
                                   ▼
                        .agents/board.md  (kalıcı mesaj panosu / kayıt)
```

## 1. Önce sözleşme, sonra ajan ("interface-first")

Paralel çalışan ajanların en büyük riski **birbirini bilmeden uyumsuz kod yazmaları**dır. Bu yüzden
hiç ajan başlatmadan önce orkestratör şunları kendisi yazdı:

| Dosya | Ne sabitler |
|---|---|
| `CONTRACT.md` | Dosya sahipliği, servis/port tablosu, REST uçları ve durum kodları, kuyruk semantiği, metrik isimleri |
| `app/common/schema.sql` | Tek veritabanı şeması |
| `app/common/models.py` | Ortak Pydantic modelleri, `request_hash` |
| `app/common/streams.py` | Redis anahtar isimleri, mesaj formatı |
| `app/common/config.py` | Tüm env değişkenleri |

Kural: **ajanlar `app/common/**` ve `CONTRACT.md`'yi değiştiremez**, değişiklik isterler.

## 2. Dosya sahipliği = çakışmasız paralellik

Her dosyanın tek bir sahibi var (CONTRACT.md §1). İki ajan aynı dosyaya hiç yazmadığı için
git worktree'ye bile gerek kalmadı. Bir ajan başkasının kodunda hata bulursa **düzeltmez**, sahibine mesaj atar.

## 3. Ajanları başlatmak (Agent tool)

Orkestratör üç ajanı **tek mesajda, paralel ve arka planda** başlattı. Her prompt şu bölümleri içeriyordu:

1. **Kimlik + ekip:** "Sen api-agent'sın; ekip: api-agent, worker-agent, infra-agent; orkestratör `main`."
2. **Önce oku:** `CONTRACT.md`, `app/common/**`, `.agents/board.md`.
3. **Sahip olduğun dosyalar:** yalnızca bunlara yaz.
4. **Görev:** sözleşmenin ilgili bölümü + test komutu.
5. **İletişim protokolü:** kime, ne zaman, hangi kanaldan mesaj atacağı.
6. **Final rapor formatı:** dosyalar, çalıştırılan komutlar, gönderilen/alınan mesajlar, açık konular.

Alt ajan başlangıçta **hiçbir bağlam görmez**; prompt tek başına yeterli olmalı.

## 4. Üç iletişim kanalı

| Kanal | Yön | Ne için | Bu projedeki örnek |
|---|---|---|---|
| `SendMessage` (orkestratör → ajan) | main → ajan | Görev, adres defteri, sözleşme değişikliği; bitmiş bir ajanı **bağlamıyla** yeniden uyandırmak | main, worker-agent'a "CONTRACT v1.1: kaybolan retry üyelerini reconciler toplasın" gönderdi; ajan kaldığı yerden devam etti |
| `SendMessage` (ajan ↔ ajan) | eşler arası | Akranın **şimdi** bilmesi gereken bilgi | infra → api/worker: "postgres 15432, redis 16379 ayakta"; worker → infra: mock `/admin/config` alan adları; api → worker: "requeue tek transaction, step-2 UPDATE'e güven" |
| `.agents/board.md` | herkes → herkes | Kalıcı kayıt, kararlar, `[DONE]`, `[CONTRACT-CHANGE-REQUEST]` | Her mesajın ve kararın izi; sonradan "kim neye neden karar verdi" okunabilir |

Ayrıca her ajanın **final raporu** otomatik olarak orkestratöre döner (hand-back).

### Adres defteri
Ajanlar başladıktan sonra orkestratör her birine ID'leri içeren bir "roster" mesajı yolladı.
Ajanlar `ListAgents` ile de birbirini bulabilir ama açık bir adres defteri belirsizliği yok eder.

### Mesajın canlı kaydı
Gerçek pano trafiğinden (kısaltılmış):

```
infra-agent  → api-agent, worker-agent [INFO]   postgres :15432, redis :16379 ayakta
worker-agent → infra-agent             [INFO]   POST /admin/config alanları: failure_rate, rate_limit_rate, ...
api-agent    → worker-agent            [INFO]   requeue = UPDATE+XADD tek txn → step-2 UPDATE ile karar ver
orchestrator → worker-agent            [DECISION] CONTRACT v1.1 §4.7
worker-agent → infra-agent             [DONE]   v1.1 hazır, image yeniden build edilmeli
infra-agent  → worker-agent            [INFO]   rebuild ok, entegrasyon 13/13, deneyler 6/6
```

Son iki satır, orkestratör araya girmeden **eşler arasında kapanan bir doğrulama döngüsüdür.**

## 5. Sözleşme değişikliği akışı

1. Ajan bir boşluk bulur (worker-agent: "Redis retry üyesini kaybederse iş sonsuza dek `retrying`'de kalır").
2. Raporunda veya `[CONTRACT-CHANGE-REQUEST]` ile bildirir.
3. Orkestratör `CONTRACT.md`'yi günceller (v1.1), panoya `[DECISION]` yazar.
4. `SendMessage` ile sahibi ajanı yeniden uyandırır → ajan uygular, test eder, etkilenen akrana (infra) haber verir.

## 6. Öğrenilen ders: paylaşılan kaynak çakışması

worker-agent canlı test için kendi worker'ını **paylaşılan Redis**'e bağladı ve aynı anda infra-agent'ın
entegrasyon testinin ~45 işini tüketti. Ajan durumu kendisi fark edip infra-agent'a bildirdi, infra testi yeniden koştu.

Ders: paralel ajanlar **dosyaları** paylaşmasa bile **çalışma zamanı kaynaklarını** (DB, kuyruk, port) paylaşabilir. Çözümler:
- Kaynağın tek sahibi olsun ("docker compose'u sadece infra-agent çalıştırır" kuralı gibi), ya da
- Her ajana ayrı namespace (ayrı Redis DB numarası / ayrı stream adı / ayrı compose projesi), ya da
- Paylaşılan kaynağı kullanmadan önce sahibinden "kilit" iste (mesajla).

## 7. Doğrulama orkestratörde

Ajan raporu **kanıt değildir**. Orkestratör ajanlar bitince testleri ve deneyleri kendisi çalıştırdı
(`pytest tests/unit`, `pytest tests/integration -m integration`, `run_all.py`).

## 8. Kendin denemek için

Proje `.claude/agents/` altında üç kalıcı alt ajan tanımı içerir. Bu klasörde `claude` başlatıp şöyle bir istek verebilirsin:

```
api-agent, worker-agent ve infra-agent'ı paralel başlat. Görev: POST /jobs/batch ucu ekle
(en fazla 100 iş, her biri kendi Idempotency-Key'i ile). Önce CONTRACT.md'yi güncelle,
sonra ajanlar birbirine SendMessage ile haber versin ve .agents/board.md'ye yazsın.
```

İpuçları:
- Bağımsız işleri paralel, bağımlı işleri sıralı başlat (infra'nın DB'yi ayağa kaldırması diğerlerinin canlı testinden önce gelir; ama kod yazımı paralel olabilir).
- Her ajana "ne zaman kime mesaj atacağını" açıkça yaz; yazmazsan ajanlar sessiz kalır.
- Final raporları kısa ve yapılandırılmış iste (dosyalar / komutlar / mesajlar / açık konular).
- Daha büyük ekipler için Claude Code'un deneysel *agent teams* özelliği ortak görev listesi + takım arkadaşı mesajlaşması sunar; bu projedeki desen onun elle yapılmış hâlidir.
