"""Open a store with an installed Wonka and check its database reaches the head.

CI runs it with the built wheel and inside the container image, so a release
that leaves out the schema revisions fails before it ships:

    python scripts/check_installed_store.py <empty-folder>
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from wonka.store import DATABASE, open_store
from wonka.store.schema import head


def main(workspace: Path) -> int:
    open_store(workspace, workspace / DATABASE).save_baseline("acme/widgets", "abc")
    with closing(sqlite3.connect(workspace / DATABASE)) as database:
        (revision,) = database.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
    if revision != head():
        print(f"wonka.db is at revision {revision}, not {head()}.", file=sys.stderr)
        return 1
    print(f"wonka.db is at revision {revision}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
