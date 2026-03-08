# 🚀 ARA HUNTER — Paper Trading System
### Strategi otomatis mencari saham ARA (≥14%/hari) di BEI

---

## STRUKTUR FOLDER

```
ara_hunter/
├── main.py                    ← Entry point utama
├── config.yaml                ← EDIT INI DULU sebelum jalankan
├── requirements.txt
├── core/
│   ├── data_fetcher.py        ← Fetch data + caching
│   ├── screener.py            ← Engine scoring ARA
│   └── portfolio.py           ← Paper trading engine
├── agent/
│   ├── ara_agent.py           ← AI decision maker
│   └── clawhub_config.py      ← Config & prompt untuk Clawhub
├── data/
│   ├── watchlist.txt          ← Daftar saham yang dipantau
│   ├── .cache/                ← Cache otomatis (jangan di-edit)
│   ├── trades.json            ← Histori semua trade (auto-generated)
│   └── portfolio.json         ← State portfolio (auto-generated)
└── reports/
    └── report_YYYY-MM-DD.txt  ← Laporan harian (auto-generated)
```

---

## SETUP (5 LANGKAH)

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Edit config.yaml
Minimal yang perlu diubah:
```yaml
portfolio:
  initial_capital: 100_000_000    # Modal simulasi kamu

data_source: yfinance             # Paling mudah, gratis

watchlist_mode: file              # Pakai watchlist.txt

agent:
  use_llm_for: disabled           # MULAI DARI INI — 0 LLM calls
  # Ganti ke "scoring_only" kalau sudah mau pakai AI
```

### 3. Edit watchlist.txt (opsional)
Tambah/hapus saham sesuai watchlist kamu.

### 4. Test dry run
```bash
python main.py --mode dry-run
```
Akan screen semua saham tapi TIDAK eksekusi trade. Cek hasilnya di terminal.

### 5. Jalankan sesungguhnya
```bash
python main.py --mode run
```

---

## CARA INTEGRASI KE CLAWHUB

### Option A: Clawhub sebagai Scheduler
1. Buat automation baru di Clawhub
2. Set trigger: **Scheduled → setiap hari kerja jam 08:00 WIB**
3. Action: **Run Python Script** → `main.py --mode run`
4. System prompt: copy dari `agent/clawhub_config.py` → variabel `SYSTEM_PROMPT`

### Option B: Clawhub sebagai Full Agent
1. Set system prompt dari `clawhub_config.py`
2. Import workflow dari variabel `CLAWHUB_WORKFLOW`
3. Set environment variable: `ANTHROPIC_API_KEY=sk-...`
4. Agent akan otomatis: fetch → screen → decide → trade → report

### Option C: Manual Trigger
Setiap pagi kamu send pesan ke Clawhub:
```
Jalankan ARA Hunter untuk hari ini
```
Agent akan memanggil `main.py` dan return laporan.

---

## PARAMETER PENTING (config.yaml)

| Parameter | Default | Penjelasan |
|-----------|---------|------------|
| `initial_capital` | 100jt | Modal simulasi |
| `max_position_per_stock` | 10% | Maks 10% per saham |
| `max_open_positions` | 5 | Maks 5 saham bersamaan |
| `ara_threshold` | 14% | Definisi ARA |
| `min_vol_ratio` | 2.0× | Filter volume minimum |
| `min_ret_5d` | 3% | Filter momentum 5 hari |
| `max_hold_days` | 3 | Otomatis jual setelah 3 hari |
| `batch_size` | 10 | Saham per batch |
| `batch_delay_seconds` | 5 | Jeda antar batch |
| `cache_duration_hours` | 12 | Durasi cache data |
| `use_llm_for` | scoring_only | Mode AI |

---

## MODE LLM (Efisiensi Token)

| Mode | LLM Calls/Hari | Deskripsi |
|------|---------------|-----------|
| `disabled` | **0** | Pure algorithmic, 100% rule-based |
| `scoring_only` | **1** | 1 call untuk final ranking top-5 |
| `full_analysis` | **up to 50** | 1 call per saham (BOROS — jangan pakai) |

**Rekomendasi:** Mulai dengan `disabled`, ganti ke `scoring_only` setelah sistem jalan.

---

## OUTPUT HARIAN

```
═══════════════════════════════════════════════════════
  ARA HUNTER — DAILY REPORT
  2025-10-01 08:05
═══════════════════════════════════════════════════════

📊 PORTFOLIO SUMMARY
  Total Value :   Rp 105,320,000
  Cash        :    Rp 85,200,000
  Total P&L   :    Rp +5,320,000 (+5.32%)
  Open Pos    : 2 / 5
  Win Rate    : 66.7% (6 closed trades)

📂 OPEN POSITIONS
  PGUN.JK       200 lembar @ Rp450  |  Unrealized: +22.1%  |  Hold: 1d
  AKSI.JK       500 lembar @ Rp380  |  Unrealized: +8.4%   |  Hold: 2d

🔍 SCREENING RESULT (3 passed dari 45 total)
  ✅ INET.JK    Score: 78.5 Vol:4.2x 5d:+8.1% — ⚡ STREAK! ARA kemarin
  ✅ HUMI.JK    Score: 65.0 Vol:3.1x 5d:+5.5% — 🔥 Vol spike 3.1×
  ✅ MINA.JK    Score: 61.3 Vol:2.8x 5d:+4.2% — 📈 Strong 20d momentum
  ❌ GOTO.JK    Score: 22.0 Vol:0.9x 5d:+1.1% — Price out of range

🤖 AI DECISIONS
  🟢 BUY    INET.JK    conf:8/10 — Streak kuat + volume spike konfirmasi
  🟢 BUY    HUMI.JK    conf:7/10 — Volume dan momentum solid
  🟡 WATCH  MINA.JK    conf:5/10 — Bagus tapi sudah max 2 BUY hari ini
═══════════════════════════════════════════════════════
```

---

## FAQ

**Q: Apakah ini trading uang nyata?**
A: TIDAK. Ini 100% paper trading / simulasi. Tidak ada uang nyata yang bergerak.

**Q: Berapa banyak token Clawhub yang dipakai?**
A: Dengan mode `scoring_only`: ~1.000 token input + 500 token output = ~1.500 token/hari.

**Q: Data dari mana?**
A: Default yfinance (Yahoo Finance) — gratis, delay ~15 menit dari harga real.

**Q: Apakah bisa pakai data real-time?**
A: Bisa, ganti `data_source` ke broker API yang kamu punya (perlu custom fetcher).

**Q: Kenapa masih banyak SKIP?**
A: Normal. ARA adalah event langka — hanya ~1.210 event dari 155.000 hari-saham (0.78%).
   Lebih baik ketat dan sedikit trade daripada banyak trade yang jelek.

---

## DISCLAIMER

Ini adalah sistem simulasi untuk edukasi dan riset strategi.
BUKAN rekomendasi investasi. Selalu DYOR dan konsultasi financial advisor.
Past performance tidak menjamin hasil di masa depan.
