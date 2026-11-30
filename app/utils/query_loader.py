import os
import toml
from functools import lru_cache

_APP_DIR = os.path.dirname(os.path.dirname(__file__))  # app/

# Every folder that may hold *.toml query files. Shared queries live in
# app/queries; each feature package keeps its own queries next to its code.
_QUERY_DIRS = [
    os.path.join(_APP_DIR, "queries"),
    os.path.join(_APP_DIR, "pagebuilder", "queries"),
    os.path.join(_APP_DIR, "dmoc", "queries"),
]


def load_queries():
    all_queries = {}

    for base_path in _QUERY_DIRS:
        if not os.path.isdir(base_path):
            continue
        for filename in sorted(os.listdir(base_path)):
            if filename.endswith(".toml"):
                data = toml.load(os.path.join(base_path, filename))
                all_queries.update(data)

    return all_queries