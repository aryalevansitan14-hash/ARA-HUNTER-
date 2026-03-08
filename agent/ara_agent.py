"""
agent/ara_agent.py
Agent AI untuk ARA Hunter — memanggil LLM secara MINIMAL dan efisien.

Strategi hemat token:
1. Filter dan scoring dilakukan 100% oleh rule-based engine (screener.py)
2. LLM hanya dipanggil SEKALI per hari untuk narasi final top 3 kandidat
3. Prompt dirancang super compact — max 500 token output
4. Jika mode "disabled" → 0 LLM calls, pure algorithmic
"""
import json
import logging
from typing import List, Optional
from datetime import datetime

from core.screener import ScreenResult

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  SYSTEM PROMPT (dipanggil sekali, disimpan di config)
#  Paste ini ke "System Prompt" field di Clawhub
# ─────────────────────────────────────────────
CLAWHUB_SYSTEM_PROMPT = """
Kamu adalah ARA Hunter AI, asisten paper trading saham Indonesia.

KONTEKSMU:
- ARA = Auto Rejection Atas = kenaikan saham ≥14% dalam 1 hari di BEI
- Kamu menganalisis output scoring engine (bukan melakukan perhitungan sendiri)
- Semua angka sudah dihitung oleh rule-based engine sebelum dikirim ke kamu

TUGASMU (SETIAP HARI):
1. Terima JSON berisi max 5 kandidat saham teratas
2. Berikan keputusan singkat: BUY / WATCH / SKIP untuk setiap saham
3. Satu kalimat reasoning per saham
4. Summary action untuk hari ini

FORMAT OUTPUT (wajib ikuti):
```json
{
  "decisions": [
    {
      "ticker": "XXXX",
      "action": "BUY|WATCH|SKIP",
      "confidence": 1-10,
      "reason": "satu kalimat max 15 kata"
    }
  ],
  "daily_note": "satu kalimat situasi market hari ini"
}
```

RULES:
- BUY jika score ≥ 60 dan passes_filter = true
- WATCH jika score 40–59 atau ada sinyal streak tapi belum konfirmasi
- SKIP jika score < 40 atau passes_filter = false
- Max 2 BUY per hari (position sizing)
- Prioritaskan saham dengan sinyal STREAK
- Output HANYA JSON, tidak ada teks lain
""".strip()


# ─────────────────────────────────────────────
#  USER PROMPT BUILDER — compact, minimal token
# ─────────────────────────────────────────────
def build_user_prompt(candidates: List[ScreenResult], portfolio_summary: dict) -> str:
    """
    Buat prompt sepadat mungkin. 
    Hanya kirim top 5 kandidat, bukan seluruh universe.
    """
    top5 = candidates[:5]
    
    # Compact JSON — tidak kirim semua field, hanya yang relevan
    compact_data = []
    for r in top5:
        compact_data.append({
            "t": r.ticker,
            "score": round(r.score, 1),
            "ok": r.passes_filter,
            "vol_x": round(r.vol_ratio, 1),
            "ret5d": round(r.ret_5d, 1),
            "ret20d": round(r.ret_20d, 1),
            "vs_ma20": round(r.pct_vs_ma20, 1),
            "streak": r.streak_count,
            "signals": r.signals[:2],  # Max 2 signals
        })
    
    portfolio_compact = {
        "cash_m": round(portfolio_summary.get("cash", 0) / 1_000_000, 1),
        "open_pos": portfolio_summary.get("open_positions", 0),
        "pnl_pct": portfolio_summary.get("total_pnl_pct", 0),
    }

    prompt = f"""Tanggal: {datetime.now().strftime('%Y-%m-%d')}
Portfolio: {json.dumps(portfolio_compact)}
Kandidat ARA hari ini:
{json.dumps(compact_data, ensure_ascii=False)}
Berikan keputusan dalam format JSON sesuai instruksi."""

    return prompt


# ─────────────────────────────────────────────
#  AGENT CALLER — abstrak agar bisa ganti model
# ─────────────────────────────────────────────
class ARAAgent:
    """
    Wrapper untuk memanggil LLM.
    Dirancang agar bisa dipanggil manual atau otomatis oleh Clawhub.
    """

    def __init__(self, config: dict):
        self.mode = config.get("agent", {}).get("use_llm_for", "scoring_only")
        self.max_tokens = config.get("agent", {}).get("llm_max_tokens", 500)
        self.model = config.get("agent", {}).get("llm_model", "claude-sonnet-4-20250514")

    def decide(self, candidates: List[ScreenResult], portfolio_summary: dict) -> dict:
        """
        Entry point utama.
        Return dict dengan decisions per ticker.
        """
        if self.mode == "disabled" or not candidates:
            return self._rule_based_decision(candidates)

        # Filter only top 5 yang pass filter dulu
        top_candidates = [c for c in candidates if c.passes_filter][:5]
        if not top_candidates:
            logger.info("No candidates pass filter — skipping LLM call")
            return {"decisions": [], "daily_note": "No candidates today"}

        prompt = build_user_prompt(top_candidates, portfolio_summary)
        
        logger.info(f"Calling LLM ({self.mode} mode) — {len(top_candidates)} candidates")
        response = self._call_llm(prompt)
        return self._parse_response(response, top_candidates)

    def _call_llm(self, prompt: str) -> str:
        """
        Panggil Anthropic API.
        Di Clawhub, ini dihandle otomatis. Kalau mau standalone, uncomment blok ini.
        """
        try:
            import anthropic
            client = anthropic.Anthropic()  # Pakai ANTHROPIC_API_KEY dari env
            msg = client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=CLAWHUB_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}]
            )
            return msg.content[0].text
        except ImportError:
            logger.warning("anthropic package not installed — falling back to rule-based")
            return ""
        except Exception as e:
            logger.error(f"LLM call failed: {e}")
            return ""

    def _parse_response(self, response: str, candidates: List[ScreenResult]) -> dict:
        """Parse JSON response dari LLM. Fallback ke rule-based jika gagal."""
        if not response:
            return self._rule_based_decision(candidates)
        try:
            # Strip markdown code fence jika ada
            clean = response.strip()
            if clean.startswith("```"):
                clean = clean.split("```")[1]
                if clean.startswith("json"):
                    clean = clean[4:]
            return json.loads(clean.strip())
        except json.JSONDecodeError as e:
            logger.warning(f"LLM response parse failed: {e}. Using rule-based.")
            return self._rule_based_decision(candidates)

    def _rule_based_decision(self, candidates: List[ScreenResult]) -> dict:
        """
        Pure algorithmic fallback — 0 LLM calls.
        Gunakan ini di production untuk hemat token maksimal.
        """
        decisions = []
        buy_count = 0
        for r in candidates[:5]:
            if r.passes_filter and r.score >= 60 and buy_count < 2:
                action = "BUY"
                buy_count += 1
            elif r.passes_filter and r.score >= 40:
                action = "WATCH"
            else:
                action = "SKIP"

            decisions.append({
                "ticker": r.ticker,
                "action": action,
                "confidence": min(10, int(r.score / 10)),
                "reason": f"Score {r.score:.0f}, vol {r.vol_ratio:.1f}x, streak {r.streak_count}",
            })

        return {
            "decisions": decisions,
            "daily_note": f"Rule-based mode. {buy_count} BUY signal(s) generated.",
        }
