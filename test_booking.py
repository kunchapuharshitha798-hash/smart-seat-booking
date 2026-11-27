
import urllib.request
import urllib.error
import json

BASE_URL = "http://127.0.0.1:8001"


def call_api(path, data, idem_key):
    req = urllib.request.Request(
        BASE_URL + path,
        data=json.dumps(data).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Idempotency-Key": idem_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


# 1. Create a hold for userA (5 total seats -> 4 remaining)
s1, h1 = call_api("/holds", {"event_id": "concert-1", "user_id": "userA"}, "key-1")
print("1. Create Hold:", s1, h1)


# 2. Retry with SAME Idempotency-Key (must NOT reserve another seat)
s2, h2 = call_api("/holds", {"event_id": "concert-1", "user_id": "userA"}, "key-1")
print("2. Retry Same Key:", s2, "Remaining:", h2["remaining_seats"], "Same Hold:", h1["hold_id"] == h2["hold_id"])

# 3. Another user (userB) tries to confirm userA's hold (must fail with 403)
s3, err3 = call_api("/bookings/confirm", {"hold_id": h1["hold_id"], "user_id": "userB"}, "c-bad")
print("3. Wrong User Blocked:", s3, err3)

# 4. Owner (userA) confirms their own hold (must succeed with 200)
s4, booking = call_api("/bookings/confirm", {"hold_id": h1["hold_id"], "user_id": "userA"}, "c-ok")
print("4. Owner Confirmed:", s4, booking)

