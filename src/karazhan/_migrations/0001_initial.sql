CREATE TABLE sources (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL UNIQUE,
  kind           TEXT NOT NULL,
  location       TEXT NOT NULL UNIQUE,
  settings       TEXT NOT NULL DEFAULT '{}',
  revision       TEXT,
  revision_dirty INTEGER,
  added_at       TEXT NOT NULL,
  synced_at      TEXT
) STRICT;
CREATE TABLE documents (
  id              INTEGER PRIMARY KEY,
  source_id       INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  path            TEXT NOT NULL,
  content_hash    TEXT NOT NULL,
  size            INTEGER NOT NULL,
  modified_ns     INTEGER NOT NULL,
  parser          TEXT NOT NULL,
  parser_version  INTEGER NOT NULL,
  chunker_version INTEGER NOT NULL,
  synced_at       TEXT NOT NULL,
  UNIQUE (source_id, path)
) STRICT;
CREATE INDEX documents_content_hash ON documents(content_hash);
CREATE TABLE passages (
  id           INTEGER PRIMARY KEY,
  document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ordinal      INTEGER NOT NULL,
  heading_path TEXT NOT NULL,
  start_line   INTEGER NOT NULL CHECK (start_line >= 1),
  end_line     INTEGER NOT NULL CHECK (end_line >= start_line),
  text         TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  UNIQUE (document_id, ordinal)
) STRICT;
CREATE INDEX passages_content_hash ON passages(content_hash);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT, WITHOUT ROWID;
