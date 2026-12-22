"""Conservative topic support AFTER authorization; never a substitute for entailment."""

import re
import unicodedata
from dataclasses import dataclass

from aegis.core.context import EvidenceSupportPolicy
from aegis.core.contracts import validate_contract
from aegis.core.errors import InvalidInputError
from aegis.rag.retrieval import terms


@dataclass(frozen=True)
class TopicSupport:
    supported: bool
    required_terms: tuple[str, ...]
    missing_terms: tuple[str, ...]


def topic_support(query: str, text: str, policy: EvidenceSupportPolicy) -> TopicSupport:
    """All non-stopword query anchors must occur, allowing configured phrase aliases.

    Unknown topics conservatively abstain. This can reject valid paraphrases and
    does NOT prove that a matching passage answers the question. It cannot add
    sources, read hidden data, relax grants or override a current-access check.
    """
    policy = validate_contract(EvidenceSupportPolicy, policy)
    if not query.strip() or len(query) > 4096 or len(text) > 100_000:
        raise InvalidInputError()
    aliases: dict[str, str] = {}
    for index, group in enumerate(policy.synonym_groups):
        for phrase in group:
            key = unicodedata.normalize("NFC", phrase).casefold().strip()
            if key in aliases:
                raise InvalidInputError()
            aliases[key] = f"topic{index}"

    def normalize(value: str) -> frozenset[tuple[str, str]]:
        value = unicodedata.normalize("NFC", value).casefold()
        matched: set[tuple[str, str]] = set()
        # Typed anchors cannot collide with literal text such as "topic0".
        if aliases:
            expression = "|".join(re.escape(key) for key in sorted(aliases, key=len, reverse=True))

            def collect(match: re.Match[str]) -> str:
                matched.add(("alias", aliases[match.group()]))
                return " "

            value = re.sub(r"(?<!\w)(?:" + expression + r")(?!\w)", collect, value)
        return frozenset(matched | {("literal", term) for term in terms(value)})

    ignored = terms(" ".join(policy.ignored_terms))
    wanted = normalize(query) - {("literal", term) for term in ignored}
    missing = wanted - normalize(text)
    return TopicSupport(
        bool(wanted) and not missing,
        tuple(": ".join(pair) for pair in sorted(wanted)),
        tuple(": ".join(pair) for pair in sorted(missing)),
    )
