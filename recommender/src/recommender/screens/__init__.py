"""Lists read from phone screen recordings: scroll through a playlist (or a watch list), record the
screen, and get the list back as rows in the store.

  frames.py    ffmpeg -> grayscale frames, cropped and inverted for dark themes, near-duplicates skipped
  ocr.py       tesseract -> text lines with boxes and confidence
  layout.py    lines -> blocks (one block per list row on screen)
  parsers.py   blocks -> items, one parser per app screen (spotify, youtube, generic)
  stitch.py    the items of every frame -> one list, using the overlap between frames
  store.py     screen_captures / screen_items tables in recommender.db
  resolve.py   Spotify items -> track URIs through search
  pipeline.py  all of the above for one video
"""
