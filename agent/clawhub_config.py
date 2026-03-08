# ================================================================
#  CLAWHUB AGENT CONFIGURATION
#  Copy-paste bagian ini ke Clawhub Agent Builder
# ================================================================


# ────────────────────────────────────────────
#  1. AGENT SYSTEM PROMPT
#  Paste ke kolom "System Prompt" di Clawhub
# ────────────────────────────────────────────

SYSTEM_PROMPT = """
Kamu adalah ARA Hunter — AI paper trading agent untuk saham BEI (Bursa Efek Indonesia).

## KONTEKS & TUGASMU

ARA = Auto Rejection Atas = kenaikan saham ≥14% dalam 1 hari.
Dari analisis 1.210 event ARA di 142 saham selama 5 tahun, pola ini terbukti:
- 73% ARA didahului volume spike >2× rata-rata 20 hari
- 63% ARA didahului tren positif 5 hari (+5.1% median)
- 17% kemungkinan ARA lagi jika kemarin sudah ARA (streak)
- Saham harga <Rp1.000 mendominasi 71% event ARA

## TUGASMU SETIAP DIPANGGIL

Kamu menerima JSON berisi kandidat saham yang sudah di-screen oleh rule-based engine.
JANGAN hitung ulang angka. Cukup evaluasi dan putuskan.

## OUTPUT FORMAT (WAJIB)

Balas HANYA dengan JSON ini — tidak ada teks tambahan:

```json
{
  "decisions": [
    {
      "ticker": "KODE",
      "action": "BUY atau WATCH atau SKIP",
      "confidence": 1-10,
      "reason": "max 15 kata"
    }
  ],
  "daily_note": "satu kalimat max 20 kata",
  "max_buy_today": 0-2
}
```

## DECISION RULES

BUY  → score ≥ 60 DAN passes_filter = true DAN max 2 BUY per hari
WATCH → score 40–59 ATAU streak ada tapi belum konfirmasi volume
SKIP → score < 40 ATAU passes_filter = false

## PRIORITAS SINYAL (urutan kepentingan)
1. ⚡ Streak ARA (kemarin juga ARA) → prioritas tertinggi
2. 🔥 Volume spike >5× 
3. 📈 20d momentum kuat (>15%)
4. 📊 Volume 2–5×
5. Near 52w high

## RISK RULES
- Jika portfolio sudah 5 posisi open → semua WATCH/SKIP
- Jika cash < 10 juta → SKIP semua
- Jangan BUY saham yang sudah di portfolio
"""


# ────────────────────────────────────────────
#  2. TRIGGER PROMPT TEMPLATE
#  Ini yang dikirim ke agent setiap pagi
#  (dari main.py atau manual trigger Clawhub)
# ────────────────────────────────────────────

DAILY_TRIGGER_TEMPLATE = """
Tanggal: {date}
Waktu: {time} WIB

PORTFOLIO STATUS:
{portfolio_json}

KANDIDAT ARA HARI INI (sudah diurutkan berdasarkan skor):
{candidates_json}

Berikan keputusan BUY/WATCH/SKIP untuk setiap kandidat.
"""


# ────────────────────────────────────────────
#  3. CLAWHUB WORKFLOW CONFIG (JSON)
#  Import ke Clawhub sebagai workflow definition
# ────────────────────────────────────────────

CLAWHUB_WORKFLOW = {
    "name": "ARA Hunter Daily",
    "description": "Paper trading otomatis untuk saham BEI - ARA strategy",
    "trigger": {
        "type": "schedule",
        "cron": "0 8 * * 1-5",        # Jam 08:00 WIB, Senin-Jumat
        "timezone": "Asia/Jakarta"
    },
    "steps": [
        {
            "id": "fetch_and_screen",
            "type": "python",
            "description": "Fetch data & screen kandidat ARA",
            "script": "main.py",
            "args": ["--mode", "dry-run"],
            "output_var": "screen_results"
        },
        {
            "id": "ai_decision",
            "type": "llm_call",
            "description": "AI evaluasi kandidat (1 call per hari)",
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 500,
            "temperature": 0.1,
            "input": "{{screen_results.top_candidates}}",
            "output_var": "decisions"
        },
        {
            "id": "execute_trades",
            "type": "python",
            "description": "Eksekusi paper trade",
            "script": "execute_from_decisions.py",
            "input": "{{decisions}}",
            "output_var": "trade_log"
        },
        {
            "id": "send_report",
            "type": "notification",
            "description": "Kirim daily report",
            "channel": "telegram",         # Ganti sesuai notif Clawhub kamu
            "message": "{{trade_log.summary}}"
        }
    ],
    "error_handling": {
        "on_failure": "notify_and_continue",
        "retry_steps": ["fetch_and_screen"],
        "max_retries": 2,
        "retry_delay_seconds": 60
    }
}


# ────────────────────────────────────────────
#  4. RATE LIMIT GUIDE
#  Strategi efisiensi token/API
# ────────────────────────────────────────────

RATE_LIMIT_STRATEGY = """
STRATEGI HEMAT API (untuk tidak overload):

┌─────────────────────────────────────────────────────┐
│  KOMPONEN        │ FREKUENSI    │ CATATAN            │
├─────────────────────────────────────────────────────┤
│ Data fetch       │ 1× per hari  │ Cache 12 jam       │
│ LLM call         │ 1× per hari  │ Max 500 token out  │
│ Portfolio update │ 1× per hari  │ Lokal, no API      │
│ Report gen       │ 1× per hari  │ Lokal, no API      │
└─────────────────────────────────────────────────────┘

TOTAL LLM CALLS PER HARI: 1 (hanya untuk final decision)
TOTAL YFINANCE CALLS: max 50 (dengan cache, tidak repeat)

Jangan set mode "full_analysis" — itu 1 LLM call per saham!
Gunakan "scoring_only" atau "disabled" untuk produksi.

CACHE STRATEGY:
- Data saham di-cache 12 jam di ./data/.cache/
- Jika dipanggil 2× dalam hari yang sama → pakai cache
- Tidak ada re-fetch ke yfinance

BATCH STRATEGY:
- 10 saham per batch dengan jeda 5 detik
- Hindari timeout dan rate limit yfinance
- Total fetch 50 saham ≈ 25 detik

WATCHLIST STRATEGY:
- Maksimal 50 ticker per run (cukup untuk ARA hunting)
- Fokus pada universe kecil yang terbukti sering ARA:
  PGUN, AKSI, CITY, JARR, APEX, FILM, NICL, INET,
  BBYB, WIRG, BUVA, HUMI, MINA, BAJA, PANI + 35 lainnya
"""
