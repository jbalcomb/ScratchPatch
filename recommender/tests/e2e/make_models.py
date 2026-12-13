import json, numpy as np, tensorflow as tf
tf1 = tf.compat.v1
tf1.disable_eager_execution()
import os
out = os.environ.get("E2E", "/tmp/e2e") + "/models/"
os.makedirs(out, exist_ok=True)
rng = np.random.default_rng(0)

def save(graph, path):
    with open(path, "wb") as f:
        f.write(graph.as_graph_def().SerializeToString())

g = tf1.Graph()
with g.as_default():
    x = tf1.placeholder(tf.float32, [None, 128, 96], name="serving_default_melspectrogram")
    m = tf.reduce_mean(x, axis=1)
    m = (m - tf.reduce_mean(m, axis=1, keepdims=True))
    emb = tf.tanh(tf.matmul(m, tf.constant(rng.normal(0, 0.3, (96, 1280)).astype(np.float32))))
    pred = tf.sigmoid(tf.matmul(emb, tf.constant(rng.normal(0, 0.05, (1280, 400)).astype(np.float32))))
    tf.identity_n([pred, emb], name="PartitionedCall")
save(g, out + "discogs-effnet-bs64-1.pb")
json.dump({"name": "fake effnet", "schema": {"inputs": [{"name": "serving_default_melspectrogram"}],
           "outputs": [{"name": "PartitionedCall:0", "output_purpose": "predictions"},
                       {"name": "PartitionedCall:1", "output_purpose": "embeddings"}]}},
          open(out + "discogs-effnet-bs64-1.json", "w"))

heads = {"danceability-discogs-effnet-1": ["danceable", "not_danceable"], "mood_happy-discogs-effnet-1": ["happy", "non_happy"],
         "mood_sad-discogs-effnet-1": ["non_sad", "sad"], "mood_aggressive-discogs-effnet-1": ["aggressive", "not_aggressive"],
         "mood_relaxed-discogs-effnet-1": ["non_relaxed", "relaxed"], "mood_party-discogs-effnet-1": ["non_party", "party"],
         "mood_acoustic-discogs-effnet-1": ["acoustic", "non_acoustic"], "mood_electronic-discogs-effnet-1": ["electronic", "non_electronic"],
         "voice_instrumental-discogs-effnet-1": ["instrumental", "voice"]}
for name, classes in heads.items():
    g = tf1.Graph()
    with g.as_default():
        x = tf1.placeholder(tf.float32, [None, 1280], name="model/Placeholder")
        tf.nn.softmax(tf.matmul(x, tf.constant(rng.normal(0, 0.1, (1280, 2)).astype(np.float32))), name="model/Softmax")
    save(g, out + name + ".pb")
    json.dump({"classes": classes, "schema": {"inputs": [{"name": "model/Placeholder"}],
               "outputs": [{"name": "model/Softmax", "output_purpose": "predictions"}]}}, open(out + name + ".json", "w"))
g = tf1.Graph()
with g.as_default():
    x = tf1.placeholder(tf.float32, [None, 1280], name="serving_default_model_Placeholder")
    p = tf.sigmoid(tf.matmul(x, tf.constant(rng.normal(0, 0.1, (1280, 400)).astype(np.float32))))
    tf.identity_n([p], name="PartitionedCall")
save(g, out + "genre_discogs400-discogs-effnet-1.pb")
json.dump({"classes": [f"Electronic---Style {i}" if i % 2 else f"Rock---Style {i}" for i in range(400)],
           "schema": {"inputs": [{"name": "serving_default_model_Placeholder"}],
                      "outputs": [{"name": "PartitionedCall:0", "output_purpose": "predictions"}]}},
          open(out + "genre_discogs400-discogs-effnet-1.json", "w"))
print("ok")
