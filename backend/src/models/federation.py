from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, tour_id, epoch, created_by, request_key, parameters, input_sha256, state, created_at, recovered_at"


def insert_handoff(conn, *, tour_id, epoch, actor_id, request_key, parameters,
                   snapshot, input_sha256, plan):
    created = conn.execute(
        """INSERT INTO federation_handoffs
        (id,tour_id,epoch,created_by,request_key,parameters,station_snapshot,input_sha256,state,plan)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'handoff_issued',%s)
        ON CONFLICT(created_by,request_key) DO NOTHING RETURNING id""",
        (uuid4(), tour_id, epoch, actor_id, request_key, Jsonb(parameters),
         Jsonb(snapshot), input_sha256, Jsonb(plan)),
    ).fetchone()
    if created:
        return created, True
    existing = conn.execute(
        f"SELECT {SUMMARY} FROM federation_handoffs WHERE created_by=%s AND request_key=%s",
        (actor_id, request_key),
    ).fetchone()
    return existing, False


def retrieve(conn, handoff_id, lock=False):
    statement = "SELECT * FROM federation_handoffs WHERE id=%s" + (" FOR UPDATE" if lock else "")
    return conn.execute(statement, (handoff_id,)).fetchone()


def by_tour(conn, tour_id, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM federation_handoffs WHERE tour_id=%s "
        "ORDER BY epoch DESC, id DESC LIMIT %s OFFSET %s",
        (tour_id, limit, offset),
    ).fetchall()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM federation_handoffs ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def save_recovery(conn, handoff_id, recovery):
    return conn.execute(
        """UPDATE federation_handoffs SET state='recovered', recovery=%s, recovered_at=now()
        WHERE id=%s AND state='handoff_issued' RETURNING id""",
        (Jsonb(recovery), handoff_id),
    ).fetchone()
