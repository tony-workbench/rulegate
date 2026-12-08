// A run in this session of the required kind that named no files (`./scripts/backup.sh` alone), which
// worked or surely works before this action in the same call: it counts for no file, and a DO FIRST says so.
MATCH (:Session {id: $session})-[:DID]->(p:Action)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(:ActionKind {id: $required})
WHERE p.names_nothing = true AND (p.done = true OR (p.call = $call AND p.step IN $assured))
RETURN p.text AS text ORDER BY p.seq DESC LIMIT 1
