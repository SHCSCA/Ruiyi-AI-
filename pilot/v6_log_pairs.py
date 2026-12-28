"""Read-only cross-source candidates for one already scoped SP timeline."""


def _comparable(column: str) -> str:
    # Only the matching key changes. Preserve each reported value on both sides.
    if column not in ("before_value", "after_value"):
        raise ValueError("unknown_event_column")
    return f"""CASE
        WHEN action_type='STATE_TOGGLE' AND field_changed='STATUS'
             AND upper({column}) IN ('ENABLED','PAUSED','ARCHIVED')
             THEN 'state:'||upper({column})
        WHEN action_type='BID_CHANGE' AND field_changed IN ('BID_AMOUNT','DEFAULT_BID_AMOUNT')
             AND length({column})<=512 AND {column} ~ '^[0-9]+([.][0-9]+)?$'
             THEN 'numeric:'||trim_scale({column}::numeric)::text
        WHEN action_type='BID_CHANGE' AND '{column}'='before_value'
             AND field_changed IN ('BID_AMOUNT','DEFAULT_BID_AMOUNT') AND {column} IN ('','null')
             THEN 'missing_previous'
        ELSE 'raw:'||{column} END"""


def pair_ctes(*, compare_format=False) -> str:
    """Append after original AS (...), before paginating result.

    Each moving window counts the opposite side. Only a singleton's ordinal
    sum is used. Ordinals are internal to one materialized membership table,
    so a tie in scan order cannot choose a winner. The self join is an
    equality lookup on reciprocal ordinals, never a join on nearby times.
    """
    before = _comparable("before_value") if compare_format else "before_value"
    after = _comparable("after_value") if compare_format else "after_value"
    detail = """
            'before_value',p.peer_before,'after_value',p.peer_after,
            'basis',CASE WHEN o.action_type='BID_CHANGE' AND o.before_value IN ('','null') THEN 'missing_bid'
                         WHEN (o.before_value,o.after_value) IS NOT DISTINCT FROM (p.peer_before,p.peer_after)
                         THEN 'exact' WHEN o.action_type='STATE_TOGGLE' THEN 'state_case'
                         ELSE 'decimal_format' END,""" if compare_format else ""
    return f""", pair_input AS (
        SELECT row_number() OVER () AS seq, day, event_id, batch_id, occurred_at, function_name,
               function_name COLLATE "C" = 'history' AS is_history,
               level, object_type, object_id, object_name, source_change, action_type,
               context_note, field_changed, before_value, after_value, negative_match_type,
               {before} AS before_key, {after} AS after_key
        FROM original
        WHERE function_name COLLATE "C" IN ('WebPage','CopyCampaign','history')
          AND nullif(btrim(object_id),'') IS NOT NULL
          AND day = (occurred_at AT TIME ZONE 'America/Los_Angeles')::date
    ), pair_neighbors AS MATERIALIZED (
        SELECT seq, day, event_id, batch_id, occurred_at, function_name,before_value,after_value,
               CASE WHEN is_history AND count(*) FILTER (WHERE NOT is_history) OVER band = 1
                    THEN (sum(seq) FILTER (WHERE NOT is_history) OVER band)::bigint
                    WHEN NOT is_history AND count(*) FILTER (WHERE is_history) OVER band = 1
                    THEN (sum(seq) FILTER (WHERE is_history) OVER band)::bigint
               END AS peer
        FROM pair_input
        WINDOW band AS (
            PARTITION BY day, level COLLATE "C", object_type COLLATE "C", object_id COLLATE "C",
                         object_name COLLATE "C", source_change COLLATE "C", action_type COLLATE "C",
                         context_note COLLATE "C", field_changed COLLATE "C", before_key COLLATE "C",
                         after_key COLLATE "C", negative_match_type COLLATE "C"
            ORDER BY occurred_at
            RANGE BETWEEN INTERVAL '2 seconds' PRECEDING AND INTERVAL '2 seconds' FOLLOWING
        )
    ), pair_links AS (
        SELECT a.day, a.batch_id, a.event_id, b.batch_id AS peer_batch, b.event_id AS peer_event,
               b.before_value AS peer_before,b.after_value AS peer_after,
               b.function_name AS peer_source, b.occurred_at AT TIME ZONE 'America/Los_Angeles' AS peer_pt,
               b.occurred_at AT TIME ZONE 'UTC' AS peer_utc,
               abs(extract(epoch FROM (a.occurred_at - b.occurred_at))) AS seconds
        FROM pair_neighbors a JOIN pair_neighbors b ON a.peer = b.seq AND b.peer = a.seq
        WHERE a.peer IS NOT NULL AND b.peer IS NOT NULL
    ), result AS (
        SELECT o.*, CASE WHEN p.seconds IN (0,1,2) THEN jsonb_build_object(
            'event_id', p.peer_event, 'batch_id', p.peer_batch, 'function_name', p.peer_source,
            'occurred_at', to_char(p.peer_pt,'YYYY-MM-DD"T"HH24:MI:SS.US') || '-' ||
                           to_char(p.peer_utc - p.peer_pt,'HH24:MI'),
            {detail}
            'seconds', p.seconds::integer
        ) END AS cross_source_candidate
        FROM original o LEFT JOIN pair_links p
          ON p.day = o.day AND p.batch_id = o.batch_id AND p.event_id = o.event_id
    )"""
