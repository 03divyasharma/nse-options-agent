"""Plain data containers shared by every module."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import Optional


@dataclass
class Leg:
    """One side (CE or PE) of one strike."""
    ltp: float = 0.0
    oi: float = 0.0              # open interest (contracts)
    chg_oi: float = 0.0          # change in OI today
    volume: float = 0.0
    iv: float = 0.0              # implied volatility in % (0 = not given)
    change: float = 0.0          # change in LTP today
    bid: float = 0.0
    ask: float = 0.0

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2
        return self.ltp

    @property
    def spread_pct(self) -> Optional[float]:
        if self.bid > 0 and self.ask > 0:
            m = (self.bid + self.ask) / 2
            return (self.ask - self.bid) / m * 100 if m else None
        return None

    @property
    def price(self) -> float:
        """Best price estimate: LTP, else mid."""
        return self.ltp if self.ltp > 0 else self.mid


@dataclass
class StrikeRow:
    strike: float
    ce: Leg = field(default_factory=Leg)
    pe: Leg = field(default_factory=Leg)

    def leg(self, opt_type: str) -> Leg:
        return self.ce if opt_type.upper() == "CE" else self.pe


@dataclass
class OptionChain:
    symbol: str
    spot: float
    expiry: date
    rows: list[StrikeRow]
    timestamp: Optional[datetime] = None
    source: str = ""
    all_expiries: list[date] = field(default_factory=list)

    def __post_init__(self):
        self.rows.sort(key=lambda r: r.strike)

    @property
    def strikes(self) -> list[float]:
        return [r.strike for r in self.rows]

    def row(self, strike: float) -> Optional[StrikeRow]:
        for r in self.rows:
            if abs(r.strike - strike) < 1e-6:
                return r
        return None

    @property
    def strike_step(self) -> float:
        s = self.strikes
        diffs = sorted(b - a for a, b in zip(s, s[1:]) if b > a)
        if not diffs:
            return 0.0
        # most common gap near the middle (NSE lists wider gaps far OTM)
        return diffs[len(diffs) // 4] if len(diffs) > 3 else diffs[0]

    def atm_strike(self, ref: Optional[float] = None) -> float:
        ref = self.spot if ref is None else ref
        return min(self.strikes, key=lambda k: abs(k - ref))


@dataclass
class Candle:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class TradeLeg:
    action: str          # BUY / SELL
    opt_type: str        # CE / PE
    strike: float
    price: float         # premium per unit
    lots: int = 1

    def label(self) -> str:
        return f"{self.action} {int(self.strike) if self.strike.is_integer() else self.strike} {self.opt_type} @ {self.price:.2f}"


def to_dict(obj):
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_dict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, (list, tuple)):
        return [to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    return obj
