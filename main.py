import sqlite3
import uuid
import json
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Exact-Capacity Smart Seat Booking System")
DB_FILE = "booking.db"


def get_db():
    conn = sqlite3.connect(DB_FILE, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            total_seats INTEGER NOT NULL CHECK (total_seats >= 0)
        );

        CREATE TABLE IF NOT EXISTS holds (
            hold_id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CONFIRMED', 'RELEASED'))
        );

        CREATE TABLE IF NOT EXISTS bookings (
            booking_id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            hold_id TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS idempotency_keys (
            idem_key TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            response_json TEXT NOT NULL
        );
    """)
    # Seed a default event with 5 seats so you can test immediately
    conn.execute(
        "INSERT OR IGNORE INTO events (event_id, total_seats) VALUES (?, ?)",
        ("concert-1", 5),
    )
    conn.close()


init_db()


class HoldRequest(BaseModel):
    event_id: str
    user_id: str


class ConfirmRequest(BaseModel):
    hold_id: str
    user_id: str


def cleanup_expired_holds(conn, event_id: str):
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE holds SET status = 'RELEASED' WHERE event_id = ? AND status = 'ACTIVE' AND expires_at <= ?",
        (event_id, now_iso),
    )


@app.post("/holds")
def create_hold(req: HoldRequest, idempotency_key: str = Header(...)):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # 1. IDEMPOTENCY CHECK: Return exact prior result if retried
        existing = conn.execute(
            "SELECT user_id, response_json FROM idempotency_keys WHERE idem_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing:
            if existing["user_id"] != req.user_id:
                raise HTTPException(status_code=403, detail="Idempotency key belongs to another user")
            conn.execute("COMMIT")
            return json.loads(existing["response_json"])

        # 2. RELEASE EXPIRED HOLDS FIRST
        cleanup_expired_holds(conn, req.event_id)

        # 3. STRICT CAPACITY CHECK: Never sell more seats than exist
        event = conn.execute(
            "SELECT total_seats FROM events WHERE event_id = ?", (req.event_id,)
        ).fetchone()
        if not event:
            raise HTTPException(status_code=404, detail="Event not found")

        occupied = conn.execute(
            "SELECT COUNT(*) as cnt FROM holds WHERE event_id = ? AND status IN ('ACTIVE', 'CONFIRMED')",
            (req.event_id,),
        ).fetchone()["cnt"]

        if occupied >= event["total_seats"]:
            raise HTTPException(status_code=409, detail="Sold out: 0 seats remaining")

        # 4. CREATE HOLD BOUND TO THIS USER
        hold_id = str(uuid.uuid4())
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        conn.execute(
            "INSERT INTO holds (hold_id, event_id, user_id, expires_at, status) VALUES (?, ?, ?, ?, 'ACTIVE')",
            (hold_id, req.event_id, req.user_id, expires_at),
        )

        response = {
            "hold_id": hold_id,
            "event_id": req.event_id,
            "user_id": req.user_id,
            "expires_at": expires_at,
            "remaining_seats": event["total_seats"] - (occupied + 1),
        }

        conn.execute(
            "INSERT INTO idempotency_keys (idem_key, user_id, response_json) VALUES (?, ?, ?)",
            (idempotency_key, req.user_id, json.dumps(response)),
        )
        conn.execute("COMMIT")
        return response

    except HTTPException:
        conn.execute("ROLLBACK")
        raise
    except Exception as e:
        conn.execute("ROLLBACK")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()


@app.post("/bookings/confirm")
def confirm_booking(req: ConfirmRequest, idempotency_key: str = Header(...)):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # 1. IDEMPOTENCY CHECK: Retrying confirmation never books twice
        existing = conn.execute(
            "SELECT user_id, response_json FROM idempotency_keys WHERE idem_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing:
            if existing["user_id"] != req.user_id:
                raise HTTPException(status_code=403, detail="Idempotency key belongs to another user")
            conn.execute("COMMIT")
            return json.loads(existing["response_json"])

        # 2. FETCH HOLD & ENFORCE OWNERSHIP
        hold = conn.execute(
            "SELECT * FROM holds WHERE hold_id = ?", (req.hold_id,)
        ).fetchone()
        if not hold:
            raise HTTPException(status_code=404, detail="Hold not found")

        if hold["user_id"] != req.user_id:
            raise HTTPException(status_code=403, detail="Forbidden: You can only confirm your own hold")

        cleanup_expired_holds(conn, hold["event_id"])
        hold = conn.execute("SELECT * FROM holds WHERE hold_id = ?", (req.hold_id,)).fetchone()

        if hold["status"] != "ACTIVE":
            raise HTTPException(status_code=409, detail=f"Cannot confirm hold in status: {hold['status']}")

        # 3. CONVERT HOLD TO PERMANENT BOOKING
        booking_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE holds SET status = 'CONFIRMED' WHERE hold_id = ?", (req.hold_id,))
        conn.execute(
            "INSERT INTO bookings (booking_id, event_id, user_id, hold_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (booking_id, hold["event_id"], req.user_id, req.hold_id, now_iso),
        )

        response = {
            "booking_id": booking_id,
            "hold_id": req.hold_id,
            "event_id": hold["event_id"],
            "user_id": req.user_id,
            "status": "CONFIRMED",
        }

        conn.execute(
            "INSERT INTO idempotency_keys (idem_key, user_id, response_json) VALUES (?, ?, ?)",
            (idempotency_key, req.user_id, json.dumps(response)),
        )
        conn.execute("COMMIT")
        return response

    except HTTPException:
        conn.execute("ROLLBACK")
        raise
    except Exception as e:
        conn.execute("ROLLBACK")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()
