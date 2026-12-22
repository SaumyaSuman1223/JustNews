"""Words that send a comment to the review queue (docs/COMMENTS_PLAN.md).

Nothing here is refused outright: a match only means a person looks before the
comment shows. All the lists apply to every comment, whatever language it is
marked as, because readers mix them - Hindi typed in Latin letters most of all.
A word that is ordinary in one language stays off the list of another.

Matching is on whole words, so "Scunthorpe" and "class" pass.
"""

from __future__ import annotations

import re
import unicodedata

_ENGLISH = """
fuck fucks fucked fucker fuckers fucking motherfucker shit bullshit bitch bitches
cunt cunts asshole assholes bastard bastards whore whores slut sluts faggot faggots
fag fags nigger niggers nigga retard retards retarded tranny trannies kike kikes
paki pakis spic spics kys rapist
"""
_SPANISH = """
puta putas puto putos hijueputa hijoputa mierda joder gilipollas cabron cabrones
pendejo pendejos pendeja maricon maricones marica sudaca sudacas
coño malparido
"""
_HINDI = """
चूतिया चुतिया मादरचोद बहनचोद भोसड़ी भोसड़ीके गांडू गाण्डू रंडी रण्डी हरामी
हरामज़ादा हरामजादा कमीना भड़वा कटुआ भंगी चमार
chutiya chutiye madarchod behenchod bhenchod bsdk bhosdike gandu randi harami
haramzada bhadwa katua bhangi
"""


def _fold(text: str) -> str:
    """Lower case, without accents or the Hindi dot, so spelling variants of
    one word match one entry. What changes the word stays: Hindi vowel signs,
    and the Spanish tilde that keeps "cono" (a cone) apart from its neighbour."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    kept = (
        c
        for c in decomposed
        if c == "\u0303" or not ("\u0300" <= c <= "\u036f" or c in "\u093c\u200c\u200d")
    )
    return unicodedata.normalize("NFC", "".join(kept))


# \w leaves out Hindi vowel signs, which are marks, so a word is a run of
# word characters and Devanagari signs together.
_WORD = re.compile("[\\w\u0900-\u0963]+")
_LISTED = frozenset(_WORD.findall(_fold(f"{_ENGLISH} {_SPANISH} {_HINDI}")))


def has_listed_word(text: str) -> bool:
    return not _LISTED.isdisjoint(_WORD.findall(_fold(text)))
