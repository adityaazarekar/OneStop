"""Read the selected consumable, keeping per-item amounts separate from pack totals."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from app.matching.normalize import normalize_quantity


_FOOD = re.compile(
    r"\b(?:whey|protein(?:s| powder| bars?| shake)?|mass gainer|creatine|pre[- ]workout|bcaa|"
    r"toothpaste|tooth paste|mouthwash|colgate|oats|muesli|granola|peanut butter|yogh?urt|"
    r"ice cream|biscuits?|cookies|snacks?|chips|milkshake|chocolate|cereal|juice|coffee|"
    r"milk|soda|drinks?|noodles|popcorn|curd|flavou?rs?)\b", re.I)
_MEASURE = re.compile(
    r"(?<![\w.,])(?:(\d{1,3})\s*[x×*]\s*)?(\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+|\d{1,7}(?:\.\d{1,4})?)\s*"
    r"(kgs?|kilograms?|g|gm|gms|grams?|mg|ml|l|ltr|litres?|liters?|oz)"
    r"(?:\s*[x×*]\s*(\d{1,3}))?(?!\w)", re.I)
_COUNT = re.compile(
    r"\b(?:pack|set|combo|box|bundle|multipack)(?:\s+pack)?\s*(?:of|:|-)\s*(\d{1,3})\b(?!\s*(?:g|kg|ml|l)\b)"
    r"|\b(\d{1,3})\s*[- ]?\s*(?:packs?|tubes?|pouches?|jars?|tubs?|bottles?|sachets?|units?|pieces|pcs)\b", re.I)
_MULTI = re.compile(r"\b(?:combo|bundle|multipack|multi-pack|twin pack|double pack|duo pack)\b", re.I)
_NUTRIENT = re.compile(
    r"^\s*(?:of\s+)?(?:protein(?!\s+(?:powder|bars?|shake))|bcaas?|eaas?|carbs?|sugar|fat|fiber|fibre|"
    r"glutamine|amino acids?|per (?:scoop|serving)|serving size)\b", re.I)
_FLAVOUR = re.compile(
    r"\b(?:unflavou?red|cookies? (?:and )?cream|(?:double rich|double|rich|milk|dark|white|smooth|"
    r"belgian|swiss|dutch|triple|creamy|delicious|hazelnut|peanut butter) chocolate|"
    r"chocolate (?:brownie|fudge|hazelnut|peanut butter|truffle|malt|mocha|milkshake|ice cream)|"
    r"vanilla ice cream|(?:french )?vanilla creme|french vanilla|(?:fresh|cool|icy|strong|pepper|spearmint) mint|"
    r"salted caramel|cold coffee|cafe mocha|blue raspberry|mixed berries|alphonso mango|"
    r"chocolate|vanilla|strawberry|mango|banana|blueberry|raspberry|butterscotch|caramel|"
    r"mocha|cappuccino|kesar pista|malai kulfi|kulfi|pistachio|mint|peppermint|spearmint|"
    r"lemon|orange|watermelon|pineapple|coconut|masala|elaichi|cardamom|hazelnut|blackcurrant)\b", re.I)


def base_name(title: str) -> str:
    """Remove quantities and flavour from the identity check only. Compare them separately."""
    text = _COUNT.sub(" ", _MEASURE.sub(" ", title))
    text = re.sub(r"\b(?:protein\s+)?per\s+(?:serving|scoop)\b|\b\d+\s+servings?\b", " ", text, flags=re.I)
    text = re.sub(r"\b(?:combo|multi[- ]?pack|twin pack|each|flavou?r)\b", " ", text, flags=re.I)
    return " ".join(_FLAVOUR.sub(" ", text).strip(" +,|()-").split()) or title


def _words(value: str) -> str:
    text = re.sub(r"\bchoco\b", "chocolate", value.casefold().replace("&", " and ").replace("è", "e"))
    text = re.sub(r"\bunflavored\b", "unflavoured", text)
    text = re.sub(r"\bcookies?\s+(?:n|and)\s+cream\b", "cookies and cream", text)
    text = re.sub(r"\bflavou?rs?\b", " ", text)
    return " ".join(re.findall(r"\w+", text))


def _flavours(title: str) -> tuple[str, ...]:
    # Keep arbitrary retailer names such as "Alphonso Delight" when explicitly labelled.
    labelled = re.search(r"\bflavou?r\s*[:=]\s*([^,;|()\[\]\d]{2,60})", title, re.I)
    if labelled:
        return (_words(labelled[1]),)
    flavours = {_words(m[0]) for m in _FLAVOUR.finditer(_words(title))}
    # A named flavour can be more specific than a familiar word inside it.
    for part in re.split(r"[,;|()\[\]]|\s+[-–—]\s+", title):
        if re.fullmatch(r"\s*[a-zA-Z &-]{2,48}\s+flavou?r\s*", part, re.I) and not re.search(
                r"\b(?:whey|powder|protein|toothpaste|combo|pack)\b", part, re.I) and len(flavours) <= 1:
            return (_words(part),)
    if len(flavours) == 1 and re.search(r"\b(?:whey|protein powder|gainer)\b", title, re.I):
        # Keep unfamiliar modifiers in a flavour slot, e.g. "Chocolate Avalanche".
        # The first segment can be a brand followed by a flavour before "Whey Protein".
        for segment in re.split(r"[,;|()\[\]]|\s+[-–—]\s+|\b(?:protein powder|whey protein(?: powder)?|gainer)\b", title, flags=re.I)[1:]:
            option = _words(_MEASURE.sub("", _COUNT.sub("", segment)))
            if (1 < len(option.split()) <= 4 and _FLAVOUR.search(option)
                    and not re.search(r"\b(?:whey|powder|protein|isolate|concentrate|combo|pack|each|total|servings?|with|for|buy|new)\b|\d", option)):
                return (option,)
    if re.search(r"\b(?:whey|protein|shake)\b", title, re.I) and re.search(r"\bcoffee\b", title, re.I):
        if "cold coffee" not in flavours:
            flavours.add("coffee")
    return tuple(sorted(flavours))


@dataclass(frozen=True)
class Consumable:
    flavour: str
    count: int | None
    amount: Decimal | None
    unit: str
    contents: str
    unresolved: tuple[str, ...]

    def completes(self, previous: Consumable) -> bool:
        """All previously known values must still agree when completing a saved listing."""
        return bool(previous.unresolved and not self.unresolved and
                    (not previous.flavour or previous.flavour == self.flavour) and
                    (not previous.count or previous.count == self.count) and
                    (not previous.quantity or previous.quantity == self.quantity) and
                    (not previous.contents or previous.contents == self.contents))

    @property
    def quantity(self) -> str:
        return f"{self.amount} {self.unit}" if self.amount else ""

    @property
    def pack(self) -> str:
        if self.contents and re.search(r"\d", self.contents):
            return self.contents
        if self.count and self.count > 1 and self.amount:
            return f"{self.count} × {self.quantity}"
        return self.quantity or (f"Pack of {self.count}" if self.count else "")

    @property
    def total(self) -> Decimal | None:
        if self.count and self.amount and not {"pack_qty", "unit_size", "contents"}.intersection(self.unresolved):
            return self.count * self.amount
        return None


@lru_cache(maxsize=512)
def _read_amounts(text: str):
    amounts = []
    counts = {int(m[1] or m[2]) for m in _COUNT.finditer(text)}
    if re.search(r"\b(?:twin|duo|double) pack\b|\b(?:pack|combo) of two\b", text, re.I):
        counts.add(2)
    if re.search(r"\b(?:single pack|pack of one)\b", text, re.I):
        counts.add(1)
    for match in _MEASURE.finditer(text):
        before, after = text[:match.start()], text[match.end():]
        if _NUTRIENT.search(after) or re.search(r"\b(?:per|serving size)\s*[:=-]?\s*$", before, re.I):
            continue
        for multiplier in (match[1], match[4]):
            if multiplier:
                counts.add(int(multiplier))
        number = match[2].replace(",", "")
        measure_unit = "kg" if match[3].lower() == "kgs" else match[3]
        value, unit, _ = normalize_quantity(f"{number} {measure_unit}")
        if value and unit:
            total = bool(re.search(r"(?<!colgate )\btotal(?: net)?(?: weight)?\s*[:=-]?\s*$", before, re.I)
                         or re.match(r"\s*(?:in )?total\b", after, re.I))
            amounts.append((value, unit, total, match.start(), match.end()))
    return frozenset(counts), tuple(amounts)


def _is_sum(text: str, amounts: tuple) -> bool:
    return len(amounts) >= 2 and all(
        re.search(r"[+&]|\band\b", text[a[4]:b[3]], re.I)
        for a, b in zip(amounts, amounts[1:])
    )


def read_consumable(title: str, specs: dict | None = None) -> Consumable | None:
    specs = specs or {}
    selected = specs.get("selected_attrs")
    if not isinstance(selected, dict):
        selected = {}

    def field(key):
        choice = selected.get(key)
        if isinstance(choice, dict):
            return str(choice.get("value") or "").strip()
        return str(specs.get(key) or "").strip()

    title = title or ""
    flavour = field("flavour") or field("flavor")
    measure = _MEASURE.search(title)
    multipack = measure and (measure[1] or measure[4] or _MULTI.search(title) or _COUNT.search(title))
    pack_fields = " ".join(field(k) for k in ("pack_size", "size", "net_quantity", "unit_size", "volume", "weight"))
    explicit_pack = (_COUNT.search(title) or _MULTI.search(title) or _COUNT.search(pack_fields)
                     or _MULTI.search(pack_fields) or _MEASURE.search(pack_fields)
                     or any(field(k).isdigit() for k in ("pack_qty", "pack_count", "pack_of", "number_of_items")))
    if not (explicit_pack or flavour or _FOOD.search(title) or specs.get("shelf") == "grocery" or multipack
            or (measure and _FLAVOUR.search(title))):
        return None
    if re.search(r"\b(?:smartphone|iphone|laptop|headphones?|earbuds?|smartwatch|t-shirt|shoes?|mug|maker|machine)\b|\d\s*(?:GB|TB)\b", title, re.I):
        return None

    unresolved = set()
    named = _flavours(title)
    for key in ("size", "pack_size"):
        option = field(key)
        if option and (option_flavours := _flavours(option)):
            if named and named != option_flavours:
                unresolved.add("flavour")
            named = named or option_flavours
    if flavour:
        stated = _words(flavour)
        if named and stated != " + ".join(named) and _flavours(flavour) != named:
            unresolved.add("flavour")
        flavour = " + ".join(named) if len(named) > 1 and _flavours(flavour) == named else stated
    else:
        flavour = " + ".join(named)
    if not flavour and re.search(r"\b(?:whey|protein powder|mass gainer|flavou?r)\b", title, re.I):
        unresolved.add("flavour")
    for key in ("flavour", "flavor", "size", "pack_qty"):
        if key in selected and not field(key):
            unresolved.add({"flavor": "flavour", "size": "unit_size"}.get(key, key))

    counts, amounts = _read_amounts(title)
    counts = set(counts)
    sum_text, items = (title, amounts) if _is_sum(title, amounts) else ("", ())
    sizes = {(n, unit) for n, unit, total, *_ in amounts if not total}
    totals = {(n, unit) for n, unit, total, *_ in amounts if total}
    for key in ("pack_qty", "pack_count", "pack_quantity", "pack_of", "number_of_items", "size",
                "pack_size", "unit_size", "net_quantity", "net_weight", "net_volume", "volume", "weight"):
        value = field(key)
        if not value:
            continue
        if key in ("pack_qty", "pack_count", "pack_quantity", "pack_of", "number_of_items") and value.isdigit():
            counts.add(int(value))
            continue
        extra_counts, extra = _read_amounts(value)
        counts.update(extra_counts)
        if _is_sum(value, extra):
            counts.add(len(extra))
            if not items:
                sum_text, items = value, extra
        for n, unit, total, *_ in extra:
            if key in ("pack_size", "volume") and amounts and re.search(
                    rf"\b{n}\s*{unit}\s+(?:of\s+)?(?:protein|bcaas?|sugar|carbs?)\b", title, re.I):
                continue  # an older saved page may have captured the first nutrition claim
            (totals if total else sizes).add((n, unit))

    # A sum names separate items. Bind each item's name to its own weight before sorting.
    contents = ""
    if items:
        counts.add(len(items))
        parts = re.split(r"\s*\+\s*|\s+(?:&|and)\s+", sum_text, flags=re.I)
        if len(parts) == len(items):
            labels = [_words(_COUNT.sub("", _MEASURE.sub("", part))) for part in parts]
            if len(sizes) > 1 or len(set(filter(None, labels))) > 1:
                contents = " + ".join(sorted(f"{label} {n} {unit}".strip()
                                           for label, (n, unit, *_) in zip(labels, items)))
        else:
            unresolved.add("contents")
    elif len(named) > 1 and re.search(r"\+|\s(?:&|and)\s", title, re.I):
        if re.search(r"\beach\b", title, re.I):
            counts.add(len(named))
        elif not counts:
            # One blended flavour and two separate tubs can share this wording.
            unresolved.add("contents")
    elif re.search(r"\+\s*[a-z]", title, re.I) and not re.search(r"\+\s*(?:free delivery|tax|shipping)\b", title, re.I):
        unresolved.add("contents")
    if not contents and re.search(r"\btoothbrush(?:es)?\b", title, re.I) and re.search(r"\btooth ?paste\b", title, re.I):
        # A brush in the box does not establish the number or weight of the tubes.
        contents = "toothpaste + toothbrush"
        if not counts:
            unresolved.add("pack_qty")
        if not sizes:
            unresolved.add("unit_size")
    if re.search(r"\b(?:assorted|variety pack|mixed flavours?)\b", title, re.I) and len(named) < 2:
        unresolved.add("contents")
    count = next(iter(counts)) if len(counts) == 1 else None
    if not count and (counts or _MULTI.search(title) or _MULTI.search(field("size")) or _MULTI.search(field("pack_size"))):
        unresolved.add("pack_qty")
    elif not counts and sizes and not {"contents", "pack_qty"}.intersection(unresolved):
        count = 1
    if count and count > 1 and len(sizes) == 2 and (len(amounts) == 1 or any(m[1] or m[4] for m in _MEASURE.finditer(title))):
        small, large = sorted(sizes)
        if large == (small[0] * count, small[1]) and not contents:
            sizes.remove(large)
    if not sizes and len(totals) == 1 and not counts and "pack_qty" not in unresolved:
        count = 1
    if count and not sizes and len(totals) == 1 and not contents:
        n, unit = next(iter(totals))
        sizes.add((n / count, unit))
    amount, unit = next(iter(sizes)) if len(sizes) == 1 else (None, "")
    if totals and (not count or not amount or totals != {(count * amount, unit)}):
        unresolved.add("unit_size")
    if not amount and not contents and (sizes or re.search(r"\b(?:whey|protein|toothpaste|soft drink|cola|coke)\b", title, re.I)):
        unresolved.add("unit_size")
    return Consumable(flavour, count, amount, unit, contents, tuple(sorted(unresolved)))
