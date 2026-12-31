"""Select at most one US report date per monitored pair in a four-hour slot."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from v6_metrics import PT
from w3_identity import STORE
from w4_rank_attempt import CATCH_UP_DAYS, DAILY_LIMIT

DAY = timedelta(days=1)
# PT wall time on D+1, never a fixed UTC offset. The shared timer and bids do not
# depend on these gates. Use the next eligible slot until the observation window is approved.
COMPATIBLE = (0, 0)
STABLE_CANDIDATE = (8, 12)
FIRST_HOUR_PT, REVIEW_HOUR_PT = COMPATIBLE


def due(report_day, slot, *, review=False):
    local = slot.astimezone(PT)
    hour = REVIEW_HOUR_PT if review else FIRST_HOUR_PT
    return (report_day not in CATCH_UP_DAYS and
            (local.date(), local.hour) >= (report_day + DAY, hour))


@dataclass
class History:
    """Cache and reservation are two facts about one attempt, not two calls."""
    cache: set = field(default_factory=set)
    claims: set = field(default_factory=set)
    positive: set = field(default_factory=set)
    held: set = field(default_factory=set)

    def choose(self, closed, slot):
        trials = self.cache | self.claims
        # The cache PK does not contain report_day.
        if any(t >= slot for _, t in trials):
            return None
        unresolved = {d for d, _ in self.claims - self.cache}
        candidates = []
        for day in (closed - 2 * DAY, closed - DAY, closed):
            if day in self.positive or day in unresolved or day in self.held:
                continue
            count = sum(d == day for d, _ in trials)
            if count >= DAILY_LIMIT or not due(day, slot, review=bool(count)):
                continue
            # Reserve this word's slot for D's first observation if due; otherwise
            # rescue the oldest gap before it falls out of the window.
            if day == closed and count == 0:
                return day, True
            candidates.append(day)
        return (candidates[0], False) if candidates else None


@dataclass
class Batch:
    words: list = field(default_factory=list)
    first: bool = False


def enqueue(jobs, day, asin, word, *, first):
    batch = jobs.setdefault((day, asin), Batch())
    if word not in batch.words:
        batch.words.append(word)
    batch.first |= first


def ordered(jobs, left):
    """Protect one credit per due primary ASIN, spend spare capacity oldest first."""
    primary, rest = [], []
    for (day, asin), batch in sorted(jobs.items()):
        (primary if batch.first else rest).append((day, asin, batch.words))
    spare = max(0, left - len(primary))
    return rest[:spare] + primary + rest[spare:]


def _history(db, asin, words, closed, slot, ledger):
    rows = defaultdict(History)
    args = dict(store=STORE, asin=asin, words=words, first=closed-2*DAY, last=closed, slot=slot)
    scope = """ WHERE store_id=%(store)s AND marketplace='US' AND child_asin=%(asin)s
        AND keyword=ANY(%(words)s::text[])"""
    window = scope + """ AND (report_day BETWEEN %(first)s AND %(last)s OR slot >= %(slot)s)"""
    for term, day, stamp, status in db.execute("""SELECT keyword,report_day,slot,status
            FROM w4.xiyou_keyword_rank_cache""" + window, args):
        rows[term].cache.add((day, stamp))
        if status == "ranked":
            rows[term].positive.add(day)
    if ledger:
        # An uncertain charge must hold only the affected word, not block a
        # different word that could be batched with it on the same day.
        for term, day, stamp, hold in db.execute("""SELECT keyword,report_day,slot,
                NOT EXISTS (SELECT FROM w4.xiyou_cost c
                    WHERE (c.store_id,c.marketplace,c.slot,c.ordinal) =
                          (a.store_id,a.marketplace,a.slot,a.ordinal)
                      AND c.operation='rank' AND c.credits IN (0,1))
                FROM w4.xiyou_rank_attempt a""" + window, args):
            rows[term].claims.add((day, stamp))
            if hold:
                rows[term].held.add(day)
    for term, day in db.execute("""SELECT keyword,report_day FROM w4.xiyou_rank_trend_days""" +
            scope + """ AND report_day BETWEEN %(first)s AND %(last)s AND status='ranked'""", args):
        rows[term].positive.add(day)
    return rows


def plan(db, watch, closed, slot):
    """Read only. A paid daily call still requires its own durable reservation."""
    from w8_rank_backfill import bind_child
    pending, jobs = [], {}
    if not watch or closed in CATCH_UP_DAYS:
        return pending, jobs
    ledger, = db.execute("SELECT to_regclass('w4.xiyou_rank_attempt') IS NOT NULL").fetchone()
    for asin, words in sorted(watch.items()):
        bind_child(db, asin)
        reserved = {word for word, in db.execute("""SELECT keyword FROM w4.xiyou_rank_backfill
            WHERE store_id=%s AND marketplace='US' AND child_asin=%s AND keyword=ANY(%s::text[])""",
            (STORE, asin, words))}
        history = _history(db, asin, words, closed, slot, ledger)
        for word in dict.fromkeys(words):
            if word not in reserved and word not in history:
                # The original W8 one-time history path owns a new term first.
                pending.append((asin, word))
                continue
            target = history[word].choose(closed, slot)
            if target:
                day, first = target
                enqueue(jobs, day, asin, word, first=first)
    return pending, jobs
