# CONTRACT — ajanlar arası ortak sözleşme

Bu dosya ve `app/common/` paketi **orkestratörün** (ana Claude oturumu) sahipliğindedir.
Alt ajanlar burayı okur ama **değiştirmez**. Değişiklik gerekiyorsa `.agents/board.md`'ye
`[CONTRACT-CHANGE-REQUEST]` yazar ve `main`'e mesaj atar.

## 1. Dosya sahipliği (iki ajan aynı dosyaya asla yazmaz)

| Ajan | Sahip olduğu yollar |
|---|---|
| orchestrator | `app/common/**`, `CONTRACT.md`, `README.md`, `docs/**`, `.agents/**` (board'a herkes ekleme yapabilir) |
| api-agent | `app/api/**`, `tests/unit/test_api_*.py` |
| worker-agent | `app/worker/**`, `app/llm/**`, `app/mock_llm/**`, `tests/unit/test_worker_*.py`, `tests/unit/test_llm_*.py` |
| infra-agent | `Dockerfile`, `docker-compose.yml`, `Makefile`, `.dockerignore`, `pytest.ini`, `scripts/**`, `locustfile.py`, `tests/integration/**`, `tests/conftest.py`, `data/**`, `results/**` |

`requirements*.txt` orkestratörde; yeni paket gerekiyorsa board'a istek yaz.

## 2. Servisler ve portlar (docker compose servis adları)

| Servis | Komut | Container portu | Host portu |
|---|---|---|---|
| `postgres` | postgres:16-alpine, user/pass/db = `jobs` | 5432 | **15432** |
| `redis` | redis:7-alpine, `--appendonly yes` | 6379 | **16379** |
| `mock-llm` | `uvicorn app.mock_llm.main:app --host 0.0.0.0 --port 8100` | 8100 | **18100** |
| `api` | `uvicorn app.api.main:app --host 0.0.0.0 --port 8000` | 8000 | **18000** |
| `worker` (ölçeklenebilir: `--scale worker=2`) | `python -m app.worker.main` | metrics 9100 | yayınlanmaz |

Host'ta 8000/5432 başka projelerce kullanılıyor; bu yüzden host portları 1xxxx. `config.py` varsayılanları
host'tan çalıştırma içindir (localhost:15432 vb.); compose içinde env ile servis adları verilir
(`postgres:5432`, `redis:6379`, `http://mock-llm:8100`).
Compose proje adı: `ftjobs` (`name: ftjobs`). Kullanıcının diğer container'larına (smartapp-*, supabase_*, n8n_*) DOKUNMA.

Ortam değişkenleri: `app/common/config.py` içindeki `Settings` alanları (tek kaynak).

## 3. REST API (api-agent)

- `POST /jobs` — header `Idempotency-Key` (zorunlu, 1–200 karakter), body `JobCreate`.
  - Yeni → **201** + `JobOut`; aynı key + aynı body → **200** + mevcut `JobOut` (yeniden kuyruğa EKLENMEZ);
    aynı key + farklı body → **409**; header yok → **400**.
  - Akış: `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING RETURNING *` → yeni ise
    `XADD jobs:stream {job_id, reason:new}` → `UPDATE jobs SET enqueued_at=now()`.
  - `max_attempts` verilmezse `Settings.default_max_attempts`.
- `GET /jobs/{id}` → `JobOut` / 404
- `GET /jobs?status=&limit=50&offset=0` → `{"items":[JobOut], "total": int}`
- `GET /jobs/{id}/attempts` → `job_attempts` satırları listesi
- `GET /stats` → `{"jobs_by_status": {status: n}, "stream_length": n, "pending": n, "retry_scheduled": n, "dlq_length": n}`
- `POST /dlq/{id}/requeue` → dead_lettered işi `status='queued', attempts=0, last_error=NULL` yapar, `XADD reason=requeue`. Başka durumdaysa 409.
- `GET /healthz` → postgres + redis ping; `GET /metrics` → Prometheus.

## 4. Kuyruk semantiği (worker-agent)

Redis isimleri `app/common/streams.py`'de. Mesaj yalnızca `job_id` taşır; **durum Postgres'tedir.**

1. `XREADGROUP GROUP workers <WORKER_ID> COUNT n BLOCK 2000 STREAMS jobs:stream >`
2. Attempt başlat (atomik, tek SQL):
   `UPDATE jobs SET status='processing', attempts=attempts+1, worker_id=$w, started_at=COALESCE(started_at,now()), updated_at=now()
    WHERE id=$id AND status IN ('queued','retrying','processing') RETURNING attempts, max_attempts, ...`
   - Satır dönmezse (iş zaten `succeeded`/`dead_lettered`) → sadece `XACK` (yinelenen teslimat).
3. LLM çağrısı (`app/llm`): hatalar `TransientLLMError` (5xx, 429, timeout, bağlantı) veya `PermanentLLMError` (4xx≠429, geçersiz çıktı).
4. Sonuç:
   - **Başarı:** `UPDATE ... SET status='succeeded', result=$r, finished_at=now() WHERE id=$id AND status<>'succeeded'` + `job_attempts` satırı → `XACK`.
   - **Geçici hata & attempts < max_attempts:** `status='retrying', last_error` → `ZADD jobs:retry <due_ms> <job_id>`
     (backoff = min(max, base·2^(attempt-1)) + jitter) → `XACK`.
   - **Kalıcı hata veya attempts >= max_attempts:** `status='dead_lettered', finished_at=now()` → `XADD jobs:dlq DeadLetter` → `XACK`.
   - Her denemede `job_attempts`'a bir satır yazılır.
5. **Retry scheduler** (her worker'da bir döngü): vadesi gelen `jobs:retry` üyelerini al; `ZREM` 1 dönerse (yarışı kazanan) `XADD reason=retry`.
6. **Crash recovery:** periyodik `XAUTOCLAIM jobs:stream workers <WORKER_ID> <CLAIM_IDLE_MS> 0-0` → sahiplenilen mesajlar normal akıştan geçer (2. adım attempts'ı artırır, max'a ulaşan DLQ'ya gider).
7. **Reconciler:** `status='queued' AND enqueued_at IS NULL AND created_at < now()-RECONCILE_AFTER_S` olanları `FOR UPDATE SKIP LOCKED` ile seç, `XADD reason=reconcile`, `enqueued_at=now()`.
   **(v1.1, orchestrator)** Ayrıca `status='retrying' AND updated_at < now() - (RETRY_MAX_DELAY_MS + RECONCILE_AFTER_S·1000) ms`
   olup `ZSCORE jobs:retry <id>` boş dönenler de (Redis retry üyesini kaybetmiş) `XADD reason=reconcile` ile yeniden kuyruğa alınır
   ve `updated_at=now()` yapılır (aynı işin tekrar tekrar eklenmesini önler).
8. Graceful shutdown: SIGTERM'de yeni mesaj okumayı bırak, eldekileri bitir. SIGKILL'de ACK'lenmemiş mesaj PEL'de kalır → 6. adım kurtarır.

**Garanti:** at-least-once teslimat + idempotent durum geçişleri ⇒ *etkin olarak bir kez* sonuç kaydı.
Exactly-once **değildir**: LLM çağrısı bir işte birden fazla kez yapılabilir (README'de belgelenecek).

## 5. Mock LLM (worker-agent)

`POST /v1/generate` body `{"task_type": str, "document": str, "job_id": str}` →
200 `{"output": {...}, "model": "mock-1", "latency_ms": int}`.
Davranış env ile (ve runtime'da `POST /admin/config` ile) ayarlanır:
`MOCK_FAILURE_RATE` (503 oranı), `MOCK_RATE_LIMIT_RATE` (429 + `Retry-After`), `MOCK_TIMEOUT_RATE` (cevabı `LLM_TIMEOUT_S`'den uzun geciktir),
`MOCK_LATENCY_MS_MIN/MAX`, `MOCK_SEED`. Doküman `"POISON"` içerirse **her zaman 422** (kalıcı hata deneyi).
`GET /admin/config` mevcut ayarları döner, `GET /healthz`.

Çıktı şekli: classify → `{"label": str, "confidence": float}`; summarize → `{"summary": str}`;
analyze → `{"sentiment": str, "keywords": [str], "word_count": int}` (deterministik, doküman hash'ine göre).

## 6. Metrikler (Prometheus isimleri)

API: `api_jobs_created_total`, `api_jobs_deduplicated_total`, `api_request_latency_seconds` (histogram, label `route`).
Worker: `worker_jobs_processed_total{outcome}`, `worker_job_latency_seconds` (enqueue→bitiş, histogram),
`worker_llm_call_seconds`, `worker_retries_scheduled_total`, `worker_dead_lettered_total`, `worker_reclaimed_total`.

## 7. Testler

- `tests/unit/**` dış servis gerektirmez (`pytest tests/unit`).
- `tests/integration/**` çalışan compose yığını gerektirir; `@pytest.mark.integration`, `API_URL` env (varsayılan `http://localhost:18000`).
- Python import kökü proje kökü (`pytest.ini`: `pythonpath = .`).
