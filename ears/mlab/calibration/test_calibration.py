"""pytest wrapper: one test per check function, each over its known-answer rows.

The rows are measured when the test runs, not at import: measuring them all during collection cost every pytest
worker about 40 s on CI before any test started.
"""

import checks
import pytest


@pytest.mark.parametrize("fn", checks.ALL, ids=[fn.__name__ for fn in checks.ALL])
def test_known_answers(fn):
    rows = fn()
    assert rows, f"{fn.__name__} measured nothing"
    bad = [
        f"{r['instrument']}::{r['case']}: expected {r['expected']} (±{r['tol']}), measured {r['measured']}"
        for r in rows
        if not r["ok"]
    ]
    assert not bad, "\n".join(bad)
