CREATE TABLE vectors (
  passage_id INTEGER PRIMARY KEY REFERENCES passages(id) ON DELETE CASCADE,
  truncated  INTEGER NOT NULL CHECK (truncated IN (0, 1)),
  vector     BLOB NOT NULL
) STRICT;
