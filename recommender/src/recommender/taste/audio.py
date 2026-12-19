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
import urllib.error
import urllib.request
from pathlib import Path

from ..spotify.store import utc
from .catalog import ensure as ensure_catalog
from .web import NETWORK_ERRORS, USER_AGENT, WebError

log = logging.getLogger(__name__)

MODEL_BASE = os.environ.get("RECOMMENDER_MODEL_BASE", "https://essentia.upf.edu/models/").rstrip("/") + "/"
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
    """`retryable`: a network problem, worth another run later. Otherwise waiting won't help."""

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class BadPreview(ValueError):
    """This preview can't be analysed (too short, no usable embedding): recorded, not retried."""


def model_files(folder, name, *, fetch=None, sleep=None, tries=8):
    """(.pb, .json) of a model, downloaded the first time.

    essentia.upf.edu is sometimes slow to answer, so network failures (timeouts, resets, a file cut short) are
    tried again, and a cut-short file carries on from where it stopped. A 4xx answer (wrong address) or a local
    problem (permissions, disk full) stops at once with its real message. A lock file keeps two runs from
    writing the same file."""
    import time
    folder = Path(folder)
    fetch = fetch or _fetch_to
    sleep = sleep or time.sleep
    out = []
    for ext in (".pb", ".json"):
        path = folder / (Path(name).name + ext)
        if not path.exists():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                lock = open(folder / ".download.lock", "w")
            except OSError as error:
                raise ModelDownloadError(f"can't write to {folder}: {error}") from error
            with lock:
                _wait_for_lock(lock, sleep)  # another run may be fetching the same file
                if not path.exists():
                    _download_model(MODEL_BASE + name + ext, path, fetch, sleep, tries)
        out.append(path)
    return out


def _wait_for_lock(lock, sleep, limit=1800):
    import fcntl
    waited = 0
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if waited >= limit:
                raise ModelDownloadError("another run has been downloading the models for 30 minutes; "
                                         "is one stuck? (docker ps)") from None
            if waited % 60 == 0:
                log.info("another run is downloading the models; waiting")
            sleep(5)
            waited += 5


def _download_model(url, path, fetch, sleep, tries):
    part = path.with_suffix(path.suffix + ".part")
    for attempt in range(1, tries + 1):
        log.info("downloading %s (try %d)", url, attempt)
        try:
            fetch(url, part)
        except urllib.error.HTTPError as error:
            if error.code == 416:  # asked to resume past the end: start the file again
                part.unlink(missing_ok=True)
            elif 400 <= error.code < 500 and error.code not in (408, 429):
                raise ModelDownloadError(f"{url}: {error.code} {error.reason}") from error
            problem = error
        except (PermissionError, IsADirectoryError, NotADirectoryError) as error:
            raise ModelDownloadError(f"can't write {part}: {error}") from error
        except NETWORK_ERRORS as error:  # URLError, resets, TLS, timeouts, IncompleteRead
            if getattr(error, "errno", None) == 28:  # ENOSPC
                raise ModelDownloadError(f"disk full writing {part}") from error
            problem = error
        else:
            if path.suffix == ".json":
                try:
                    json.loads(part.read_text())
                except ValueError as error:  # cut short without the server saying so: fetch it whole again
                    part.unlink(missing_ok=True)
                    problem = error
                else:
                    part.rename(path)
                    return
            else:
                part.rename(path)
                return
        if attempt == tries:
            raise ModelDownloadError(f"couldn't download {url} after {tries} tries: {problem}", retryable=True)
        wait = min(60, 5 * 2 ** (attempt - 1))
        log.warning("%s: %s; trying again in %d s", url, problem, wait)
        sleep(wait)


def _fetch_to(url, part, timeout=60):
    """Download url into `part`, resuming if part of it is already there."""
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": USER_AGENT}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        resumed = have and response.status == 206
        expected = response.headers.get("Content-Length")
        got = 0
        with open(part, "ab" if resumed else "wb") as f:
            while True:
                chunk = response.read(1 << 20)  # read(n) returns b"" when the connection ends early: no error
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
        if expected is not None and got < int(expected):  # keep the .part: the next try resumes from here
            raise http.client.IncompleteRead(b"", int(expected) - got)


def _load(model_dir, name, make):
    """make(pb, meta) for a model; if the files on disk are damaged (an earlier cut-short download, a full
    disk), delete them, download again and try once more."""
    for attempt in (1, 2):
        pb, meta_path = model_files(model_dir, name)
        try:
            return make(pb, json.loads(meta_path.read_text()))
        except (RuntimeError, ValueError) as error:  # Essentia: "Invalid GraphDef"; json: bad file
            if attempt == 2:
                raise ModelDownloadError(f"{pb.name} won't load, even freshly downloaded, so it isn't a damaged "
                                         f"file: {error}") from error
            log.warning("%s won't load (%s); downloading it again", pb.name, error)
            pb.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)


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
        self.essentia = essentia
        self.np, self.es = np, es
        self.embedder = _load(model_dir, EMBEDDING, lambda pb, meta: es.TensorflowPredictEffnetDiscogs(
            graphFilename=str(pb), output=_schema_names(meta, "embeddings")[1] or "PartitionedCall:1"))
        self.heads = {}
        for name, path in list(HEADS.items()) + [("genres", GENRES)]:
            def make(pb, meta):
                inp, out = _schema_names(meta, "predictions")
                return es.TensorflowPredict2D(graphFilename=str(pb), input=inp or "model/Placeholder",
                                              output=out or "model/Softmax"), meta.get("classes") or []
            self.heads[name] = _load(model_dir, path, make)
        self.genre_labels = self.heads["genres"][1]
        log.info("models loaded")

    def analyse(self, path):
        np, es = self.np, self.es
        audio16 = es.MonoLoader(filename=str(path), sampleRate=SAMPLE_RATE, resampleQuality=4)()
        audio44 = es.MonoLoader(filename=str(path), sampleRate=44100)()
        if len(audio16) < SAMPLE_RATE * 3:  # before the analysers, which raise RuntimeError on near-empty audio
            raise BadPreview(f"preview too short ({len(audio16) / SAMPLE_RATE:.1f} s)")
        bpm, _, confidence, _, _ = es.RhythmExtractor2013(method="multifeature")(audio44)
        key, scale, strength = es.KeyExtractor(profileType="edma")(audio44)
        stereo = es.StereoMuxer()(audio44, audio44)
        loudness = es.LoudnessEBUR128(sampleRate=44100)(stereo)[2]
        # The embedder and heads are TensorFlow models built once. RhythmExtractor2013 and KeyExtractor (above) build
        # and delete networks of their own each call, which leaves Essentia's "last created network" pointer
        # dangling, so running the models after them logs "No network created, or last created network has been
        # deleted..." once per frame (~2,600 a song). Tested: embedding and head outputs are bit-for-bit the same
        # as from fresh models with no warning. So warnings are muted around the model calls only; others still show.
        self.essentia.log.warningActive = False
        try:
            patches = self.embedder(audio16)
            if not len(patches) or not np.isfinite(patches).all():
                raise BadPreview("no usable embedding from this preview")
            moods = {}
            for name, (model, classes) in self.heads.items():
                if name == "genres":
                    continue
                p = model(patches).mean(axis=0)
                # Two classes, e.g. ["happy", "non_happy"] or ["instrumental", "voice"]: keep the named one.
                index = classes.index(name) if name in classes else 0
                moods[name] = round(float(p[index]), 4)
            genres = self.heads["genres"][0](patches).mean(axis=0).astype(np.float32)
        finally:
            self.essentia.log.warningActive = True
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
    """Analyse every song on Deezer that hasn't been. -> (analysed, no usable preview, failed: retried next run)."""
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
                    db.commit()
                    continue
                path = fetch(url, tmp)
                try:
                    result = analyser.analyse(path)
                finally:
                    Path(path).unlink(missing_ok=True)
            except BadPreview as error:  # it will be the same next time: record it, don't retry
                _save(db, song["id"], {"error": str(error)})
                db.commit()
                no_preview += 1
                continue
            except (WebError, RuntimeError, ValueError) + NETWORK_ERRORS as error:  # this song only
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
