from __future__ import annotations

from .boolean import equivalent_outputs


def verify_equiv(before, after):
    return equivalent_outputs(before, after)

