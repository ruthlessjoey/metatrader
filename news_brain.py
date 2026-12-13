import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List

BULLISH_WORDS = {
    "surge", "rally", "etf inflow", "rate cut", "dovish", "breakout",
    "safe haven", "record high", "accumulation", "bullish", "soft landing",
    "cooling inflation", "lower cpi", "central bank buying", "geopolitical tension",
}
BEARISH_WORDS = {
    "crash", "dump", "rate hike", "hawkish", "selloff", "liquidation",
    "hot cpi", "stronger dollar", "ban", "hack", "outflow", "bearish",
    "recession fear", "margin call", "plunge",
}
HIGH_IMPACT_KEYWORDS = {
    "cpi", "fomc", "nfp", "non-farm", "interest rate", "powell", "fed decision", "ppi"
}

RSS_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://www.fxstreet.com/rss/news",
]


@dataclass
class NewsSnapshot:
    btc_sentiment: float  # -1.0 to +1.0
    gold_sentiment: float  # -1.0 to +1.0
    high_impact_alert: bool
    headlines: List[str]
    updated_at: float


class NewsBrain:
    """Zero-API-key live internet news & macro sentiment scanner for BTCUSD and XAUUSD."""

    def __init__(self) -> None:
        self.latest = NewsSnapshot(
            btc_sentiment=0.0,
            gold_sentiment=0.0,
            high_impact_alert=False,
            headlines=["News Brain initialized — awaiting first live poll."],
            updated_at=0.0,
        )

    def poll(self, timeout_sec: float = 5.0) -> NewsSnapshot:
        headlines: List[str] = []
        btc_scores: List[float] = []
        gold_scores: List[float] = []
        high_impact = False

        for url in RSS_FEEDS:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ExnessAILab/1.0"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    xml_bytes = resp.read()
                root = ET.fromstring(xml_bytes)
                titles = [el.text.strip() for el in root.findall(".//item/title") if el.text]
                for title in titles[:8]:
                    headlines.append(title)
                    low = title.lower()

                    if any(k in low for k in HIGH_IMPACT_KEYWORDS):
                        high_impact = True

                    pos = sum(1 for w in BULLISH_WORDS if w in low)
                    neg = sum(1 for w in BEARISH_WORDS if w in low)
                    score = max(-1.0, min(1.0, (pos - neg) * 0.35))

                    if any(k in low for k in ("btc", "bitcoin", "crypto", "etf")):
                        btc_scores.append(score)
                    if any(k in low for k in ("gold", "xau", "fed", "inflation", "cpi", "dollar", "treasury")):
                        gold_scores.append(score)
            except Exception:
                continue

        if headlines:
            self.latest = NewsSnapshot(
                btc_sentiment=round(sum(btc_scores) / len(btc_scores), 3) if btc_scores else 0.0,
                gold_sentiment=round(sum(gold_scores) / len(gold_scores), 3) if gold_scores else 0.0,
                high_impact_alert=high_impact,
                headlines=headlines[:12],
                updated_at=time.time(),
            )
        return self.latest

    def get_sentiment(self, symbol: str) -> float:
        return self.latest.btc_sentiment if "BTC" in symbol else self.latest.gold_sentiment
