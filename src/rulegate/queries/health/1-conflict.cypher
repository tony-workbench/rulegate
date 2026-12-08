// name: conflict
// advice: These two rules cover the same action in the same place and disagree. Mark one as replacing the other, or as an exception.
MATCH (a:Rule {status: 'active', effect: 'allow'})-[:GOVERNS]->(:ActionKind)<-[:GOVERNS]-(b:Rule {status: 'active'}),
      (a)-[:APPLIES_IN]->(:Scope)<-[:APPLIES_IN]-(b)
WHERE b.effect IN ['forbid', 'ask_first', 'require_first']
  AND NOT EXISTS { (a)-[:EXCEPTION_TO|SUPERSEDES]-(b) }
  AND NOT EXISTS { (:Rule {status: 'active'})-[:SUPERSEDES]->(a) }
  AND NOT EXISTS { (:Rule {status: 'active'})-[:SUPERSEDES]->(b) }
  AND ((NOT EXISTS { (a)-[:ONLY_FOR]->() } AND NOT EXISTS { (b)-[:ONLY_FOR]->() })
       OR EXISTS { (a)-[:ONLY_FOR]->(:ResourceKind)<-[:ONLY_FOR]-(b) })
  AND (a.when IS NULL) = (b.when IS NULL)
RETURN DISTINCT b.id AS rule, a.id AS other,
       CASE WHEN a.created > b.created THEN a.id ELSE b.id END AS newer
ORDER BY rule
