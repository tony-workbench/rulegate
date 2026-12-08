// The newest action in the session: what the correction is about.
MATCH (:Session {id: $session})-[:DID]->(a:Action)
OPTIONAL MATCH (a)-[:IS]->(k:ActionKind)
RETURN a.seq AS seq, k.id AS kind, a.target AS target, a.text AS text, a.verdict AS verdict
ORDER BY seq DESC LIMIT 1
