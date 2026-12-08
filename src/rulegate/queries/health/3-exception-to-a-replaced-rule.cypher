// name: exception to a replaced rule
// advice: This exception points at a rule that was replaced. Check whether it should point at the new rule.
MATCH (ex:Rule {status: 'active'})-[:EXCEPTION_TO]->(old:Rule)<-[:SUPERSEDES]-(new:Rule {status: 'active'})
WHERE NOT EXISTS { (ex)-[:EXCEPTION_TO]->(new) }
RETURN ex.id AS rule, old.id AS other, new.id AS newer
ORDER BY rule
