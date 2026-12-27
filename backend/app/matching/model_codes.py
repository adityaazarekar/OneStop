"""Manufacturer model numbers: finding them in a title or page, and telling the same model from a near twin.

"K-75S30B", "K75S30B" and "75S30B" are one model. "K-75S30" and "K-75S30B" are twins: the same product line, size and
year with another ending, which makers use for a new batch, colour or sales channel. A twin is worth showing with its
own number, but it is never called the exact product."""
from __future__ import annotations

import re
from typing import Literal

Relation = Literal["same", "twin", "different"]

# Values that mix digits and letters without naming a model: "8gb256gb", "3x100g", "2in1"
_NOT_A_CODE = re.compile(r"(?:\d+(?:gb|tb|mb|mah|mp|mm|cm|kg|gm|ml|hz|ltr|pcs|in|x)){1,2}\d*[a-z]{0,3}|\d+v\d+(?:ah|w)?")
# "75S30B", "55NU870BPLA", "75XR35M2", "32W835": televisions and appliances start with the size
_SIZE_FIRST = re.compile(r"\d{2,3}[a-z]{1,4}\d{1,4}[a-z0-9]{0,8}")
_SIZE_FIRST_PARTS = re.compile(r"(\d{2,3})([a-z]{1,4}\d{1,4})([a-z0-9]{0,8})")
# "K-75S30B": the letters before the hyphen belong to the number
_PREFIXED = re.compile(r"\b([a-z]{1,3})-(\d{2,3}[a-z]{1,4}\d)", re.I)


def size_first_codes(text: str) -> set[str]:
    """Codes that start with the screen size, without their one to three letter prefix."""
    tokens = re.split(r"[^a-z0-9]+", _PREFIXED.sub(r" \2", (text or "").lower()))
    # With its letters in front ("KD-75X80K") it is a number, even where the bare form could be a dimension
    found = {c for c in re.findall(r"\b[a-z]{1,3}-(\d{2,3}[a-z]{1,4}\d{1,4}[a-z0-9]{0,8})\b", (text or "").lower())}
    found |= {t for t in tokens if len(t) >= 5 and _SIZE_FIRST.fullmatch(t) and not _NOT_A_CODE.fullmatch(t)}
    # "K75S30B" written without the hyphen
    found |= {m.group(1) for t in tokens if (m := re.fullmatch(r"(?:k|kd|kdl|xr|ua|qa|la|oled)(\d{2,3}[a-z]{1,4}\d{1,4}[a-z0-9]{0,8})", t))
              and _SIZE_FIRST.fullmatch(m.group(1)) and not _NOT_A_CODE.fullmatch(m.group(1))}
    return found


def codes_from_short_form(mine: set[str], title: str, screen_inches: float | None) -> set[str]:
    """A store may write only the series and the size: "Bravia 3, S30 (75 inch)" is the 75S30."""
    words = set(re.findall(r"[a-z0-9]+", (title or "").lower()))
    found = set()
    for code in mine:
        m = _SIZE_FIRST_PARTS.fullmatch(code)
        if not m or not screen_inches or int(m.group(1)) != int(screen_inches):
            continue
        size, series, ending = m.groups()
        for short in {series + ending, series}:
            if len(short) >= 3 and short in words:
                found.add(size + short)
                break
    return found


def relation(mine: set[str], theirs: set[str]) -> Relation | None:
    """How two sets of model numbers relate, closest first. None when either side names none."""
    if not mine or not theirs:
        return None
    best: Relation = "different"
    for a in mine:
        for b in theirs:
            short, long = sorted((a, b), key=len)
            ending = long[len(short):]
            if a == b or (long.endswith(short) and short[0].isdigit() and re.fullmatch(r"[a-z]{1,4}", long[: -len(short)])):
                return "same"
            if len(short) >= 5 and long.startswith(short):
                if ending.isdigit() and len(ending) <= 2:
                    return "same"  # regional suffix: HL7713 and HL7713/02
                if ending.isalpha() and len(ending) >= 3:
                    return "same"  # market suffix: 55NU870 and 55NU870BPLA, UA43U8100F and UA43U8100FULXL
                if ending.isalpha():
                    best = "twin"
    return best


def same_line_and_number(mine: str, theirs: str) -> bool:
    """Both titles name the same line and number ("Tune 770NC"). Shops write the maker's code in their own ways
    ("JBLT770NCBLK", "TUNE770NC"), so two differing codes from specification tables prove nothing then."""
    def pairs(title: str) -> set[tuple[str, str]]:
        words = re.findall(r"[a-z0-9]+", (title or "").lower())
        return {(a, b) for a, b in zip(words, words[1:]) if a.isalpha() and len(a) > 2
                and re.fullmatch(r"\d{3,4}[a-z]{1,3}", b) and not _NOT_A_CODE.fullmatch(b)}
    return bool(pairs(mine) & pairs(theirs))


def as_written(code: str, text: str) -> str:
    """The number as the text spells it: "75s30b" -> "K-75S30B"."""
    m = re.search(r"(?:\b[A-Za-z]{1,4}-?)?" + r"[\s./_-]?".join(map(re.escape, code)) + r"\b", text or "", re.I)
    return m.group(0).upper() if m else code.upper()


_LABEL = r"(?:item\s+)?model\s*(?:number|name|no\.?|id|code)|manufacturer\s+part\s+number"
_PAGE_MODEL_RES = (
    re.compile(rf">\s*(?:{_LABEL})[\s:]*(?:<[^>]*>[\s:]*){{1,12}}([a-z0-9][a-z0-9 ()./_+-]{{2,48}})\s*<", re.I),
    # Flipkart and Croma keep the specification table as JSON
    re.compile(r'"value":\{"text":"model (?:name|number)"', re.I),
    re.compile(r'"value":"([^"]{3,48})"\}\],"name":"model (?:name|number)"', re.I),
)


def page_model(html: str) -> str | None:
    """The model number a product page states in its specification table, as written there."""
    for pattern in _PAGE_MODEL_RES:
        for m in pattern.finditer(html or ""):
            if m.groups():
                value = m.group(1)
            else:  # the value stands just before its label
                before = re.findall(r'"text":\["([^"]{3,48})"\]', html[max(0, m.start() - 400): m.start()])
                value = before[-1] if before else ""
            value = " ".join(value.split())
            if re.search(r"\d", value) and re.search(r"[a-z]", value, re.I):
                return value
    return None


_PAGE_COLOUR_RES = (
    re.compile(r">\s*(?:brand\s+)?colou?r(?:\s+name)?[\s:]*(?:<[^>]*>[\s:]*){1,12}([a-z][a-z ()/-]{2,30})\s*<", re.I),
    re.compile(r'"value":"([a-z][a-z ()/-]{2,30})"\}\],"name":"(?:brand )?colou?r(?: name)?"', re.I),
)


def page_colour(html: str, product: dict | None = None) -> str | None:
    """The colour a page states for its product: in its structured data, else in its specification table.
    A page that states several (a comparison table, a list of choices) settles nothing."""
    from app.matching.normalize import normalize_color

    stated = (product or {}).get("color")
    if isinstance(stated, str) and stated.strip() and not re.search(r"[,|;]", stated):
        return " ".join(stated.split())
    found = {canon: " ".join(raw.split()) for pattern in _PAGE_COLOUR_RES for raw in pattern.findall(html or "")
             if (canon := normalize_color(raw)[0])}
    return next(iter(found.values())) if len(found) == 1 else None


# "Ultra HD", "Ultra Slim" and "Triluminos Pro" describe a feature, not the model's tier
_ULTRA_FEATURE = re.compile(r"\bultra[\s-]*(?:hd|uhd|high|slim|fast|wide|short|soft|clear|light|thin|quiet|bright|violet|smooth|fine|pure|sharp|compact|durable|low|pixel)\w*", re.I)


_LENS_OR_RADIO = re.compile(r"\bf\s?/\s?\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?\s*[GE]?\b|\b(?:2\.4|5\.8)\s*G(?:Hz)?\b", re.I)


def without_apertures(title: str) -> str:
    """"f/3.5-5.6G" on a lens and "2.4G" on a keyboard are not grams."""
    return _LENS_OR_RADIO.sub(" ", title or "")


def lenses(title: str) -> str | None:
    """Which lenses a camera title includes: "18-140 mm", "body only", or None when it does not say."""
    title = title or ""
    if not re.search(r"\b(?:camera|dslr|slr|mirrorless|lens|lenses|body)\b", title, re.I):
        return None
    found = {f"{a}-{b}" for a, b in re.findall(r"(\d{1,3})\s*-\s*(\d{2,3})\s*mm\b", title, re.I)}
    found |= {f"{a}-{b}" for a, b in re.findall(r"\bSELP?(\d{2})(\d{2,3})\b", title)}  # Sony writes 16-50 mm as SELP1650
    found |= set(re.findall(r"\b(\d{2,3})\s*mm\s*(?:f\s?/|lens\b)", title, re.I)) - {n for f in found for n in f.split("-")}
    if found:
        return " + ".join(sorted(found, key=lambda f: int(f.split("-")[0]))) + " mm"
    return "body only" if re.search(r"\bbody\s+only\b|\bonly\s+body\b|\bwithout\s+lens\b", title, re.I) else None


def tier_text(title: str) -> str:
    """The part of a title where a word like Pro or Ultra names the model."""
    return _ULTRA_FEATURE.sub(" ", re.split(r"\s\|\s|\bwith\b", title or "", maxsplit=1, flags=re.I)[0])


# "Ice Cream Sandwich Tee" is no cream shirt and "Green Tea" no green item: here the colour word names a thing
_THING_WITH_A_COLOUR = re.compile(
    r"\b(?:(?:ice|face|hand|body|foot|cold|day|night|shaving|sun|butter|fresh|sour|hair|eye|moisturi[sz]ing|whitening|fairness)[\s-]+cream"
    r"|cream[\s-]+(?:biscuits?|cheese|rolls?|wafers?|cookies?)|(?:green|black|white|red|blue)[\s-]+(?:tea|coffee|pepper|chana|gram|rice|wine|cardamom|tooth\w*|berry)"
    r"|(?:olive|mint|orange|peach|coral|rose)[\s-]+(?:oil|juice|water|leaves|flavou?r|candy|syrup)|(?:gold|silver)[\s-]+(?:coin|loan|foil)"
    r"|(?:gold|silver|orange|black|blue)[\s-]+(?:edition|label|series|friday|star))\b", re.I)


def without_named_colours(title: str) -> str:
    return _THING_WITH_A_COLOUR.sub(" ", title or "")


def colour_is_only_a_name(title: str, colour: str | None) -> bool:
    """The title has this colour word, but only inside the name of a thing."""
    word = rf"\b{re.escape((colour or '').strip())}\b"
    return bool((colour or "").strip()) and re.search(word, title or "", re.I) is not None and re.search(word, without_named_colours(title), re.I) is None
