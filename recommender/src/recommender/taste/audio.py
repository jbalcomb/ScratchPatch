"""Step 2 of the taste plan: what each song sounds like, from its 30-second Deezer preview.

Runs in the `recommender-audio` container (Dockerfile.audio: Essentia with TensorFlow, about 1.5 GB), not the
main one. For each catalog song on Deezer it downloads the preview (Deezer's preview links expire, so a fresh
one is asked for each time), then measures:

  signal      tempo (BPM and how sure), key and mode, loudness (EBU R128, LUFS)
  models      Essentia's Discogs-EffNet: a 1280-number embedding (what the song sounds like, for
              similarity), and heads on top of it: danceable, happy, sad, aggressive, relaxed, party,
              acoustic, electronic, voice vs instrumental (0..1 each), and 400 Discogs genre/style scores

The models (CC BY-NC-SA 4.0, fine for a personal project) are downloaded once to $RECOMMENDER_HOME/models.
Their input and output names and class labels are read from each model's JSON, not hard-coded.

Results go to `song_audio`; the embedding and genre scores are float32 blobs (numpy `tobytes`).
"""

import http.client
import json
import logging
import os
import tempfile
import urllib.request
from pathlib import Path

from ..spotify.store import utc
from .catalog import ensure as ensure_catalog
from .web import USER_AGENT, WebError

log = logging.getLogger(__name__)

MODEL_BASE = "https://essentia.upf.edu/models/"
EMBEDDING = "feature-extractors/discogs-effnet/discogs-effnet-bs64-1"
HEADS = {
    "danceable": "classification-heads/danceability/danceability-discogs-effnet-1",
    "happy": "classification-heads/mood_happy/mood_happy-discogs-effnet-1",
    "sad": "classification-heads/mood_sad/mood_sad-discogs-effnet-1",
    "aggressive": "classification-heads/mood_aggressive/mood_aggressive-discogs-effnet-1",
    "relaxed": "classification-heads/mood_relaxed/mood_relaxed-discogs-effnet-1",
    "party": "classification-heads/mood_party/mood_party-discogs-effnet-1",
    "acoustic": "classification-heads/mood_acoustic/mood_acoustic-discogs-effnet-1",
    "electronic": "classification-heads/mood_electronic/mood_electronic-discogs-effnet-1",
    "voice": "classification-heads/voice_instrumental/voice_instrumental-discogs-effnet-1",
}
GENRES = "classification-heads/genre_discogs400/genre_discogs400-discogs-effnet-1"
SAMPLE_RATE = 16000  # what the EffNet models take
VERSION = "discogs-effnet-1"
NETWORK_ERRORS = (OSError, TimeoutError, http.client.HTTPException)  # IncompleteRead is an HTTPException

SCHEMA = """
CREATE TABLE IF NOT EXISTS song_audio (
    song_id INTEGER PRIMARY KEY REFERENCES songs (id),
    source TEXT,
    analysed_at TEXT,
    version TEXT,
    seconds REAL,
    bpm REAL,
    bpm_confidence REAL,
    musical_key TEXT,
    mode TEXT,
    key_strength REAL,
    loudness REAL,
    moods TEXT,
    genres BLOB,
    embedding BLOB,
    error TEXT
);
"""


def ensure(db):
    ensure_catalog(db)
    db.executescript(SCHEMA)


class ModelDownloadError(Exception):
    pass


def model_files(folder, name, *, fetch=None, sleep=None, tries=8):
    """(.pb, .json) of a model, downloaded the first time. essentia.upf.edu is sometimes slow to answer, so
    each file is tried several times, and a download cut short carries on from where it stopped."""
    import time
    folder = Path(folder)
    fetch = fetch or _fetch_to
    sleep = sleep or time.sleep
    out = []
    for ext in (".pb", ".json"):
        path = folder / (Path(name).name + ext)
        if not path.exists():
            folder.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(path.suffix + ".part")
            for attempt in range(1, tries + 1):
                log.info("downloading %s%s (try %d)", name, ext, attempt)
                try:
                    fetch(MODEL_BASE + name + ext, part)
                    part.rename(path)
                    break
                except NETWORK_ERRORS as error:  # URLError is an OSError; a cut download an IncompleteRead
                    if attempt == tries:
                        raise ModelDownloadError(f"couldn't download {MODEL_BASE}{name}{ext}: {error}") from error
                    wait = min(60, 5 * 2 ** (attempt - 1))
                    log.warning("%s%s: %s; trying again in %d s", name, ext, error, wait)
                    sleep(wait)
        out.append(path)
    return out


def _fetch_to(url, part, timeout=60):
    """Download url into `part`, resuming if part of it is already there."""
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": USER_AGENT}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        mode = "ab" if have and response.status == 206 else "wb"
        with open(part, mode) as f:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)


def _schema_names(meta, purpose):
    schema = meta.get("schema") or {}
    inputs = [i["name"] for i in schema.get("inputs", [])]
    outputs = schema.get("outputs", [])
    wanted = [o["name"] for o in outputs if o.get("output_purpose") == purpose]
    return (inputs[0] if inputs else None), (wanted[0] if wanted else (outputs[0]["name"] if outputs else None))


class Analyser:
    """Loads Essentia and the models once; `analyse(path)` -> dict of results."""

    def __init__(self, model_dir):
        import essentia
        import essentia.standard as es
        import numpy as np
        essentia.log.infoActive = False
        self.np, self.es = np, es
        pb, meta = model_files(model_dir, EMBEDDING)
        _, out = _schema_names(json.loads(meta.read_text()), "embeddings")
        self.embedder = es.TensorflowPredictEffnetDiscogs(graphFilename=str(pb), output=out or "PartitionedCall:1")
        log.info("models loaded")
        self.heads = {}
        for name, path in list(HEADS.items()) + [("genres", GENRES)]:
            pb, meta_path = model_files(model_dir, path)
            meta = json.loads(meta_path.read_text())
            inp, out = _schema_names(meta, "predictions")
            model = es.TensorflowPredict2D(graphFilename=str(pb), input=inp or "model/Placeholder",
                                           output=out or "model/Softmax")
            self.heads[name] = (model, meta.get("classes") or [])
        self.genre_labels = self.heads["genres"][1]

    def analyse(self, path):
        np, es = self.np, self.es
        audio16 = es.MonoLoader(filename=str(path), sampleRate=SAMPLE_RATE, resampleQuality=4)()
        audio44 = es.MonoLoader(filename=str(path), sampleRate=44100)()
        bpm, _, confidence, _, _ = es.RhythmExtractor2013(method="multifeature")(audio44)
        key, scale, strength = es.KeyExtractor(profileType="edma")(audio44)
        stereo = es.StereoMuxer()(audio44, audio44)
        loudness = es.LoudnessEBUR128(sampleRate=44100)(stereo)[2]
        patches = self.embedder(audio16)
        moods = {}
        for name, (model, classes) in self.heads.items():
            if name == "genres":
                continue
            p = model(patches).mean(axis=0)
            # Two classes, e.g. ["happy", "non_happy"] or ["instrumental", "voice"]: keep the named one.
            index = classes.index(name) if name in classes else 0
            moods[name] = round(float(p[index]), 4)
        genres = self.heads["genres"][0](patches).mean(axis=0).astype(np.float32)
        return {"seconds": round(len(audio44) / 44100, 1), "bpm": round(float(bpm), 1),
                "bpm_confidence": round(float(confidence), 2), "musical_key": key, "mode": scale,
                "key_strength": round(float(strength), 3), "loudness": round(float(loudness), 1), "moods": moods,
                "genres": genres.tobytes(), "embedding": patches.mean(axis=0).astype(np.float32).tobytes()}


def preview_url(deezer, deezer_id):
    track = deezer.get(f"/track/{deezer_id}") or {}
    return None if track.get("error") else track.get("preview") or None




def download(url, folder, tries=3, sleep=None):
    """A preview, tried a few times: a connection cut mid-file (IncompleteRead) is common and passing."""
    import time
    sleep = sleep or time.sleep
    for attempt in range(1, tries + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read()
            fd, name = tempfile.mkstemp(suffix=".mp3", dir=folder)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            return Path(name)
        except NETWORK_ERRORS:
            if attempt == tries:
                raise
            sleep(3 * attempt)


def analyse_songs(db, deezer, analyser, *, again=False, limit=None, fetch=download, say=print):
    """Analyse every song on Deezer that hasn't been. -> (analysed, no preview, failed)."""
    ensure(db)
    where = "" if again else "AND a.song_id IS NULL"
    songs = db.execute(f"""SELECT s.id, s.title, s.artist, s.deezer_id FROM songs s
                           LEFT JOIN song_audio a ON a.song_id = s.id
                           WHERE s.deezer_id IS NOT NULL {where} ORDER BY s.id""").fetchall()
    if limit:
        songs = songs[:limit]
    done = no_preview = failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for n, song in enumerate(songs, 1):
            try:
                url = preview_url(deezer, song["deezer_id"])
                if not url:
                    no_preview += 1
                    _save(db, song["id"], {"error": "no preview"})
                    continue
                path = fetch(url, tmp)
                try:
                    result = analyser.analyse(path)
                finally:
                    Path(path).unlink(missing_ok=True)
            except (WebError, RuntimeError, ValueError) + NETWORK_ERRORS as error:
                log.warning("%s - %s: %s", song["title"], song["artist"], error)
                failed += 1
                continue
            _save(db, song["id"], result)
            db.commit()  # one song at a time: other runs sharing the database aren't kept waiting
            done += 1
            log.info("%d/%d %s - %s: %.0f BPM, %s %s", n, len(songs), song["title"], song["artist"], result["bpm"],
                     result["musical_key"], result["mode"])
            if n % 25 == 0:
                say(f"  {n}/{len(songs)} analysed")
    db.commit()
    return done, no_preview, failed


def _save(db, song_id, r):
    db.execute("""INSERT OR REPLACE INTO song_audio (song_id, source, analysed_at, version, seconds, bpm,
                      bpm_confidence, musical_key, mode, key_strength, loudness, moods, genres, embedding, error)
                  VALUES (?, 'deezer-preview', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (song_id, utc(), VERSION, r.get("seconds"), r.get("bpm"), r.get("bpm_confidence"), r.get("musical_key"),
                r.get("mode"), r.get("key_strength"), r.get("loudness"),
                json.dumps(r["moods"]) if r.get("moods") else None, r.get("genres"), r.get("embedding"),
                r.get("error")))


def top_genres(blob, labels, n=3):
    """'Electronic---Nu-Disco 0.62, ...' from a genre blob, without numpy (the main container has none)."""
    import array
    scores = array.array("f")
    scores.frombytes(blob)
    best = sorted(range(len(scores)), key=lambda i: -scores[i])[:n]
    return [(labels[i] if i < len(labels) else str(i), round(scores[i], 2)) for i in best]


def genre_labels(model_dir):
    path = Path(model_dir) / (Path(GENRES).name + ".json")
    return json.loads(path.read_text()).get("classes", []) if path.exists() else []
