"""Readable, short, URL-safe Alembic ids: "amber-otter-42".

40 words x 40 words x 90 numbers = 144,000 ids. The store retries on a
collision, so an id is unique on this Sprite.
"""

import re
import secrets

ADJECTIVES = [
    "amber",
    "auburn",
    "brave",
    "bright",
    "calm",
    "clever",
    "copper",
    "coral",
    "crisp",
    "dapper",
    "dusky",
    "eager",
    "fern",
    "gentle",
    "golden",
    "hazel",
    "honey",
    "ivory",
    "jolly",
    "keen",
    "lively",
    "lucky",
    "maple",
    "mellow",
    "merry",
    "misty",
    "nimble",
    "olive",
    "plucky",
    "quiet",
    "rosy",
    "rusty",
    "sage",
    "silver",
    "snug",
    "spry",
    "sunny",
    "tawny",
    "velvet",
    "witty",
]

ANIMALS = [
    "badger",
    "beaver",
    "bison",
    "crane",
    "robin",
    "deer",
    "dove",
    "egret",
    "falcon",
    "ferret",
    "finch",
    "fox",
    "gecko",
    "goose",
    "hare",
    "heron",
    "ibis",
    "jay",
    "koala",
    "lark",
    "lemur",
    "lynx",
    "marten",
    "mole",
    "moose",
    "newt",
    "otter",
    "owl",
    "panda",
    "puffin",
    "quail",
    "raven",
    "seal",
    "shrew",
    "stoat",
    "swan",
    "tapir",
    "toad",
    "vole",
    "wren",
]

ID_RE = re.compile(r"^[a-z]{2,10}-[a-z]{2,10}-[1-9][0-9]$")


def new_id(taken=()):
    taken = set(taken)
    for _ in range(200):
        aid = f"{secrets.choice(ADJECTIVES)}-{secrets.choice(ANIMALS)}-{10 + secrets.randbelow(90)}"
        if aid not in taken:
            return aid
    raise RuntimeError("no free Alembic id")


def valid_id(aid):
    return bool(aid) and bool(ID_RE.match(aid))
