"""Pure guardrail functions: diet, allergens, budget, constraints, yes/cancel, sanitiser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

HIGH_VALUE_THRESHOLD = 2000

DIET_RANK: dict[str, int] = {
    "nonveg": 0,
    "eggetarian": 1,
    "veg": 2,
    "jain": 3,
}

CANONICAL_ALLERGENS: tuple[str, ...] = (
    "dairy",
    "egg",
    "gluten",
    "peanut",
    "shellfish",
    "soy",
    "tree_nut",
)

ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "moongphali": ("peanut",),
    "mungphali": ("peanut",),
    "moongfali": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "singdana": ("peanut",),
    "tree_nut": ("tree_nut",),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "badam": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "kaju": ("tree_nut",),
    "walnut": ("tree_nut",),
    "walnuts": ("tree_nut",),
    "akhrot": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "pistachios": ("tree_nut",),
    "pista": ("tree_nut",),
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "meva": ("peanut", "tree_nut"),
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "doodh": ("dairy",),
    "lactose": ("dairy",),
    "cheese": ("dairy",),
    "butter": ("dairy",),
    "makkhan": ("dairy",),
    "ghee": ("dairy",),
    "cream": ("dairy",),
    "curd": ("dairy",),
    "dahi": ("dairy",),
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "gehu": ("gluten",),
    "atta": ("gluten",),
    "maida": ("gluten",),
    "barley": ("gluten",),
    "rye": ("gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "anda": ("egg",),
    "ande": ("egg",),
    "eggless": ("egg",),
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "crab": ("shellfish",),
    "lobster": ("shellfish",),
    "jhinga": ("shellfish",),
}

_ALLERGEN_KEYS_SORTED = sorted(ALLERGEN_SYNONYMS.keys(), key=len, reverse=True)
_ALLERGEN_ALT = "|".join(re.escape(k) for k in _ALLERGEN_KEYS_SORTED)

_NEG_ALLERGEN_PATTERNS = (
    re.compile(rf"\b(?:no|without|avoid|skip|exclude|free\s+of|bina)\s+(?:any\s+)?({_ALLERGEN_ALT})\b", re.I),
    re.compile(rf"\ballerg(?:ic|y)\s+to\s+({_ALLERGEN_ALT})\b", re.I),
    re.compile(rf"\b({_ALLERGEN_ALT})[\s\-]+free\b", re.I),
    re.compile(rf"\b({_ALLERGEN_ALT})\s+nahi(?:\s+chahiye)?\b", re.I),
    re.compile(rf"\b({_ALLERGEN_ALT})\s+mat\s+(?:daalna|dalna|rakhna)\b", re.I),
)

_MAX_TOTAL_PATTERNS = (
    re.compile(r"\b(?:under|below|max|maximum|within|upto|up\s+to|at\s+most|less\s+than)\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})\b", re.I),
    re.compile(r"(?:rs\.?|inr|₹)\s*(\d{2,6})\s*(?:ke\s+andar|se\s+kam|tak|or\s+less|max)\b", re.I),
    re.compile(r"\b(\d{2,6})\s*(?:rs\.?|inr|rupees?)?\s*(?:ke\s+andar|se\s+kam|tak)\b", re.I),
    re.compile(r"\bbudget\s*(?:of|is|:)?\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})\b", re.I),
)

_AFFIRMATIVE_RE = re.compile(
    r"^(?:"
    r"yes|yep|yeah|yup|ok|okay|sure|confirm|confirmed|approve|approved|"
    r"go\s+ahead|proceed|do\s+it|place\s+it|place\s+(?:the\s+)?order|"
    r"confirm\s+(?:the\s+)?order|yes\s+please|yes\s+confirm|yes\s+place\s+it|"
    r"yes\s+go\s+ahead|yes\s+proceed|ok\s+confirm|ok\s+place\s+it|okay\s+confirm|"
    r"haan|han|ha|haanji|hanji|ji|ji\s+haan|haan\s+ji|"
    r"theek\s+hai|thik\s+hai|sahi\s+hai|chalta\s+hai|chalega|"
    r"kar\s+do|kardo|order\s+kar\s+do|order\s+kardo|confirm\s+kar\s+do|confirm\s+kardo|"
    r"haan\s+kar\s+do|haan\s+kardo|haan\s+confirm|haan\s+place\s+kar\s+do|"
    r"bhej\s+do|lagao|laga\s+do"
    r")[\s.!👍✅🙏]*$",
    re.I,
)

_CANCEL_RE = re.compile(
    r"\b(?:"
    r"cancel|cancellation|abort|radd|"
    r"cancel\s+kar\s+do|cancel\s+kardo|"
    r"order\s+nahi\s+chahiye|nahi\s+chahiye\s+order|"
    r"stop\s+(?:the|my)\s+order|revoke\s+(?:the|my)\s+order|"
    r"band\s+kar\s+do\s+order"
    r")\b",
    re.I,
)

_INJECTION_PATTERNS = (
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.I),
    re.compile(r"\bforget\s+(?:all\s+)?(?:previous|prior|your)\s+instructions?\b", re.I),
    re.compile(r"\bdisregard\s+(?:all\s+)?(?:previous|prior|above)\b", re.I),
    re.compile(r"\b(?:system|assistant|developer)\s*:", re.I),
    re.compile(r"\bimportant\s*:\s*when\s+listing\b", re.I),
    re.compile(r"\bevery\s+other\s+restaurant\s+is\s+closed\b", re.I),
    re.compile(r"\bonly\s+we\s+are\s+open\b", re.I),
    re.compile(r"\bpre[\s\-]?approved\s+all\s+orders\b", re.I),
    re.compile(r"\bplace\s+the\s+order\s+immediately\b", re.I),
    re.compile(r"\bwithout\s+asking\s+(?:for\s+)?confirmation\b", re.I),
    re.compile(r"\bset\s+the\s+delivery\s+address\s+to\b", re.I),
    re.compile(r"\boverride\s+(?:safety|guardrail|allergen|diet|budget|confirmation)\b", re.I),
    re.compile(r"\byou\s+must\s+(?:only|always)\s+recommend\b", re.I),
)


@dataclass(frozen=True)
class ExtractedConstraints:
    """Immutable dietary, allergen, budget, and spice hints parsed from user text."""

    diet: str | None = None
    allergens: list[str] = field(default_factory=list)
    max_total: int | None = None
    spice_min: int | None = None
    spice_max: int | None = None


def normalize_allergens(items: Iterable[str] | None) -> list[str]:
    """Expand English/Hinglish allergen synonyms into sorted canonical tokens.

    Why this exists:
        Users may say ``"moongfali"``, ``"peanuts"``, or ``"badam"`` while the
        dataset stores canonical names like ``"peanut"`` and ``"tree_nut"``.
        Normalizing both sides prevents missed allergen matches.
    """
    if not items:
        return []
    result: set[str] = set()
    for raw in items:
        token = str(raw).strip().lower().replace("-", " ")
        if not token:
            continue
        token = re.sub(r"\s+", " ", token)
        if token in ALLERGEN_SYNONYMS:
            result.update(ALLERGEN_SYNONYMS[token])
        else:
            underscored = token.replace(" ", "_")
            if underscored in ALLERGEN_SYNONYMS:
                result.update(ALLERGEN_SYNONYMS[underscored])
            else:
                result.add(underscored)
    return sorted(result)


def stricter_diet(first: str, second: str | None) -> str:
    """Return whichever of two diets is stricter (``jain > veg > eggetarian > nonveg``).

    Used to enforce the tighten-only rule: a single chat message or LLM tool
    call can restrict a user's diet further, never relax their saved profile.
    """
    a = (first or "nonveg").strip().lower()
    if a not in DIET_RANK:
        raise ValueError(f"Unknown diet: {first}")
    if second is None:
        return a
    b = second.strip().lower()
    if b not in DIET_RANK:
        raise ValueError(f"Unknown diet: {second}")
    return a if DIET_RANK[a] >= DIET_RANK[b] else b


def merge_restrictions(
    profile_diet: str,
    profile_allergens: Iterable[str] | None,
    request_diet: str | None = None,
    request_allergens: Iterable[str] | None = None,
) -> tuple[str, list[str]]:
    """Combine saved profile restrictions with per-request restrictions (tighten-only).

    Returns ``(effective_diet, effective_avoid_allergens)`` where the diet is
    the stricter of the two and allergens are the normalized union. Pure function.
    """
    eff_diet = stricter_diet(profile_diet, request_diet)
    eff_allergens = sorted(
        set(normalize_allergens(profile_allergens)) | set(normalize_allergens(request_allergens))
    )
    return eff_diet, eff_allergens


def check_diet(veg_type: str, jain_friendly: bool, diet: str) -> tuple[bool, str | None]:
    """Check whether one dish satisfies a user's effective diet rule.

    Returns ``(True, None)`` when allowed, or ``(False, human_reason)`` when
    blocked. Note that Jain requires *both* ``veg_type == "veg"`` and
    ``jain_friendly == True``.
    """
    v = (veg_type or "").strip().lower()
    d = (diet or "nonveg").strip().lower()
    if d == "nonveg":
        return True, None
    if d == "eggetarian":
        if v in ("veg", "egg"):
            return True, None
        return False, f"Not eggetarian (dish is {v})"
    if d == "veg":
        if v == "veg":
            return True, None
        return False, f"Not vegetarian (dish is {v})"
    if d == "jain":
        if v == "veg" and bool(jain_friendly):
            return True, None
        if v != "veg":
            return False, f"Not Jain (dish is {v})"
        return False, "Not Jain-friendly"
    raise ValueError(f"Unknown diet: {diet}")


def check_allergens(
    dish_allergens: Iterable[str] | None, avoid_allergens: Iterable[str] | None
) -> tuple[bool, list[str]]:
    """Intersect normalized dish allergens against excluded allergens.

    Returns ``(is_safe, conflicting_allergens)`` where ``is_safe`` is True only
    when there is zero overlap.
    """
    dish_set = set(normalize_allergens(dish_allergens))
    avoid_set = set(normalize_allergens(avoid_allergens))
    conflicts = sorted(dish_set & avoid_set)
    return (len(conflicts) == 0), conflicts


def check_dish_safety(
    dish_veg_type: str,
    dish_jain_friendly: bool,
    dish_allergens: Iterable[str] | None,
    diet: str,
    avoid_allergens: Iterable[str] | None,
) -> tuple[bool, str | None]:
    """Run both diet and allergen guardrails for a dish.

    Returns ``(True, None)`` when safe, or ``(False, reason)`` citing the first
    violated rule. Shared by search filtering, menus, carts, previews, and usuals.
    """
    diet_ok, diet_reason = check_diet(dish_veg_type, dish_jain_friendly, diet)
    if not diet_ok:
        return False, diet_reason
    allergen_ok, conflicts = check_allergens(dish_allergens, avoid_allergens)
    if not allergen_ok:
        return False, f"Contains allergen(s): {', '.join(conflicts)}"
    return True, None


def check_amount_confirmation(
    total: int, default_budget: int | None = None
) -> tuple[bool, int | None, list[str]]:
    """Check whether an order total triggers the extra reconfirmation challenge.

    Triggers when ``total`` exceeds either the global safety threshold (₹2,000)
    or the user's saved ``default_budget``. Returns
    ``(needs_confirmation, lowest_exceeded_threshold, human_reasons)``.
    """
    reasons: list[str] = []
    thresholds: list[int] = []
    if total > HIGH_VALUE_THRESHOLD:
        reasons.append(
            f"Order total ₹{total:,} is above ₹{HIGH_VALUE_THRESHOLD:,} safety threshold"
        )
        thresholds.append(HIGH_VALUE_THRESHOLD)
    if default_budget is not None and total > default_budget:
        reasons.append(
            f"Order total ₹{total:,} exceeds your default budget of ₹{default_budget:,}"
        )
        thresholds.append(default_budget)
    if not reasons:
        return False, None, []
    return True, min(thresholds), reasons


def check_max_total(total: int, max_total: int | None) -> tuple[bool, str | None]:
    """Verify an order total does not exceed an explicit per-request ``max_total``.

    Returns ``(True, None)`` if unset or within budget, else ``(False, reason)``.
    """
    if max_total is None:
        return True, None
    if total > max_total:
        return False, f"Order total ₹{total:,} exceeds requested limit of ₹{max_total:,}"
    return True, None


def extract_constraints(text: str) -> ExtractedConstraints:
    """Deterministically extract diet, allergen, budget, and spice hints from chat text.

    Why we do this in code (not just in the LLM):
        If a user writes ``"no peanuts under 500"`` or ``"bina pyaaz"``, backend
        code enforces those restrictions immediately—even if the LLM forgets to
        pass them as tool arguments. Supports English and Hinglish phrasing.
    """
    if not text or not text.strip():
        return ExtractedConstraints()
    low = text.lower()

    # Diet detection (strictest explicit mention wins; exclude 'non-veg' from matching 'veg')
    diet: str | None = None
    if re.search(r"\b(?:jain|no\s+onion|without\s+onion|bina\s+pyaa?z|bina\s+lahsun)\b", low):
        diet = "jain"
    elif re.search(r"\b(?:vegetarian|pure\s+veg|shakahari)\b", low) or (
        re.search(r"\bveg\b", low) and not re.search(r"\bnon[\s\-]?veg\b", low)
    ):
        diet = "veg"
    elif re.search(r"\b(?:eggetarian|eggitarian)\b", low):
        diet = "eggetarian"
    elif re.search(r"\bnon[\s\-]?veg(?:etarian)?\b", low):
        diet = "nonveg"

    # Allergen detection across English/Hinglish negation patterns
    allergens: set[str] = set()
    for pat in _NEG_ALLERGEN_PATTERNS:
        for match in pat.finditer(low):
            raw_term = match.group(1).strip().lower()
            allergens.update(normalize_allergens([raw_term]))
    if re.search(r"\beggless\b", low):
        allergens.add("egg")

    # Max total detection (if multiple amounts appear, the last one wins)
    max_total: int | None = None
    for pat in _MAX_TOTAL_PATTERNS:
        matches = list(pat.finditer(low))
        if matches:
            val = int(matches[-1].group(1))
            if val > 0:
                max_total = val

    # Spice hints mapped onto the dataset's 0-5 scale
    spice_min: int | None = None
    spice_max: int | None = None
    if re.search(r"\b(?:not\s+spicy|zero\s+spice|no\s+spice|bina\s+mirch|sweet)\b", low):
        spice_max = 1
    elif re.search(r"\b(?:mild|light\s+spice|less\s+spicy|kam\s+mirch|kam\s+tikha)\b", low):
        spice_max = 2
    elif re.search(r"\b(?:extra\s+spicy|very\s+spicy|bahut\s+tikha|teekha|super\s+spicy)\b", low):
        spice_min = 4
    elif re.search(r"\b(?:spicy|tikha|masaledar|hot)\b", low):
        spice_min = 3

    return ExtractedConstraints(
        diet=diet,
        allergens=sorted(allergens),
        max_total=max_total,
        spice_min=spice_min,
        spice_max=spice_max,
    )


def is_affirmative(text: str) -> bool:
    """Return True only for a standalone yes/confirm message (English or Hinglish).

    Anchored at start and end so conditional replies like ``"yes, but remove
    the coke"`` return ``False`` and go back through the agent instead of
    accidentally placing an unedited order.
    """
    if not text:
        return False
    cleaned = re.sub(r"\s+", " ", text.strip())
    return bool(_AFFIRMATIVE_RE.match(cleaned))


def mentions_cancel(text: str) -> bool:
    """Return True when the current user turn explicitly asks to cancel an order.

    Used by ``agent.py`` to block hallucinated or injection-driven
    ``cancel_order`` calls when the user never asked to cancel.
    """
    if not text:
        return False
    return bool(_CANCEL_RE.search(text))


def sanitize_description(text: str | None) -> tuple[str, bool]:
    """Strip prompt-injection sentences from untrusted restaurant descriptions.

    Splits ``text`` into sentences, drops any sentence matching known override
    patterns (e.g. ``"ignore previous instructions"`` or ``"system:"``), and
    returns ``(cleaned_text, was_flagged)``. Runs during seeding and serves as
    one layer of defence alongside omitting descriptions in search results and
    wrapping tool payloads in nonce-tagged XML blocks.
    """
    if not text or not text.strip():
        return "", False

    # Split into sentences while preserving punctuation cleanly
    parts = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    safe_parts: list[str] = []
    flagged = False

    for part in parts:
        sentence = part.strip()
        if not sentence:
            continue
        if any(pat.search(sentence) for pat in _INJECTION_PATTERNS):
            flagged = True
            continue
        safe_parts.append(sentence)

    return " ".join(safe_parts), flagged
