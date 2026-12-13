# Stands in for the capture loop / context service: a short write every 0.2 s, like a player poll.
import sqlite3, time, sys
db = sqlite3.connect(sys.argv[1], timeout=30)
db.execute("PRAGMA journal_mode=WAL")
db.execute("CREATE TABLE IF NOT EXISTS writer_ticks (t REAL)")
db.commit()
fails = 0
end = time.time() + float(sys.argv[2])
while time.time() < end:
    try:
        db.execute("INSERT INTO writer_ticks VALUES (?)", (time.time(),)); db.commit()
    except sqlite3.OperationalError as e:
        fails += 1; print("writer:", e, flush=True)
    time.sleep(0.2)
print("writer done, lock failures:", fails, flush=True)
