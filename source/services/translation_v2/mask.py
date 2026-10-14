"""Hide entities from Sarvam behind ⟦E{n}⟧ tokens, then put the target-language rendering back."""
import re

TOKEN_RE = re.compile(r"⟦E\d+⟧")


def _pattern(entities: list[str]) -> re.Pattern | None:
    ents = sorted({e for e in entities if e and e.strip()}, key=len, reverse=True)
    if not ents:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(map(re.escape, ents)) + r")(?!\w)")


def mask(text: str, entities: list[str]) -> tuple[str, dict[str, str]]:
    pat = _pattern(entities)
    if pat is None:
        return text, {}
    tmap: dict[str, str] = {}

    def sub(m: re.Match) -> str:
        tok = f"⟦E{len(tmap)}⟧"
        tmap[tok] = m.group(1)
        return tok

    return pat.sub(sub, text), tmap


def restore(text: str, token_map: dict[str, str], renders: dict[str, str]) -> tuple[str, list[str]]:
    lost = [t for t in token_map if text.count(t) != 1]
    lost += [t for t in TOKEN_RE.findall(text) if t not in token_map]
    for tok, ent in token_map.items():
        text = text.replace(tok, renders.get(ent, ent))
    return TOKEN_RE.sub("", text), lost


def present(text: str, entities: list[str]) -> list[str]:
    pat = _pattern(entities)
    if pat is None:
        return []
    found = {m.group(1) for m in pat.finditer(text)}
    return sorted(found, key=lambda e: (-len(e), e))
