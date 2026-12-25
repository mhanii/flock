"""What a short answer from a person means."""
from __future__ import annotations

import re

YES = {"ok", "okay", "si", "sí", "yes", "y", "s", "vale", "adelante", "perfecto", "venga", "dale", "claro", "genial", "bien", "hazlo", "lgtm", "aprobar",
       "aprobado", "apruebo", "approve", "approved", "fusionar", "fusiona", "merge", "continuar", "continúa", "continua", "ampliar", "reintentar", "retry",
       "visto", "acuerdo", "construir", "go"}
NO = {"no", "n", "nope", "cancelar", "cancela", "parar", "para", "stop", "cancel"}
LATER = {"ahora no", "todavía no", "todavia no", "aún no", "aun no", "luego", "más tarde", "mas tarde", "después", "despues", "not now", "later"}
SKIP = {"saltar", "salta", "skip"}
# Words that go with a yes or a no without adding a condition. Any other word makes the answer something to read.
_WITH_YES = {"de", "por", "favor", "muy", "todo", "así", "asi", "gracias", "está", "esta", "please", "ahead", "y", "ya", "pues"}
_WITH_NO = {"gracias", "por", "favor", "mejor", "thanks"}


def intent(answer: str) -> str:
    """'yes', 'no', 'later', 'skip' or 'notes' (free text that a worker or the planner should read)."""
    text = " ".join(re.findall(r"[^\W_]+", answer.lower()))
    if text in LATER:
        return "later"
    if text in SKIP:
        return "skip"
    words = set(text.split())
    if len(answer) > 60 or not words:
        return "notes"
    if words & NO and words <= NO | _WITH_NO:
        return "no"
    return "yes" if words & YES and words <= YES | _WITH_YES else "notes"
