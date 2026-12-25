"""Craft recipes: short guides picked by topic, so a task only carries the ones it needs."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import unicodedata

RECIPES_DIR = Path(__file__).resolve().parent / "recipes"

RECIPES: dict[str, set[str]] = {
    "motion-physics": {
        "motion", "animation", "transition", "transitions", "spring", "easing", "gesture", "drawer", "modal",
        "micro", "interaction", "interactive", "landing", "hero", "portfolio",
    },
    "anti-slop-craft": {
        "design", "polish", "direction", "editorial", "minimal", "saas", "brand", "b2b", "typography",
        "palette", "landing", "page", "blog", "pricing",
    },
    "components-registry": {
        "component", "components", "button", "form", "input", "otp", "sidebar", "tabs", "dialog", "dropdown",
        "shell", "kit", "login", "signup", "settings", "navigation", "shop", "booking",
    },
    "charts-data-viz": {
        "chart", "charts", "graph", "analytics", "metrics", "kpi", "dashboard", "finance", "revenue", "billing",
        "invoice", "table", "data", "report", "benchmark", "timeseries", "recharts", "echarts",
    },
    "agentic-ui": {
        "agent", "agents", "agentic", "copilot", "chat", "chatbot", "assistant", "trace", "diff", "approval",
        "cockpit", "workflow", "orchestrator", "audit", "citation", "provenance", "review",
    },
    "characters": {
        "character", "characters", "avatar", "avatars", "mascot", "animal", "animals", "illustration", "cartoon", "funny",
    },
    "showcase-story": {
        "showcase", "demo", "story", "storytelling", "hackathon", "launch", "impressive", "interactive", "wow", "hero",
    },
    "procedural-3d-shaders": {
        "3d", "three", "threejs", "webgl", "shader", "shaders", "canvas", "showcase", "sculpture",
    },
}

# Goals are often written in Spanish. Stems map to the English words used by presets, recipes and the catalog.
_SPANISH = {
    "panel": "dashboard", "tablero": "dashboard", "cuadro de mando": "dashboard", "analitic": "analytics",
    "metric": "metrics", "grafic": "chart", "informe": "report", "tabla": "table", "datos": "data",
    "finan": "finance", "contab": "finance invoice", "factur": "invoice billing", "gasto": "finance budget",
    "presupuesto": "budget finance", "banco": "banking finance", "seguro": "insurance", "cripto": "crypto",
    "tienda": "shop ecommerce", "comercio": "ecommerce shop", "carrito": "shop ecommerce", "producto": "product",
    "reserva": "booking", "cita": "booking appointment", "calendario": "calendar", "viaje": "travel",
    "hotel": "hotel", "restaurante": "restaurant food", "comida": "food", "receta": "recipe cooking",
    "salud": "health healthcare", "clinic": "clinic healthcare", "medic": "medical healthcare",
    "paciente": "patient healthcare", "gimnasio": "fitness gym", "deporte": "sports fitness",
    "bienestar": "wellness", "medita": "meditation wellness", "educa": "education", "escuela": "education school",
    "curso": "course learning", "aprend": "learning", "alumno": "education learning", "juego": "game gaming",
    "habito": "habit", "tarea": "task", "nota": "notes", "diario": "journal", "lectura": "reading",
    "libro": "book reading", "escri": "writing", "noticia": "news", "revista": "magazine editorial",
    "portafolio": "portfolio", "portfolio": "portfolio", "estudio": "studio", "agencia": "agency",
    "arquitect": "architecture", "legal": "legal", "abogad": "legal", "despacho": "legal office",
    "inmobiliari": "property estate", "logistic": "logistics", "almacen": "inventory logistics",
    "inventario": "inventory", "envio": "delivery logistics", "flota": "fleet", "energia": "energy",
    "agricol": "agriculture", "granja": "farm agriculture", "planta": "plant", "sostenib": "sustainability",
    "cliente": "crm", "venta": "sales", "empresa": "enterprise b2b", "equipo": "team", "chat": "chat",
    "asistente": "assistant", "agente": "agent", "aprobac": "approval", "revision": "review",
    "auditor": "audit", "segurid": "security", "monitor": "monitoring", "servidor": "infra monitoring",
    "desarrollador": "developer", "programa": "developer code", "codigo": "code", "consola": "cli",
    "documenta": "docs documentation", "musica": "music", "evento": "event", "boda": "wedding",
    "moda": "fashion", "lujo": "luxury", "gobierno": "government", "tramite": "government form",
    "ayuntamiento": "government", "comunidad": "community", "social": "social", "mascota": "pet",
    "formulario": "form", "boton": "button", "animac": "animation", "transicion": "transition",
    "portada": "hero landing", "pagina de inicio": "landing", "aterrizaje": "landing", "precios": "pricing",
    "minimalista": "minimal", "elegante": "elegant luxury", "divertid": "playful", "oscuro": "dark",
    "personaje": "character", "animal": "animal", "gracios": "funny character", "ilustra": "illustration", "impactante": "impressive",
    "impresion": "impressive", "interactu": "interactive", "historia": "story", "lanzamiento": "launch",
    "museo": "museum", "galeria": "gallery", "foto": "photography", "cafeteria": "cafe", "panaderia": "bakery", "artesan": "artisan handmade",
}
_SPANISH_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _SPANISH), key=len, reverse=True)) + r")\w*")

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "web", "app", "apps", "website", "site", "sites",
    "tool", "tools", "platform", "platforms", "modern", "simple", "clean", "high", "user", "users", "page",
    "pages", "style", "styles", "design", "service", "services", "products", "general", "based", "una", "que",
    "con", "para", "los", "las", "por", "del", "como", "want", "make", "build", "create", "new",
}


def tokens(text: str) -> set[str]:
    """Lowercase words without accents, plus the English equivalent of the Spanish ones."""
    plain = unicodedata.normalize("NFKD", (text or "").lower())
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    extra = " ".join(_SPANISH[m.group(1)] for m in _SPANISH_RE.finditer(plain))
    words = {w for w in re.split(r"[^a-z0-9]+", f"{plain} {extra}") if len(w) > 1}
    # "invoices" should match "invoice".
    return words | {w[:-1] for w in words if len(w) > 4 and w.endswith("s") and not w.endswith("ss")}


def recommend(text: str, design_text: str = "", limit: int = 2) -> list[str]:
    """Recipes for a task. Its own words win; the ones named in DESIGN.md are the fallback."""
    header = re.search(r"(?im)^Recipes:\s*(.+)$", design_text)
    named = [r for r in (n.strip(" `").lower() for n in header.group(1).split(",")) if r in RECIPES] if header else []
    if re.search(r"(?m)^Source: director$", design_text) and named:
        return named[:3]  # Chosen for this project by someone who read the brief.
    words = tokens(text)
    ranked = sorted(((len(words & tags), rid) for rid, tags in RECIPES.items()), key=lambda p: (-p[0], p[1]))
    chosen = [rid for score, rid in ranked if score]
    for rid in named + ["anti-slop-craft", "motion-physics"]:
        if rid not in chosen:
            chosen.append(rid)
    return chosen[:limit]


def load(recipe_id: str) -> str:
    if recipe_id not in RECIPES:
        raise ValueError(f"Unknown recipe '{recipe_id}'. Available: {', '.join(RECIPES)}")
    return (RECIPES_DIR / f"{recipe_id}.md").read_text(encoding="utf-8")


def essentials(recipe_id: str) -> str:
    """The first section of a recipe: what every task of that kind must know."""
    match = re.search(r"(?ms)^## Essentials\n(.*?)(?=^## |\Z)", load(recipe_id))
    return match.group(1).strip() if match else ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", default="", help="Print one recipe; without it, list them")
    args = parser.parse_args()
    print(load(args.recipe) if args.recipe else "\n".join(RECIPES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
