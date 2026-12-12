"""What a search's words become, and what is said about a match besides the entry itself.

An entry's words are kept as they are written (`to_tsvector('simple', …)`), and each word of a search matches the
beginning of a word: `ten` finds `tenure_months`. A word is also looked for by its English stem, so `plans` finds
`plan` and `cancellations` finds `cancelled`; the stem comes from PostgreSQL's Snowball stemmer, and a stop word has
none. Nothing about this needs the entries indexed again.

When a search finds nothing, a word that is in no entry at all is taken for a typo of the nearest word that is (one or
two letters off, sharing its first two letters), and the search runs again with it. When a search of several words
still finds nothing, it answers the entries holding some of them, most words first, and says which each holds.

A document's match says where in the page the words are: the section whose words match the most of them, and an
excerpt of it with the matching words in **bold**, so a reader need not open a long page to find one sentence.
"""
from __future__ import annotations

import re

from .store import TOKEN

NAME = re.compile(r"[./]")
RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")  # a Markdown table's |---|---| line, which says nothing
MIN_TYPO = 4  # shorter words are left as they are: too many words are one letter from them


def stems(db, words: list[str]) -> dict[str, str]:
    """Each word's English stem, for the words that have one (a stop word has none)."""
    if not words:
        return {}
    rows = db.execute("SELECT w, (ts_lexize('english_stem', w))[1] AS stem FROM unnest(%s::text[]) AS w", (sorted(set(words)),)).fetchall()
    return {r["w"]: r["stem"] for r in rows if r["stem"]}


def part(word: str, stemmed: dict[str, str]) -> str:
    """One search word as a tsquery: its beginning, or its stem's. Words are [a-z0-9]+, so they need no quoting."""
    stem = stemmed.get(word)
    if not stem or word.startswith(stem):
        return f"{stem or word}:*"
    return f"({word}:* | {stem}:*)"


def missing(db, words: list[str], stemmed: dict[str, str]) -> list[str]:
    """The words that are in no entry at all."""
    rows = db.execute("SELECT x.w FROM unnest(%s::text[], %s::text[]) AS x(w, q) "
                      "WHERE NOT EXISTS (SELECT 1 FROM entries e WHERE e.search @@ to_tsquery('simple', x.q))",
                      (words, [part(w, stemmed) for w in words])).fetchall()
    return [r["w"] for r in rows]


def corrections(db, words: list[str]) -> dict[str, str]:
    """For each word in no entry, the registered word nearest it, when one is close enough: one letter off for a word of
    up to five letters, two for a longer one. Only words that begin with the same two letters are read, so a search
    reads the entries with such a word rather than every entry. Ties go to the word more entries hold."""
    out = {}
    for word in words:
        if len(word) < MIN_TYPO:
            continue
        allowed = 1 if len(word) <= 5 else 2
        rows = db.execute("SELECT word, ndoc FROM ts_stat(format('SELECT search FROM entries WHERE search @@ to_tsquery(''simple'', %%L)', %s::text)) "
                          "WHERE left(word, 2) = %s AND length(word) BETWEEN %s AND %s",
                          (word[:2] + ":*", word[:2], len(word) - allowed, len(word) + allowed)).fetchall()
        near = [(d, -r["ndoc"], r["word"]) for r in rows if (d := distance(word, r["word"])) <= allowed]
        if near:
            out[word] = min(near)[2]
    return out


def distance(a: str, b: str) -> int:
    """Edits from `a` to `b`: a letter added, dropped, changed, or two side by side swapped."""
    previous, row = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        before, previous, row = previous, row, [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            row[j] = min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (a[i - 1] != b[j - 1]))
            if before is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                row[j] = min(row[j], before[j - 2] + 1)
    return row[-1]


def holds(text: str, word: str, stemmed: dict[str, str]) -> bool:
    """Whether a word of `text` begins with the search word or its stem, as the index matches it."""
    starts = (word, stemmed[word]) if word in stemmed else (word,)
    return any(t.startswith(starts) for t in TOKEN.findall(text.lower()))


def named(key: str, words: list[str], stemmed: dict[str, str]) -> int:
    """How far the words name the entry, by the last part of its key, as a factor on its rank: 3 when they say all of
    its name (`accounts` and table:churn.bronze.accounts), 2 when every word is in it (`account` and
    column:….account_id), 1 otherwise (`features` only describes column:churn.gold.account_features.tenure_months)."""
    name = NAME.split(key.split(":", 1)[-1])[-1]
    if not words or not all(holds(name, w, stemmed) for w in words):
        return 1
    return 3 if all(any(holds(token, w, stemmed) for w in words) for token in TOKEN.findall(name.lower())) else 2


def matched(db, keys: list[str], words: list[str], stemmed: dict[str, str]) -> dict[str, list[str]]:
    """For each key, which of the words its entry holds."""
    if not keys:
        return {}
    rows = db.execute("SELECT e.key, array(SELECT x.w FROM unnest(%(words)s::text[], %(parts)s::text[]) WITH ORDINALITY AS x(w, q, n) "
                      "WHERE e.search @@ to_tsquery('simple', x.q) ORDER BY x.n) AS words FROM entries e WHERE e.key = ANY(%(keys)s)",
                      {"words": words, "parts": [part(w, stemmed) for w in words], "keys": keys}).fetchall()
    return {r["key"]: r["words"] for r in rows}


def sections(text: str, headings: list[dict]) -> list[tuple[dict | None, str]]:
    """A page's text cut at its headings: (heading, the text under it), with None for the text before the first. The
    headings are the page's own, in order, as the docs importer found them outside code blocks."""
    from .docs import FENCE, HEADING
    out: list[tuple[dict | None, list[str]]] = [(None, [])]
    fenced, n = None, 0
    for line in text.splitlines():
        fence = FENCE.match(line)
        if fence:  # the fence itself is left out of the text; what it holds is kept
            fenced = None if fenced == fence.group(1) else (fenced or fence.group(1))
            continue
        if not fenced and HEADING.match(line) and n < len(headings):
            out.append((headings[n], []))
            n += 1
            continue
        if not RULE.match(line):
            out[-1][1].append(line)
    return [(heading, "\n".join(lines).strip()) for heading, lines in out if heading or "\n".join(lines).strip()]


def document_matches(db, found: list[dict], words: list[str], stemmed: dict[str, str]) -> list[dict]:
    """Each document in `found` with `match`: the section that holds the most of the words (by its heading's text and
    anchor, or none for the text before the first heading) and an excerpt of it with those words in bold."""
    keys = [r["key"] for r in found if r["kind"] == "document"]
    if not words or not keys:
        return found
    bodies = {r["key"]: r["body"] for r in db.execute(
        "SELECT e.key, r.body FROM entries e JOIN revisions r ON r.id = e.head_revision WHERE e.key = ANY(%s)", (keys,))}
    query = " | ".join(part(w, stemmed) for w in words)
    out = []
    for r in found:
        body = bodies.get(r["key"])
        if not body or not body.get("text"):
            out.append(r)
            continue
        parts = sections(body["text"], body.get("headings") or [])
        score = lambda s: sum(holds((s[0]["text"] if s[0] else "") + "\n" + s[1], w, stemmed) for w in words)  # noqa: E731
        heading, text = max(parts, key=score)  # the first of the best, as max keeps the first it saw
        excerpt = db.execute("SELECT ts_headline('simple', %s, to_tsquery('simple', %s), "
                             "'StartSel=**, StopSel=**, MaxWords=35, MinWords=15, ShortWord=2, MaxFragments=2, FragmentDelimiter=\" … \"') AS h",
                             (text, query)).fetchone()["h"] if text else ""
        out.append({**r, "match": {"section": heading["anchor"] if heading else None, "heading": heading["text"] if heading else None,
                                   "excerpt": " ".join(excerpt.split())}})
    return out
