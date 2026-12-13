"""Step 3: learn what makes James choose a song, per listening context, and score the pool with it.

For each context (workout, lab, general; see CONTEXTS) the songs in that context's lists are "chosen" and
the background pool (pool.py) is "not chosen". Songs from his other lists count as mildly not chosen, so
workout learns what sets his workout music apart from the rest of his taste, not only from random music.

Two scorers, both on what the song *sounds like* only (song_audio, from the Deezer previews), so lists and
pool songs are measured the same way:
  * a logistic regression on readable features: moods, tempo bands, loudness, major/minor, and the 400
    Discogs styles. Its weights are the "what you like" report. Regularisation is picked by cross-validation.
  * similarity: how close a song's embedding is to the chosen songs' (mean of its 10 nearest).
They're blended, with the mix picked by cross-validation too, and the held-out AUC (0.5 = guessing, 1 =
perfect) is reported for each, so it's visible whether the model learned anything.

Needs numpy: runs in the recommender-audio container.
"""

import csv
import io
import json
import logging
import urllib.parse
from pathlib import Path

import numpy as np

from ..spotify.store import utc
from .catalog import MOODS, song_key

log = logging.getLogger(__name__)

LIKED = "Liked Songs"
CONTEXTS = {
    # lists: list name -> weight of a song in it. liked: extra factor when the song is also in Liked Songs
    # (he went out of his way to like it). contrast: weight of his other lists' songs as "not this context".
    "workout": {"lists": {"Poolside Disco": 1.0}, "liked": 3.0, "contrast": 0.5},
    "lab": {"lists": {"Getting Things Done to Move Up": 1.0}, "liked": 3.0, "contrast": 0.5},
    "general": {"lists": {LIKED: 1.0, "KMT - Beast Mode": 1.0}, "liked": 1.0, "contrast": 0.0},
}
TEMPO_BANDS = [(0, 95), (95, 112), (112, 122), (122, 130), (130, 999)]
LAMBDAS = [1.0, 3.0, 10.0, 30.0, 100.0]
BLENDS = [0.0, 0.25, 0.5, 0.75, 1.0]  # share of the regression in the final score
FOLDS = 5
K = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS taste_models (
    context TEXT NOT NULL,
    trained_at TEXT NOT NULL,
    summary TEXT,
    weights TEXT,
    PRIMARY KEY (context, trained_at)
);
"""


def load_contexts(path):
    if path and Path(path).exists():
        return json.loads(Path(path).read_text())
    return CONTEXTS


def style_name(label):
    """'Electronic---Nu-Disco' -> 'Nu-Disco (Electronic)'."""
    parent, _, style = label.partition("---")
    return f"{style} ({parent})" if style else label


class Data:
    """Every song with audio features: readable features, genre scores, embeddings, and list membership."""

    def __init__(self, db, genre_labels):
        rows = db.execute("""SELECT s.id, s.title, s.artist, s.origin, s.deezer_id, s.deezer_artist,
                                    a.bpm, a.mode, a.loudness, a.moods, a.genres, a.embedding,
                                    p.found_by
                             FROM songs s JOIN song_audio a ON a.song_id = s.id
                             LEFT JOIN song_pool p ON p.song_id = s.id
                             WHERE a.error IS NULL AND a.embedding IS NOT NULL ORDER BY s.id""").fetchall()
        usable = [r for r in rows if _finite(r["embedding"]) and _finite(r["genres"])]
        if len(usable) < len(rows):
            log.warning("%d songs have broken audio features and are left out (taste features --again redoes them)",
                        len(rows) - len(usable))
        # Every listed song, with or without features. A pool song that is another version of one (a remix of a
        # liked song) would count as "not chosen" while sounding chosen, and would be a pointless pick: left out.
        self.listed = {song_key(r["title"], r["artist"])
                       for r in db.execute("SELECT title, artist FROM songs WHERE origin = 'list'")}
        rows = [r for r in usable if r["origin"] != "pool" or song_key(r["title"], r["artist"]) not in self.listed]
        self.rows = rows
        self.ids = np.array([r["id"] for r in rows])
        self.origin = np.array([r["origin"] for r in rows])
        readable, names = [], [f"mood: {m}" for m in MOODS] + \
            [f"tempo {lo}-{hi} BPM" if hi < 999 else f"tempo {lo}+ BPM" for lo, hi in TEMPO_BANDS] + \
            ["loudness", "major key"]
        for r in rows:
            moods = json.loads(r["moods"] or "{}")
            bpm = r["bpm"] or -1  # unknown tempo: no band, rather than the slowest
            readable.append([moods.get(m, 0.0) for m in MOODS]
                            + [1.0 if lo <= bpm < hi else 0.0 for lo, hi in TEMPO_BANDS]
                            + [r["loudness"] or -12.0, 1.0 if r["mode"] == "major" else 0.0])
        genres = np.array([np.frombuffer(r["genres"], dtype=np.float32) for r in rows]) if rows else np.zeros((0, 0))
        self.energy = np.array([_energy(json.loads(r["moods"] or "{}"), r["bpm"]) for r in rows])
        width = genres.shape[1] if rows else 0
        labels = list(genre_labels)
        if rows and len(labels) != width:
            if labels:
                log.warning("%d style names for %d style scores (model files changed?): using numbers", len(labels), width)
            labels = [f"style {i}" for i in range(width)]
        self.names = names + [f"style: {style_name(l)}" for l in labels]
        # Genre family: the Discogs parent (Electronic, Rock, Funk / Soul...) of each song's top style. Not a sum
        # per parent: Electronic has far more styles than Blues, so many small scores would always win.
        parents = [l.partition("---")[0] if "---" in l else "any" for l in labels]
        self.family = (np.array(parents)[np.argmax(genres, axis=1)] if rows and width
                       else np.array(["any"] * len(rows)))
        self.bucket = np.array([""] * len(rows), dtype=object)
        self.X = np.hstack([np.array(readable, dtype=np.float64), genres.astype(np.float64)]) if rows else np.zeros((0, 0))
        emb = np.array([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows], dtype=np.float64) if rows else np.zeros((0, 0))
        self.E = emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-9) if rows else emb
        member = {}
        for r in db.execute("SELECT list_name, song_id FROM song_lists"):
            member.setdefault(r["song_id"], set()).add(r["list_name"])
        self.lists = [member.get(i, set()) for i in self.ids]


def _finite(blob):
    return bool(blob) and bool(np.isfinite(np.frombuffer(blob, dtype=np.float32)).all())


def _energy(moods, bpm):
    """0..1: how upbeat a song is, from the Essentia mood scores, nudged by tempo."""
    m = [moods.get("danceable", 0.0), moods.get("party", 0.0), moods.get("aggressive", 0.0),
         1.0 - moods.get("relaxed", 0.0)]
    e = sum(m) / len(m)
    if bpm and bpm >= 120:
        e += 0.1
    elif bpm and bpm < 95:
        e -= 0.1
    return min(1.0, max(0.0, e))


BUCKET_LISTS = {LIKED: 1.0, "KMT - Beast Mode": 1.0}
MIN_BUCKET = 20  # chosen songs a bucket needs to learn from; smaller ones merge into their family, then "mixed"
ENERGY_NAMES = ("calm", "medium-energy", "high-energy")


def assign_buckets(data, lists=BUCKET_LISTS, min_size=MIN_BUCKET):
    """Group Liked Songs by energy (thirds of his own liked songs: calm, medium, high) x genre family, and put
    every pool song in the bucket it would fall in by the same rule. Sets data.bucket.
    -> {bucket: number of chosen songs}, energy cut points."""
    chosen = np.array([bool(ls & set(lists)) for ls in data.lists])
    if not chosen.any():
        return {}, (0.0, 0.0)
    cuts = tuple(float(c) for c in np.quantile(data.energy[chosen], [1 / 3, 2 / 3]))
    level = np.digitize(data.energy, cuts)  # 0 calm, 1 medium, 2 high
    fine = np.array([f"{ENERGY_NAMES[lv]} {fam}" for lv, fam in zip(level, data.family)], dtype=object)
    fine_n = {b: int((chosen & (fine == b)).sum()) for b in set(fine[chosen])}
    first = np.array([b if fine_n.get(b, 0) >= min_size else fam for b, fam in zip(fine, data.family)], dtype=object)
    first_n = {b: int((chosen & (first == b)).sum()) for b in set(first[chosen])}
    data.bucket = np.array([b if first_n.get(b, 0) >= min_size else "mixed" for b in first], dtype=object)
    counts = {b: int((chosen & (data.bucket == b)).sum()) for b in set(data.bucket[chosen])}
    return dict(sorted(counts.items(), key=lambda t: -t[1])), cuts


def bucket_contexts(counts, lists=BUCKET_LISTS):
    return {f"discovery: {b}": {"lists": dict(lists), "liked": 1.0, "contrast": 0.0, "bucket": b} for b in counts}


def split_picks(counts, n=30):
    """n picks shared out by bucket size (largest remainder), at least one per bucket while n allows."""
    total = sum(counts.values())
    if not total:
        return {}
    share = {b: n * c / total for b, c in counts.items()}
    out = {b: max(1, int(v)) for b, v in share.items()}
    for b in sorted(share, key=lambda b: -(share[b] - int(share[b]))):
        if sum(out.values()) >= n:
            break
        out[b] += 1
    while sum(out.values()) > n:  # many tiny buckets: take back from the largest
        out[max(out, key=out.get)] -= 1
    return {b: v for b, v in out.items() if v > 0}


def labels_for(data, ctx):
    """-> (y, w): 1 for chosen, 0 for not; sample weights. Songs that don't take part get weight 0."""
    n = len(data.ids)
    y, w = np.zeros(n), np.zeros(n)
    in_any = np.array([bool(s) for s in data.lists])
    inside = (data.bucket == ctx["bucket"]) if ctx.get("bucket") else np.ones(n, dtype=bool)
    for i, lists in enumerate(data.lists):
        if not inside[i]:
            continue
        weight = max((ctx["lists"].get(l, 0.0) for l in lists), default=0.0)
        if weight:
            y[i], w[i] = 1, weight * (ctx.get("liked", 1.0) if LIKED in lists and LIKED not in ctx["lists"] else 1.0)
        elif in_any[i] and ctx.get("contrast"):
            w[i] = ctx["contrast"]
    pool = (data.origin == "pool") & inside
    pos_total = w[y == 1].sum()
    if pool.any() and pos_total:
        w[pool] = pos_total / pool.sum()  # the pool as a whole weighs as much as the chosen songs
    contrast = (y == 0) & ~pool & (w > 0)
    if contrast.any() and w[contrast].sum() > 0.5 * pos_total:  # contrast songs at most half as much
        w[contrast] *= 0.5 * pos_total / w[contrast].sum()
    return y, w


def standardise(X, w):
    m = np.average(X, axis=0, weights=w)
    sd = np.sqrt(np.average((X - m) ** 2, axis=0, weights=w))
    return m, np.where(sd > 1e-9, sd, 1.0)


def fit_logistic(X, y, w, lam, iters=25):
    """Weighted ridge logistic regression by Newton's method. X standardised. -> (b0, b)."""
    n, d = X.shape
    Xa = np.hstack([np.ones((n, 1)), X])
    beta = np.zeros(d + 1)
    ridge = np.full(d + 1, lam)
    ridge[0] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(Xa @ beta, -30, 30)))
        g = Xa.T @ (w * (p - y)) + ridge * beta
        H = (Xa * (w * p * (1 - p))[:, None]).T @ Xa + np.diag(ridge)
        step = np.linalg.solve(H, g)
        beta -= step
        if np.abs(step).max() < 1e-6:
            break
    return beta[0], beta[1:]


def similarity(E, chosen):
    """Mean cosine of each row of E to its K nearest chosen songs (excluding itself)."""
    if not chosen.any():
        return np.zeros(len(E))
    S = E @ E[chosen].T
    idx = np.where(chosen)[0]
    for j, i in enumerate(idx):  # a chosen song isn't its own neighbour
        S[i, j] = -1
    k = min(K, S.shape[1])
    return np.sort(S, axis=1)[:, -k:].mean(axis=1)


def auc(score, y, w):
    """Weighted area under the ROC curve: chance a chosen song outscores a not-chosen one."""
    pos, neg = y == 1, (y == 0) & (w > 0)
    if not pos.any() or not neg.any():
        return float("nan")
    order = np.argsort(score, kind="mergesort")
    s, yy, ww = score[order], y[order], w[order]
    neg_below = np.cumsum(np.where(yy == 0, ww, 0)) - np.where(yy == 0, ww, 0)
    # ties count half
    total = 0.0
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[i]:
            j += 1
        tied_neg = ww[i:j + 1][yy[i:j + 1] == 0].sum()
        for t in range(i, j + 1):
            if yy[t] == 1:
                total += ww[t] * (neg_below[i] + 0.5 * tied_neg)
        i = j + 1
    return float(total / (w[pos].sum() * w[neg].sum()))


def _z(v, mask):
    m, sd = v[mask].mean(), v[mask].std()
    return (v - m) / (sd if sd > 1e-9 else 1.0)


def cross_validate(data, y, w, seed=7):
    """Held-out AUC for each lambda and blend. -> (best lambda, best blend, {name: auc}).

    Folds are stratified (each holds the same share of chosen songs), and AUC is computed within each fold and
    averaged. Pooling the folds' scores first would be biased low: a fold's model is fitted without that fold's
    chosen songs, so its scores shift with how many there were, and the shift lines up against the labels."""
    rng = np.random.default_rng(seed)
    use = w > 0
    folds = np.full(len(y), -1)
    for label in (0, 1):
        idx = np.where(use & (y == label))[0]
        rng.shuffle(idx)
        folds[idx] = np.arange(len(idx)) % FOLDS
    reg = {lam: np.zeros(len(y)) for lam in LAMBDAS}
    sim = np.zeros(len(y))
    for f in range(FOLDS):
        test, train = folds == f, use & (folds != f)
        m, sd = standardise(data.X[train], w[train])
        Xs = (data.X - m) / sd
        for lam in LAMBDAS:
            b0, b = fit_logistic(Xs[train], y[train], w[train], lam)
            reg[lam][test] = b0 + Xs[test] @ b
        chosen = train & (y == 1)
        k = min(K, int(chosen.sum()))
        sim[test] = np.sort(data.E[test] @ data.E[chosen].T, axis=1)[:, -k:].mean(axis=1)

    def fold_auc(score):
        values = [auc(score[folds == f], y[folds == f], w[folds == f]) for f in range(FOLDS)]
        values = [v for v in values if v == v]  # a fold without both kinds has no AUC
        return float(np.mean(values)) if values else float("nan")

    scores = {f"regression (lambda {lam:g})": fold_auc(reg[lam]) for lam in LAMBDAS}
    best_lam = max(LAMBDAS, key=lambda lam: scores[f"regression (lambda {lam:g})"])
    scores["similarity"] = fold_auc(sim)
    best_blend, best = 0.0, -1.0
    for a in BLENDS:
        value = fold_auc(a * _z(reg[best_lam], use) + (1 - a) * _z(sim, use))
        scores[f"blend {a:g}"] = value
        if value > best:
            best_blend, best = a, value
    return best_lam, best_blend, scores


class Context:
    """One context trained on everything, ready to score and explain."""

    def __init__(self, name, data, y, w, lam, blend, cv):
        self.name, self.data, self.y, self.w, self.lam, self.blend, self.cv = name, data, y, w, lam, blend, cv
        use = w > 0
        self.m, self.sd = standardise(data.X[use], w[use])
        Xs = (data.X - self.m) / self.sd
        self.b0, self.b = fit_logistic(Xs[use], y[use], w[use], lam)
        self.reg = self.b0 + Xs @ self.b
        self.sim = similarity(data.E, (y == 1) & use)
        self.score = blend * _z(self.reg, use) + (1 - blend) * _z(self.sim, use)
        self.contrib = Xs * self.b

    def why(self, i, n=3):
        top = np.argsort(-self.contrib[i])[:n]
        return ", ".join(self.data.names[j] for j in top if self.contrib[i, j] > 0)

    def weights_tsv(self):
        d, use = self.data, self.w > 0
        chosen, pool = use & (self.y == 1), d.origin == "pool"
        out = io.StringIO()
        wr = csv.writer(out, delimiter="\t", lineterminator="\n")
        wr.writerow(["feature", "weight", "you", "average_chosen", "average_pool"])
        for j in np.argsort(-np.abs(self.b)):
            wr.writerow([d.names[j], f"{self.b[j]:+.3f}", "likes more" if self.b[j] > 0 else "likes less" if self.b[j] < 0 else "no effect",
                         f"{np.average(d.X[chosen, j], weights=self.w[chosen]):.3f}" if chosen.any() else "",
                         f"{d.X[pool, j].mean():.3f}" if pool.any() else ""])
        return out.getvalue()

    def summary(self):
        use = self.w > 0
        return {"context": self.name, "chosen": int((use & (self.y == 1)).sum()),
                "not_chosen": int((use & (self.y == 0)).sum()), "lambda": self.lam, "blend": self.blend,
                "held_out_auc": {k: round(v, 3) for k, v in self.cv.items()}}


def train(db, genre_labels, contexts=CONTEXTS):
    db.executescript(SCHEMA)
    data = Data(db, genre_labels)
    if not len(data.ids):
        raise ValueError("no songs have audio features yet (run taste features)")
    if not (data.origin == "pool").any():
        raise ValueError("the background pool is empty (run taste pool, then taste features)")
    counts, data.energy_cuts = assign_buckets(data)
    data.bucket_counts = counts
    trained = {}
    for name, ctx in {**contexts, **bucket_contexts(counts)}.items():
        y, w = labels_for(data, ctx)
        if (y == 1).sum() < 10:
            log.warning("%s: only %d chosen songs with audio features; skipped", name, int((y == 1).sum()))
            continue
        if ((w > 0) & (y == 0)).sum() < 10:
            log.warning("%s: only %d pool songs to compare with; skipped", name, int(((w > 0) & (y == 0)).sum()))
            continue
        lam, blend, cv = cross_validate(data, y, w)
        c = Context(name, data, y, w, lam, blend, cv)
        trained[name] = c
        db.execute("INSERT OR REPLACE INTO taste_models VALUES (?, ?, ?, ?)",
                   (name, utc(), json.dumps(c.summary()),
                    json.dumps({"b0": c.b0, "b": dict(zip(data.names, map(float, c.b))),
                                "mean": list(map(float, c.m)), "sd": list(map(float, c.sd))})))
        db.commit()  # before the next context trains: don't hold the shared database
    return data, trained


def recommend(data, context, n=30, per_artist=2, exclude=(), only_related=False, skip_songs=None, bucket=None):
    """Top pool songs for a context. -> list of row indices.

    Only one version of a song is picked, and none of a song already in the lists. skip_songs (a set of
    song_key values) is updated with what's picked, so later pick lists can avoid the same songs."""
    if skip_songs is None:
        skip_songs = set()
    skip_songs |= getattr(data, "listed", set())
    order = np.argsort(-context.score)
    takes_part = getattr(context, "w", None)
    picked, artists = [], {}
    for i in order:
        r = data.rows[i]
        if data.origin[i] != "pool" or r["id"] in exclude:
            continue
        if takes_part is not None and takes_part[i] <= 0:  # outside this context's bucket
            continue
        if bucket is not None and data.bucket[i] != bucket:
            continue
        if only_related and r["found_by"] != "related":
            continue
        key = r["deezer_artist"] or r["artist"]
        if artists.get(key, 0) >= per_artist:
            continue
        song = song_key(r["title"], r["artist"])
        if song in skip_songs:
            continue
        skip_songs.add(song)
        artists[key] = artists.get(key, 0) + 1
        picked.append(i)
        if len(picked) >= n:
            break
    return picked


def recs_tsv(data, context, picked):
    return groups_tsv(data, [(None, context, picked)])


def groups_tsv(data, groups):
    """groups: [(bucket name or None, context, picked)]. A bucket column is added when any group has a name."""
    named = any(g[0] for g in groups)
    out = io.StringIO()
    wr = csv.writer(out, delimiter="\t", lineterminator="\n")
    wr.writerow(["rank"] + (["bucket"] if named else []) + ["title", "artist", "score", "model", "similarity",
                                                            "found_by", "why", "deezer", "spotify_search"])
    rank = 0
    for bucket, context, picked in groups:
        for i in picked:
            rank += 1
            r = data.rows[i]
            q = urllib.parse.quote(f"{r['title']} {r['artist']}")
            wr.writerow([rank] + ([bucket or ""] if named else []) + [
                r["title"], r["artist"], f"{context.score[i]:.2f}",
                f"{1 / (1 + np.exp(-context.reg[i])):.2f}", f"{context.sim[i]:.3f}", r["found_by"] or "",
                context.why(i), f"https://www.deezer.com/track/{r['deezer_id']}",
                f"https://open.spotify.com/search/{q}"])
    return out.getvalue()


def buckets_tsv(data, lists=BUCKET_LISTS):
    """Which bucket each of his liked songs fell in, to check the grouping by ear."""
    out = io.StringIO()
    wr = csv.writer(out, delimiter="\t", lineterminator="\n")
    wr.writerow(["bucket", "title", "artist", "energy", "family", "bpm"])
    rows = [i for i, ls in enumerate(data.lists) if ls & set(lists)]
    rows.sort(key=lambda i: (data.bucket[i], -data.energy[i]))
    for i in rows:
        r = data.rows[i]
        wr.writerow([data.bucket[i], r["title"], r["artist"], f"{data.energy[i]:.2f}", data.family[i],
                     f"{r['bpm']:.0f}" if r["bpm"] else ""])
    return out.getvalue()


def report_tsv(trained):
    out = io.StringIO()
    wr = csv.writer(out, delimiter="\t", lineterminator="\n")
    names = sorted({k for c in trained.values() for k in c.cv})
    wr.writerow(["context", "chosen", "not_chosen", "lambda", "blend"] + [f"auc {k}" for k in names])
    for c in trained.values():
        s = c.summary()
        wr.writerow([s["context"], s["chosen"], s["not_chosen"], f"{c.lam:g}", f"{c.blend:g}"]
                    + [f"{c.cv.get(k, float('nan')):.3f}" for k in names])
    return out.getvalue()
