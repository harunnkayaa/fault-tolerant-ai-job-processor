# Fault-Tolerant AI Job Processor

Binlerce dokümanı bir AI modeliyle sınıflandıran / özetleyen / analiz eden; model servisi çöktüğünde,
rate limit'e takıldığında veya bir worker işlem ortasında öldüğünde **görev kaybetmeyen** bir backend.

> Bu proje 1 orkestratör + 3 Claude Code alt ajanının birbirleriyle mesajlaşarak yazdığı bir projedir.
> Yöntem için: [docs/MULTI_AGENT.md](docs/MULTI_AGENT.md). Ajanların ortak sözleşmesi: [CONTRACT.md](CONTRACT.md).
> Ajanlar arası mesaj kaydı: [.agents/board.md](.agents/board.md).

## Mimari

```
Client ──HTTP──► FastAPI (Idempotency-Key) ──INSERT──► PostgreSQL (jobs, job_attempts)  ◄── gerçek durum
                        │ XADD
                        ▼
                Redis Stream  jobs:stream  (consumer group "workers")
                   │                  │
              AI Worker 1        AI Worker 2  ──HTTP──► Mock LLM (hata/timeout/429 enjekte edilebilir) | Ollama
                   │                  │
     başarı → Postgres result   geçici hata → jobs:retry (ZSET, exponential backoff + jitter)
                                kalıcı hata / limit → jobs:dlq (Dead Letter stream)
     worker çökerse → XAUTOCLAIM ile başka worker sahiplenir
     API XADD'den önce çökerse → reconciler yeniden kuyruğa alır
```

| Katman | Teknoloji |
|---|---|
| Backend | Python 3.12, FastAPI |
| Kuyruk | Redis Streams (consumer groups, PEL, XAUTOCLAIM) |
| Veritabanı | PostgreSQL 16 |
| Model | Mock LLM servisi (varsayılan), isteğe bağlı Ollama (`LLM_BACKEND=ollama`) |
| Test | Pytest (65 birim + 13 entegrasyon), Locust |
| Altyapı | Docker Compose |
| Gözlemlenebilirlik | JSON loglar, Prometheus metrikleri (`/metrics`) |

## Çalıştırma

```bash
make up                 # postgres, redis, mock-llm, api, 2 worker
make test-unit          # dış servis gerektirmez
make test-integration   # çalışan yığına karşı
make experiments        # 6 deney → results/SUMMARY.md
make load               # Locust (headless)
make down
```

Host portları: API `18000`, Mock LLM `18100`, Postgres `15432`, Redis `16379`.

```bash
curl -X POST localhost:18000/jobs -H 'Idempotency-Key: doc-42' -H 'Content-Type: application/json' \
     -d '{"task_type":"summarize","document":"Quarterly revenue grew 12%..."}'
curl localhost:18000/stats
curl -X POST localhost:18100/admin/config -d '{"failure_rate":0.2}' -H 'Content-Type: application/json'
```

## Deney sonuçları (2026-12-07, MacBook, mock LLM, Docker Desktop)

| Deney | Hedef | Ölçülen | Sonuç |
|---|---|---|---|
| Aynı isteği 100 kez (eşzamanlı) gönder | Tek mantıksal görev | 1 satır, 1 XADD; 1×201 + 99×200 | ✅ |
| 1.000 görev gönder | Kayıp görev yok | 1000/1000 terminal durumda, 0 kayıp | ✅ |
| %20 yapay servis hatası | Geçici hatalardan otomatik kurtarma | 500/500 başarılı; deneme dağılımı 1:397, 2:79, 3:18, 4:5, 5:1 | ✅ |
| Worker'ı işlem sırasında `docker kill` | Bekleyen görev yeniden işlenir | Ölen worker'ın 4 bekleyen mesajı diğer worker'ca sahiplenildi; 300/300 başarılı | ✅ |
| Kalıcı hata | Retry sınırı sonrası DLQ | POISON: 20/20 DLQ (1 deneme); sürekli hata: 10/10 DLQ (3 deneme) | ✅ |
| 1 vs 2 worker | Throughput & p95 | 1w: 29.2 iş/s, p95 12.1 s → 2w: 59.3 iş/s, p95 3.1 s (×2.03) | ✅ |

Ayrıntılar: `results/*.json`. p95, `created_at → finished_at` (kuyrukta bekleme dahil) uçtan uca gecikmedir;
1 worker'da 300 iş aynı anda kuyruğa atıldığı için bekleme süresi p95'i büyütür.

## Garantiler ve sınırlılıklar (önemli)

**Bu sistem exactly-once processing garantisi vermez.** Verdiği garanti:

- **At-least-once teslimat:** Redis Streams PEL + XAUTOCLAIM + reconciler sayesinde kabul edilmiş bir iş kaybolmaz.
- **Idempotent durum geçişleri:** `UPDATE ... WHERE status <> 'succeeded'` gibi korumalar yüzünden yinelenen teslimat
  ikinci bir sonuç kaydı üretmez → sonuç kaydı açısından *etkin olarak bir kez* (effectively-once).

Exactly-once **olmamasının** somut sonuçları:

1. **LLM aynı iş için birden fazla çağrılabilir.** Worker LLM'den cevap alıp Postgres'e yazmadan çökerse iş yeniden işlenir.
   Ücretli bir API'de bu, maliyetin tekrarlanması demektir.
2. **Yavaş ama sağlıklı bir iş iki kez çalışabilir.** `CLAIM_IDLE_MS`, `LLM_TIMEOUT_S` + en uzun model gecikmesinden
   küçük ayarlanırsa başka bir worker işi "terk edilmiş" sanıp sahiplenir.
3. **DLQ'da yinelenen kayıt olabilir.** DLQ XADD'i Postgres commit'inden önce yapılır (kaybetmektense çoğaltmayı seçtik).
4. **Redis kalıcılığı:** `appendonly yes` ile bile fsync aralığında Redis çökerse son mesajlar kaybolabilir; reconciler
   `enqueued_at IS NULL` ve kayıp retry üyelerini Postgres'ten kurtarır ama `enqueued_at` dolu, mesajı kaybolmuş
   `queued` iş için ek bir tarama gerekir (bilinen boşluk).
5. **Idempotency anahtarı gövdeyi birebir karşılaştırır:** `max_attempts` alanını göndermemek ile varsayılan değeri açıkça
   göndermek farklı gövde sayılır → 409.

## Proje yapısı

```
app/common/     ortak sözleşme (orkestratör)      app/worker/   worker, retry, DLQ, recovery (worker-agent)
app/api/        FastAPI (api-agent)               app/llm/      LLM istemcileri (worker-agent)
app/mock_llm/   hata enjekte eden mock (worker)   scripts/      veri, reset, deneyler (infra-agent)
tests/unit      birim testler                     tests/integration  entegrasyon testleri (infra-agent)
.claude/agents/ yeniden kullanılabilir alt ajan tanımları
.agents/board.md ajanlar arası mesaj panosu
```
