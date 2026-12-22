"""SP partial reports. They never enter the numeric or attribution data sets."""
from __future__ import annotations

from v6_partial_brand import PRODUCT, save as _save, with_partial as _read


def save(db,scope,day,pages,totals):
    return _save(db,scope,day,pages,totals,layout=PRODUCT)


def with_partial(db,ctx,profile,first,last,selected):
    return _read(db,ctx,profile,first,last,selected,layout=PRODUCT)
