"""Look for credentials and personal data in the lines a change adds. Patterns from teamwork (MIT, M Hani)."""
from __future__ import annotations

from pathlib import Path
import re

from flock.common import git

MAX_BYTES = 50_000_000  # Of a binary file. This many take some seconds.
SECRETS = [
    # Without a known prefix, a long run without hyphens: `sk-` also starts the class names of loading placeholders.
    ("clave sk-", re.compile(r"(?<![\w-])sk-(?:(?:proj|ant|live|test|svcacct|admin)-[A-Za-z0-9_-]{20,}|(?:[\w-]*-)?[A-Za-z0-9]{20,})")),
    ("token de GitHub", re.compile(r"(?<!\w)(?:gh[opusr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})")),
    ("clave de Google", re.compile(r"(?<!\w)AIza[0-9A-Za-z_-]{35}")),
    ("clave de xAI", re.compile(r"(?<![\w-])xai-[A-Za-z0-9_-]{20,}")),
    ("clave de AWS", re.compile(r"(?<![A-Za-z0-9])A(?:KIA|SIA)[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("token de Slack", re.compile(r"(?<!\w)(?:xox[abprs]|xapp)-[A-Za-z0-9-]{20,}")),
    ("clave privada", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")),
    ("clave de Stripe", re.compile(r"(?<!\w)[sr]k_live_[A-Za-z0-9]{20,}")),
    ("token de GitLab", re.compile(r"(?<![\w-])gl(?:pat|dt|ptt|rt)-[\w-]{20,}")),
    ("token de npm", re.compile(r"(?<!\w)npm_[A-Za-z0-9]{36}(?!\w)")),
    ("token de Hugging Face", re.compile(r"(?<!\w)hf_[A-Za-z0-9]{34,}(?!\w)")),
    ("clave secreta de AWS", re.compile(r"aws_?secret_?(?:access_?)?key\W{1,6}[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])", re.I)),
    ("clave de Azure", re.compile(r"AccountKey=[A-Za-z0-9+/]{86}==")),
    ("secreto de Google", re.compile(r"(?<![\w-])GOCSPX-[\w-]{28}")),
    ("clave de Groq", re.compile(r"(?<!\w)gsk_[A-Za-z0-9]{48,}")),
    ("clave de Perplexity", re.compile(r"(?<![\w-])pplx-[A-Za-z0-9]{40,}")),
    ("clave de Replicate", re.compile(r"(?<!\w)r8_[A-Za-z0-9]{37}(?!\w)")),
    ("clave de Supabase", re.compile(r"(?<!\w)(?:sb_secret_[\w-]{24,}|sbp_[0-9a-f]{40}(?!\w))")),
    ("clave de SendGrid", re.compile(r"(?<!\w)SG\.[\w-]{22}\.[\w-]{43}")),
    ("secreto de webhook de Stripe", re.compile(r"(?<!\w)whsec_[A-Za-z0-9+/]{32,}")),
    ("webhook de Slack", re.compile(r"hooks\.slack\.com/services/T\w{8,}/B\w{8,}/\w{20,}")),
    ("bot de Telegram", re.compile(r"(?<!\w)\d{8,10}:AA[\w-]{33}(?![\w-])")),
    ("token de DigitalOcean", re.compile(r"(?<!\w)do[opr]_v1_[0-9a-f]{64}")),
    ("token de PyPI", re.compile(r"(?<![\w-])pypi-AgE[\w-]{50,}")),
    ("token de Docker", re.compile(r"(?<!\w)dckr_pat_[\w-]{27}")),
    ("token de Shopify", re.compile(r"(?<!\w)shp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}")),
]
# What people write where the key goes: sk-proj-xxxxxxxx, sk-ant-your-api-key.
_GAP = re.compile(r"x{6,}|your|clave|example|placeholder", re.I)
_COUNTING = re.compile(r"12345\d*|abcd[a-z]*", re.I)
_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![\w-])")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])")
_FAKE_DOMAIN = re.compile(r"(?:^|\.)(?:example|test|invalid|localhost|domain|email|acme)(?:\.|$)|noreply|\.(?:png|jpe?g|svg|webp)$", re.I)


def _valid_iban(text: str) -> bool:
    code = text.replace(" ", "")
    if not 15 <= len(code) <= 34:
        return False
    digits = "".join(str(int(c, 36)) for c in code[4:] + code[:4])
    return int(digits) % 97 == 1


def _is_gap(key: str) -> bool:
    """One of those words, and nothing next to it that could still be the key: it may be there by chance, or to hide it."""
    rest = _COUNTING.sub(" ", _GAP.sub(" ", key))
    return bool(_GAP.search(key)) and not any(
        len(set(run)) >= 10 and sum(c.isdigit() for c in run) >= 2 for run in re.findall(r"[A-Za-z0-9]{20,}", rest))


def redact(text: str) -> str:
    """The same text without its credentials, for what leaves this computer or stays in the history of Git."""
    for _, pattern in SECRETS:
        text = pattern.sub(lambda m: m[0] if _is_gap(m[0]) else "[credencial]", text)
    return text


def scan_line(text: str) -> tuple[str, str] | None:
    """(severity, label) of the worst finding. P0 is a credential; P1 is personal data worth a look."""
    for label, pattern in SECRETS:
        if any(not _is_gap(m[0]) for m in pattern.finditer(text)):
            return "P0", label
    if any(_valid_iban(m[0]) for m in _IBAN.finditer(text)):
        return "P1", "IBAN"
    if any(not _FAKE_DOMAIN.search(m[1]) for m in _EMAIL.finditer(text)):
        return "P1", "correo electrónico"
    return None


def added_lines(diff: str):
    """Yield (file, line number, text) for every added line of a unified diff."""
    name, number, old, new = "", 0, 0, 0
    for raw in re.split(r"\r?\n", diff):  # splitlines() would also cut at characters that Git does not see as the end of a line.
        # Inside a hunk its header says how many lines are left: one that begins with "++ " looks just like the name of a file.
        if old > 0 or new > 0:
            if raw.startswith("+"):
                yield name.rstrip("\t"), number, raw[1:]
                number, new = number + 1, new - 1
            elif raw.startswith("-"):
                old -= 1
            elif not raw.startswith("\\"):
                number, old, new = number + 1, old - 1, new - 1
        elif raw.startswith("+++ "):
            name = raw[6:] if raw.startswith("+++ b/") else raw[4:]
        elif match := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", raw):
            old, number, new = int(match[1] or 1), int(match[2]), int(match[3] or 1)


# UTF-8 text read as Windows-1252 and saved again. Windows PowerShell 5.1 does it by default.
_MOJIBAKE = re.compile("\u00c3[\u0080-\u00bf]|\u00c2[\u00a0-\u00bf]|\u00e2[\u20ac\u201a\u0080-\u00bf]|\u00ef\u00bf\u00bd|\ufffd")


def broken_text(diff: str) -> list[tuple[str, int]]:
    """(file, line) of added lines with damaged accents."""
    return [(name, number) for name, number, text in added_lines(diff) if _MOJIBAKE.search(text)]


def scan_diff(diff: str) -> list[dict]:
    """Findings never include the matched text, so a secret does not travel into logs or prompts."""
    out = []
    for name, number, text in added_lines(diff):
        hit = scan_line(text.replace("\0", ""))  # UTF-16 puts one after each letter.
        if hit:
            out.append({"severity": hit[0], "label": hit[1], "file": redact(name), "line": number})
    return out


def scan_names(names: list[str]) -> list[dict]:
    """A name also stays in Git."""
    hits = [(name, scan_line(name)) for name in names]
    return [{"severity": "P0", "label": hit[1], "file": redact(name), "line": None} for name, hit in hits if hit and hit[0] == "P0"]


def scan_binary(cwd: Path, *change: str, most: float = MAX_BYTES) -> list[dict]:
    """Credentials in the files that a diff leaves out as binary: UTF-16 text, or marked with -diff in .gitattributes."""
    top, out = Path(git.out(cwd, "rev-parse", "--show-toplevel")), []
    stat = git.run(top, "diff", git.OUTSIDE, *change, "--no-renames", "--numstat", "-z").stdout.split("\0")
    names = [s[4:] for s in stat if s.startswith("-\t-\t")]
    names += git.conflicts(top)  # Git says nothing of these until somebody adds them.
    names = [n for n in names if not (top / n).is_file() or (top / n).stat().st_size <= most]  # A staged one may no longer be here.
    for i in range(0, len(names), 100):  # Windows limits the length of a command.
        diff = git.run(top, "diff", git.OUTSIDE, *change, "--text", "-U0", *git.PATCH, "--", *(f":(literal){n}" for n in names[i:i + 100])).stdout
        out += [hit for hit in scan_diff(diff) if hit["severity"] == "P0"]
    return out
