CREATE VIRTUAL TABLE passages_fts USING fts5(
  text, heading_path, title, path,
  tokenize = 'porter unicode61 remove_diacritics 2'
);
INSERT INTO passages_fts (rowid, text, heading_path, title, path)
  SELECT p.id, p.text, p.heading_path, d.title, d.path
  FROM passages p JOIN documents d ON d.id = p.document_id;
CREATE TRIGGER passages_fts_insert AFTER INSERT ON passages
BEGIN
  INSERT INTO passages_fts (rowid, text, heading_path, title, path)
    SELECT new.id, new.text, new.heading_path, d.title, d.path
    FROM documents d WHERE d.id = new.document_id;
END;
CREATE TRIGGER passages_fts_delete AFTER DELETE ON passages
BEGIN
  DELETE FROM passages_fts WHERE rowid = old.id;
END;
CREATE TRIGGER passages_fts_document AFTER UPDATE OF path, title ON documents
  WHEN old.path IS NOT new.path OR old.title IS NOT new.title
BEGIN
  UPDATE passages_fts SET title = new.title, path = new.path
    WHERE rowid IN (SELECT id FROM passages WHERE document_id = new.id);
END;
