"""Zuordnung Kampagnen-Keyword → Ranking-Keyword (genutzt von enrich_keywords.py und sb_organic_enrich.py).

Fehlertolerant (Tippfehler, Umlaute, Leerzeichen), aber jedes Kampagnen-Keyword gehört zu genau EINEM Ranking-Keyword:
Steht der Text selbst in der Top-10-Liste („etiketten entferner“), zählt er nur dort und nicht auch bei
„etikettenentferner“. Sonst geht er an das ähnlichste Ranking-Keyword.
"""
import difflib
import re


def _norm(t):
    t = t.lower().strip()
    for x, y in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss')):
        t = t.replace(x, y)
    return re.sub(r'[\s\-_.]+', '', t)


def similar(text, kw):
    """'genau' | 'schreibweise' | 'tippfehler' | None"""
    a, b = _norm(text), _norm(kw)
    if a == b:
        return 'genau' if text.strip().lower() == kw.strip().lower() else 'schreibweise'
    if abs(len(a) - len(b)) <= 2 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.93:
        return 'tippfehler'
    return None


def assign(text, kw, all_kws):
    """Wie similar(), aber nur, wenn kw unter allen Ranking-Keywords des Artikels das passendste ist."""
    sim = similar(text, kw)
    if not sim or sim == 'genau':
        return sim
    t = text.strip().lower()
    best = max((k for k in all_kws if similar(text, k)),
               key=lambda k: (k.strip().lower() == t, difflib.SequenceMatcher(None, t, k.strip().lower()).ratio()))
    return sim if best == kw else None
