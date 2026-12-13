# End-to-end failure run (by hand, not part of pytest)

Runs the real `taste pool && taste features && taste train` chain in the real `recommender-audio` image
against a fake Deezer / MusicBrainz / model host / preview CDN (`fake_server.py`) that fails 25% of
requests (503, connection reset, body cut short, HTML instead of JSON, Deezer quota errors), while
`writer.py` writes to the same database every 0.2 s like the capture loop, and a second container runs
`taste build`. The models are tiny stand-ins with the real input/output names (`make_models.py`, needs
`tensorflow-cpu`); the previews are 6 synthetic clips (`make_previews.py`, needs Essentia), so the
model's accuracy numbers mean nothing here, only that every step finishes.

```bash
export E2E=/tmp/e2e
python make_models.py && python make_previews.py
FAULTS=0.25 python fake_server.py &
# a HOME with ~/.config/secrets.env holding:
#   RECOMMENDER_DEEZER_API=http://127.0.0.1:9911/deezer
#   RECOMMENDER_MUSICBRAINZ_API=http://127.0.0.1:9911/mb
#   RECOMMENDER_MODEL_BASE=http://127.0.0.1:9911/models/
#   RECOMMENDER_NO_DRIVE=1
# and list TSVs named "Song N" / "Artist (N % 10) + 1" in ~/recommender/taste/lists/, then the same
# docker compose commands as in the README.
```
