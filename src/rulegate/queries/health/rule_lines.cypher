// Every active rule with the file and line it was read from, for the drift check.
MATCH (r:Rule {status: 'active'})-[:STATED_IN]->(s:Source)
RETURN r.id AS id, r.text AS text, s.file AS file, r.line AS line
ORDER BY file, line
