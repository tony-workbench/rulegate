// The action and resource kinds the model may use, in a fixed order so the prompt (and its recording) stays the same.
MATCH (k:ActionKind)
OPTIONAL MATCH (k)-[:KIND_OF]->(p:ActionKind)
RETURN k.id AS id, p.id AS parent, k.description AS description
ORDER BY id
