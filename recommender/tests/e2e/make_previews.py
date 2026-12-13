import numpy as np, essentia.standard as es
import os
out = os.environ.get("E2E", "/tmp/e2e") + "/previews/"
os.makedirs(out, exist_ok=True)
sr = 44100
for v, (bpm, f0) in enumerate([(124, 440), (120, 330), (128, 550), (90, 220), (100, 262), (140, 660)]):
    t = np.arange(sr * 30) / sr
    sig = 0.15 * np.sin(2 * np.pi * f0 * t)
    beat = 60 / bpm
    for b in np.arange(0, 30, beat):
        i = int(b * sr); n = np.arange(2000)
        sig[i:i + 2000] += 0.8 * np.sin(2 * np.pi * 60 * n / sr) * np.exp(-n / 400)
    es.MonoWriter(filename=f"{out}{v}.mp3", format="mp3", sampleRate=sr)(sig.astype(np.float32))
