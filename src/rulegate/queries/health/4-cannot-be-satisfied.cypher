// name: cannot be satisfied
// advice: This rule asks for a step first, but no known command performs that step.
MATCH (r:Rule {status: 'active'})-[:REQUIRES]->(k:ActionKind)
WHERE k.commands = '[]' AND size(k.tools) = 0
  AND NOT EXISTS { (c:ActionKind)-[:KIND_OF*1..20]->(k) WHERE c.commands <> '[]' }
RETURN r.id AS rule, k.id AS other
ORDER BY rule
