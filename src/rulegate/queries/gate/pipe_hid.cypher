// A run in this session of the required kind that ran but whose exit code output-only commands after it hid
// (`pytest -q | tail -3`) and whose output did not show it worked: a DO FIRST says so.
MATCH (:Session {id: $session})-[:DID]->(p:Action)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(:ActionKind {id: $required})
WHERE p.piped = true AND NOT coalesce(p.done, false) AND (p.verdict = 'allow' OR coalesce(p.ran, false))
RETURN p.text AS text ORDER BY p.seq DESC LIMIT 1
