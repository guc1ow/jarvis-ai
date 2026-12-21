import re

from jarvis.core.model_router.catalog import MODELS, Model

# Fixed rules first: they are free, instant and explainable. Every choice is logged, so they can be tuned later.
LONG_TEXT = 400
HARD_WORK = re.compile(
    r"```|\b(analiz\w*|przeanaliz\w*|porówn\w*|zaplanuj|zaprojektuj|napisz (kod|skrypt|funkcj\w*|program)|"
    r"krok po kroku|debug\w*|refaktor\w*|udowodnij|oblicz|wyprowadź|strategi\w*|architektur\w*|"
    r"analy[sz]e|compare|design|plan|step by step|prove|write (code|a script|a function))\b",
    re.IGNORECASE,
)


def choose(text: str, override: str | None, healthy: set[str], research: bool = False) -> list[tuple[Model, str]]:
    """Models to try in order, each with the reason that is stored and shown."""
    if override:
        # The user's choice is never swapped for another model.
        return [(MODELS[override], "user_override")]
    if research:
        tier, why = "strong", "research"
    elif len(text) > LONG_TEXT:
        tier, why = "strong", "long_message"
    elif HARD_WORK.search(text):
        tier, why = "strong", "hard_work"
    else:
        tier, why = "cheap", "short_chat"
    ranked = []
    for t in (tier, "cheap" if tier == "strong" else "strong"):
        same_tier = [m for m in MODELS.values() if m.tier == t and m.provider in healthy]
        ranked += sorted(same_tier, key=lambda m: m.input + m.output)
    return [(m, f"{m.tier}:{why}" if m.tier == tier else f"{m.tier}:no_{tier}_model") for m in ranked]
