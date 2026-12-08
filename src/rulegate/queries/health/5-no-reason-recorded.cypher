// name: no reason recorded
// advice: Nobody wrote down why this restriction exists, so nobody can tell when it stops being needed.
MATCH (r:Rule {status: 'active'})
WHERE r.effect IN ['forbid', 'ask_first', 'require_first'] AND NOT EXISTS { (r)-[:BECAUSE_OF]->(:Incident) }
  AND NOT EXISTS { (:Rule {status: 'active'})-[:SUPERSEDES]->(r) }
RETURN r.id AS rule
ORDER BY rule
