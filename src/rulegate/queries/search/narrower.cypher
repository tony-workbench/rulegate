// Each action kind that is a narrower kind of another, with both descriptions, so a search can
// tell which words make the narrower kind what it is (search.py, _distinguishing).
MATCH (k:ActionKind)-[:KIND_OF]->(p:ActionKind)
RETURN k.id AS id, k.description AS description, p.id AS parent, p.description AS parent_description
