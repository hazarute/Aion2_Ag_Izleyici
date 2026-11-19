"""Ölçü hesapları ve eşik kademeleri (saf işlevler)."""

from collections.abc import Iterable, Sequence

LOSS_WINDOW = 20
JITTER_WINDOW = 10

_TIER_RANK = {"unknown": 0, "ok": 1, "yellow": 2, "red": 3}


def jitter_ms(rtts: Sequence[float]) -> float | None:
    """Ardışık RTT farklarının mutlak değer ortalaması; 2'den az örnek -> None."""
    if len(rtts) < 2:
        return None
    diffs = [abs(b - a) for a, b in zip(rtts, rtts[1:])]
    return sum(diffs) / len(diffs)


def loss_pct(oks: Sequence[bool]) -> float | None:
    """Yanıtsız örneklerin yüzdesi; boş -> None."""
    if not oks:
        return None
    failed = sum(1 for ok in oks if not ok)
    return 100.0 * failed / len(oks)


def passive_loss_pct(deltas: Sequence[tuple[int, int]]) -> float | None:
    """(retrans_farkı, data_segs_out_farkı) çiftlerinden pasif kayıp yüzdesi.

    Boş -> None; toplam segment 0 ise 0.0; sonuç en çok 100.0.
    """
    if not deltas:
        return None
    retrans = sum(r for r, _ in deltas)
    segs = sum(s for _, s in deltas)
    if segs == 0:
        return 0.0
    return min(100.0, 100.0 * retrans / segs)


def classify(value: float | None, yellow: float, red: float) -> str:
    """Değeri 'unknown' / 'ok' / 'yellow' / 'red' kademesine ayırır."""
    if value is None:
        return "unknown"
    if value >= red:
        return "red"
    if value >= yellow:
        return "yellow"
    return "ok"


def worst_tier(tiers: Iterable[str]) -> str:
    """En kötü kademe; sıra red > yellow > ok > unknown. Boş -> 'unknown'."""
    worst = "unknown"
    for tier in tiers:
        if _TIER_RANK[tier] > _TIER_RANK[worst]:
            worst = tier
    return worst
